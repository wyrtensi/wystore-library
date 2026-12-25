"""Static ZSTD delta patching for normalized APK artifacts.

Mirrors Wy Store's Android `NormalizedApkInputStream` + `RuStoreDeltaPatcher`:
- Strips the APK Signing Block v2/v3 immediately preceding the ZIP Central Directory
  and rewrites the EOCD 4-byte LE central directory offset to the shifted offset.
- Compresses the normalized target APK using the normalized source APK as a raw
  ZSTD prefix dictionary (`--patch-from` / `DICT_TYPE_RAWCONTENT`, adaptive `--long=20..28`).
- Publishes the target APK's signing block separately (`sigblock-<sha256>.bin`) so
  the client can reattach it and verify the exact final APK SHA-256.
"""
import hashlib
import shutil
import struct
import subprocess
from pathlib import Path

EOCD_SIGNATURE = b'PK\x05\x06'
CENTRAL_DIR_SIGNATURE = b'PK\x01\x02'
APK_SIG_BLOCK_MAGIC = b'APK Sig Block 42'
EOCD_MIN_SIZE = 22
EOCD_CD_OFFSET_FIELD = 16
MAX_EOCD_SEARCH_WINDOW = 65536 + EOCD_MIN_SIZE
MIN_SIG_BLOCK_TOTAL_SIZE = 32
ZSTD_FRAME_MAGIC = 0xFD2FB528
ZSTD_SKIPPABLE_MAGIC_MASK = 0xFFFFFFF0
ZSTD_SKIPPABLE_MAGIC_VALUE = 0x184D2A50
MAX_ZSTD_SKIPPABLE_FRAMES = 8

DEFAULT_MIN_WINDOW_LOG = 20
DEFAULT_MAX_WINDOW_LOG = 28
DEFAULT_WINDOW_LOG = DEFAULT_MAX_WINDOW_LOG
# Level 12 (ZSTD_lazy2) is the CI-safe sweet spot for 100-256 MiB APKs on 2-vCPU / 7 GB
# GitHub Actions runners: with `zstd --patch-from` (zero-copy ZSTD_CCtx_refPrefix + LDM),
# long-distance matching captures unchanged APK blocks across the entire reference file, so
# level 12 preserves strong delta ratios while avoiding level 15's ~4-5x slower btlazy2
# binary-tree match-finder and higher per-worker memory footprint.
DEFAULT_COMPRESSION_LEVEL = 12
DEFAULT_MAX_DELTA_RATIO = 0.65
DEFAULT_MIN_TARGET_BYTES = 2 * 1024 * 1024
DEFAULT_MAX_SOURCE_BYTES = 256 * 1024 * 1024
MAX_DELTAS_PER_APP = 12
MAX_DELTA_BYTES_PER_APP = 256 * 1024 * 1024
_CHUNK_SIZE = 256 * 1024


def choose_window_log(
    old_norm_size: int,
    new_norm_size: int,
    min_log: int = DEFAULT_MIN_WINDOW_LOG,
    max_log: int = DEFAULT_MAX_WINDOW_LOG,
) -> int:
    """Choose the smallest ZSTD window_log k in [min_log, max_log] with (1 << k) >= old + new."""
    if min_log > max_log:
        raise ValueError('min_log must not exceed max_log')
    total = max(0, int(old_norm_size)) + max(0, int(new_norm_size))
    k = min_log
    while k < max_log and (1 << k) < total:
        k += 1
    return k


def _load_zstandard():
    try:
        import zstandard
        return zstandard
    except ImportError:
        return None


def zstd_available() -> bool:
    """Return True when either the zstd CLI or python-zstandard is usable."""
    return shutil.which('zstd') is not None or _load_zstandard() is not None


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(_CHUNK_SIZE), b''):
            digest.update(chunk)
    return digest.hexdigest()


def find_eocd(stream, file_length: int):
    """Locate the ZIP End of Central Directory record, returning (eocd_offset, cd_offset) or None."""
    if file_length < EOCD_MIN_SIZE:
        return None
    search_start = max(0, file_length - MAX_EOCD_SEARCH_WINDOW)
    window_size = file_length - search_start
    stream.seek(search_start)
    tail = stream.read(window_size)
    if len(tail) != window_size:
        return None

    pos = window_size - EOCD_MIN_SIZE
    while pos >= 0:
        if tail[pos:pos + 4] == EOCD_SIGNATURE:
            eocd_offset = search_start + pos
            comment_length = struct.unpack_from('<H', tail, pos + 20)[0]
            if eocd_offset + EOCD_MIN_SIZE + comment_length == file_length:
                cd_offset = struct.unpack_from('<I', tail, pos + EOCD_CD_OFFSET_FIELD)[0]
                return eocd_offset, cd_offset
        pos -= 1
    return None


def parse_zstd_frame_header(data: bytes):
    """Parse an RFC 8878 Zstandard frame header from bytes, returning header metadata or None.

    Mirrors Android's `ZstdFrameHeader.readWindowSize`:
    - Skips up to `MAX_ZSTD_SKIPPABLE_FRAMES` skippable frames before the standard frame.
    - Returns `{'single_segment': bool, 'window_size': int, 'frame_content_size': int | None,
      'dict_id_flag': int}` where `window_size` is the exact decoder ring-buffer window size
      required by RFC 8878 (`Frame_Content_Size` when `single_segment` is True, otherwise
      decoded from `Window_Descriptor`).
    """
    view = memoryview(data)
    length = len(view)
    pos = 0
    skipped = 0
    while True:
        if pos + 4 > length:
            return None
        magic = struct.unpack_from('<I', view, pos)[0]
        pos += 4
        if magic == ZSTD_FRAME_MAGIC:
            break
        if (magic & ZSTD_SKIPPABLE_MAGIC_MASK) == ZSTD_SKIPPABLE_MAGIC_VALUE and skipped < MAX_ZSTD_SKIPPABLE_FRAMES:
            if pos + 4 > length:
                return None
            frame_size = struct.unpack_from('<I', view, pos)[0]
            pos += 4 + frame_size
            if pos > length:
                return None
            skipped += 1
            continue
        return None

    if pos >= length:
        return None
    fhd = view[pos]
    pos += 1
    fcs_flag = (fhd >> 6) & 0x03
    single_segment = bool((fhd >> 5) & 0x01)
    dict_id_flag = fhd & 0x03

    window_size = None
    if not single_segment:
        if pos >= length:
            return None
        window_desc = view[pos]
        pos += 1
        exponent = (window_desc >> 3) & 0x1F
        mantissa = window_desc & 0x07
        window_base = 1 << (10 + exponent)
        window_size = window_base + (window_base >> 3) * mantissa

    dict_id_len = (0, 1, 2, 4)[dict_id_flag]
    pos += dict_id_len
    if pos > length:
        return None

    if fcs_flag == 0:
        fcs_len = 1 if single_segment else 0
    elif fcs_flag == 1:
        fcs_len = 2
    elif fcs_flag == 2:
        fcs_len = 4
    else:
        fcs_len = 8

    if pos + fcs_len > length:
        return None
    frame_content_size = None
    if fcs_len == 1:
        frame_content_size = view[pos]
    elif fcs_len == 2:
        frame_content_size = struct.unpack_from('<H', view, pos)[0] + 256
    elif fcs_len == 4:
        frame_content_size = struct.unpack_from('<I', view, pos)[0]
    elif fcs_len == 8:
        frame_content_size = struct.unpack_from('<Q', view, pos)[0]

    if single_segment:
        window_size = frame_content_size

    return {
        'single_segment': single_segment,
        'window_size': window_size,
        'frame_content_size': frame_content_size,
        'dict_id_flag': dict_id_flag,
    }


def read_zstd_frame_header(path: Path):
    """Read and parse the first standard ZSTD frame header from a file without loading its payload."""
    path = Path(path)
    if not path.is_file():
        return None
    file_size = path.stat().st_size
    with path.open('rb') as stream:
        skipped = 0
        while True:
            magic_raw = stream.read(4)
            if len(magic_raw) != 4:
                return None
            magic = struct.unpack('<I', magic_raw)[0]
            if magic == ZSTD_FRAME_MAGIC:
                # Maximum RFC 8878 standard frame header after magic is 14 bytes
                # (1 FHD + 1 Window_Descriptor + 4 Dict_ID + 8 Frame_Content_Size).
                rest = stream.read(14)
                return parse_zstd_frame_header(magic_raw + rest)
            if (magic & ZSTD_SKIPPABLE_MAGIC_MASK) == ZSTD_SKIPPABLE_MAGIC_VALUE and skipped < MAX_ZSTD_SKIPPABLE_FRAMES:
                size_raw = stream.read(4)
                if len(size_raw) != 4:
                    return None
                frame_size = struct.unpack('<I', size_raw)[0]
                next_pos = stream.tell() + frame_size
                if next_pos > file_size:
                    return None
                stream.seek(next_pos)
                skipped += 1
                continue
            return None


def find_signing_block(stream, cd_offset: int):
    """Locate the APK Signing Block preceding cd_offset, returning (start_offset, total_size) or None."""
    if cd_offset < MIN_SIG_BLOCK_TOTAL_SIZE:
        return None
    magic_offset = cd_offset - 16
    stream.seek(magic_offset)
    if stream.read(16) != APK_SIG_BLOCK_MAGIC:
        return None
    stream.seek(magic_offset - 8)
    size_raw = stream.read(8)
    if len(size_raw) != 8:
        return None
    block_size = struct.unpack('<Q', size_raw)[0]
    if block_size < 24 or block_size > cd_offset - 8:
        return None
    total_size = block_size + 8
    if total_size < MIN_SIG_BLOCK_TOTAL_SIZE:
        return None
    start_offset = cd_offset - total_size
    if start_offset < 0 or start_offset >= cd_offset:
        return None
    stream.seek(start_offset)
    leading_size_raw = stream.read(8)
    if len(leading_size_raw) != 8:
        return None
    leading_block_size = struct.unpack('<Q', leading_size_raw)[0]
    if leading_block_size != block_size:
        return None
    return start_offset, total_size


def normalize_apk(apk_path: Path, normalized_out: Path):
    """Strip the APK Signing Block and adjust EOCD central directory offset.

    Returns dict with keys:
      - norm_sha256: SHA-256 of normalized APK
      - norm_size: byte length of normalized APK
      - signing_block: raw APK Signing Block bytes
      - signing_block_sha256: SHA-256 of signing_block
      - final_sha256: SHA-256 of original APK
      - final_size: byte length of original APK

    Returns None when the APK does not contain a valid ZIP EOCD + APK Signing Block.
    """
    apk_path = Path(apk_path)
    normalized_out = Path(normalized_out)
    file_length = apk_path.stat().st_size
    with apk_path.open('rb') as stream:
        eocd = find_eocd(stream, file_length)
        if eocd is None:
            return None
        eocd_offset, cd_offset = eocd
        if cd_offset < 0 or cd_offset >= file_length:
            return None
        sig_block = find_signing_block(stream, cd_offset)
        if sig_block is None:
            return None
        skip_start, sig_total_size = sig_block
        if skip_start + sig_total_size != cd_offset:
            return None

        stream.seek(cd_offset)
        if stream.read(4) != CENTRAL_DIR_SIGNATURE:
            return None

        stream.seek(skip_start)
        sig_bytes = stream.read(sig_total_size)
        if len(sig_bytes) != sig_total_size:
            return None

        norm_digest = hashlib.sha256()
        norm_size = 0
        eocd_cd_field_pos = eocd_offset + EOCD_CD_OFFSET_FIELD
        patched_cd_offset_bytes = struct.pack('<I', skip_start)

        normalized_out.parent.mkdir(parents=True, exist_ok=True)
        with normalized_out.open('wb') as out:
            # 1. Copy prefix [0, skip_start)
            stream.seek(0)
            remaining = skip_start
            while remaining > 0:
                chunk = stream.read(min(_CHUNK_SIZE, remaining))
                if not chunk:
                    raise ValueError('Unexpected EOF while normalizing APK prefix')
                out.write(chunk)
                norm_digest.update(chunk)
                norm_size += len(chunk)
                remaining -= len(chunk)

            # 2. Copy tail [cd_offset, file_length) with patched 4-byte EOCD cd_offset
            stream.seek(cd_offset)
            tail = bytearray(stream.read(file_length - cd_offset))
            field_in_tail = eocd_cd_field_pos - cd_offset
            if field_in_tail < 0 or field_in_tail + 4 > len(tail):
                raise ValueError('EOCD central directory offset field out of tail bounds')
            tail[field_in_tail:field_in_tail + 4] = patched_cd_offset_bytes
            tail_bytes = bytes(tail)
            out.write(tail_bytes)
            norm_digest.update(tail_bytes)
            norm_size += len(tail_bytes)

    return {
        'norm_sha256': norm_digest.hexdigest(),
        'norm_size': norm_size,
        'signing_block': sig_bytes,
        'signing_block_sha256': sha256_bytes(sig_bytes),
        'final_sha256': sha256_file(apk_path),
        'final_size': file_length,
    }


def reattach_signing_block(normalized_apk_path: Path, sig_bytes: bytes, output_apk_path: Path) -> None:
    """Reinsert an APK Signing Block into a normalized APK and restore the EOCD offset."""
    if not sig_bytes or not sig_bytes.endswith(APK_SIG_BLOCK_MAGIC):
        raise ValueError('Invalid APK Signing Block')
    normalized_apk_path = Path(normalized_apk_path)
    output_apk_path = Path(output_apk_path)
    file_length = normalized_apk_path.stat().st_size
    with normalized_apk_path.open('rb') as stream:
        eocd = find_eocd(stream, file_length)
        if eocd is None:
            raise ValueError('Normalized APK lacks a valid ZIP EOCD')
        eocd_offset, cd_offset = eocd
        stream.seek(cd_offset)
        if stream.read(4) != CENTRAL_DIR_SIGNATURE:
            raise ValueError('Central directory signature mismatch')
        stream.seek(0)
        prefix = stream.read(cd_offset)
        tail = bytearray(stream.read(file_length - cd_offset))
        field_in_tail = (eocd_offset - cd_offset) + EOCD_CD_OFFSET_FIELD
        new_cd_offset = cd_offset + len(sig_bytes)
        tail[field_in_tail:field_in_tail + 4] = struct.pack('<I', new_cd_offset)

    output_apk_path.parent.mkdir(parents=True, exist_ok=True)
    with output_apk_path.open('wb') as out:
        out.write(prefix)
        out.write(sig_bytes)
        out.write(tail)


def generate_zstd_patch(
    old_norm_path: Path,
    new_norm_path: Path,
    patch_out_path: Path,
    *,
    level: int = DEFAULT_COMPRESSION_LEVEL,
    window_log: int = DEFAULT_MAX_WINDOW_LOG,
) -> None:
    """Compress new_norm_path using old_norm_path as a raw ZSTD prefix dictionary.

    Prefers the `zstd --patch-from` CLI when installed because it uses zero-copy
    `ZSTD_CCtx_refPrefix` (indexing the full reference APK into LDM without the 64 MiB
    CDict ceiling), writes `Frame_Content_Size` automatically, and supports `-T0`
    multi-threading. Falls back to `python-zstandard` with explicit `size=` (so
    `Frame_Content_Size` is emitted and Android clients do not over-allocate ring
    buffers) and `threads=-1`.
    """
    old_norm_path = Path(old_norm_path)
    new_norm_path = Path(new_norm_path)
    patch_out_path = Path(patch_out_path)
    patch_out_path.parent.mkdir(parents=True, exist_ok=True)

    cli = shutil.which('zstd')
    if cli is not None:
        run_kwargs = {
            'capture_output': True,
            'text': True,
            'check': False,
        }
        if hasattr(subprocess, 'CREATE_NO_WINDOW'):
            run_kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
        cmd = [
            cli,
            f'--patch-from={old_norm_path}',
            f'--long={window_log}',
        ]
        # `zstd --patch-from` defaults its dictionary memory limit to 128 MiB (2^27);
        # raise `--memory` to match `1 << window_log` for 128-256 MiB reference APKs.
        if window_log > 27:
            cmd.append(f'--memory={1 << (window_log - 20)}MB')
        cmd.extend([
            f'-{level}',
            '-T0',
            '--force',
            '--quiet',
            '-o',
            str(patch_out_path),
            str(new_norm_path),
        ])
        result = subprocess.run(cmd, **run_kwargs)
        if result.returncode != 0 or not patch_out_path.is_file():
            raise RuntimeError(f'zstd delta compression failed: {result.stderr.strip()}')
        return

    zstd = _load_zstandard()
    if zstd is not None:
        new_size = new_norm_path.stat().st_size
        dict_data = zstd.ZstdCompressionDict(
            old_norm_path.read_bytes(),
            dict_type=zstd.DICT_TYPE_RAWCONTENT,
        )
        params = zstd.ZstdCompressionParameters.from_level(
            level,
            window_log=window_log,
            enable_ldm=1,
            threads=-1,
        )
        compressor = zstd.ZstdCompressor(dict_data=dict_data, compression_params=params)
        with new_norm_path.open('rb') as src, patch_out_path.open('wb') as dst:
            compressor.copy_stream(src, dst, size=new_size)
        return

    raise RuntimeError('Neither zstd CLI nor python-zstandard is available')


def build_apk_delta(
    old_apk: Path,
    new_apk: Path,
    out_dir: Path,
    url_for,
    *,
    from_version_code: int,
    to_artifact_sha256: str,
    max_ratio: float = DEFAULT_MAX_DELTA_RATIO,
    min_target_bytes: int = DEFAULT_MIN_TARGET_BYTES,
    max_source_bytes: int = DEFAULT_MAX_SOURCE_BYTES,
    level: int = DEFAULT_COMPRESSION_LEVEL,
    window_log=None,
    compressor=None,
):
    """Build a static ZSTD delta + signing block pair if smaller than max_ratio of new_apk.

    Returns `(descriptor, {'patch': patch_path, 'signature_block': sig_path})` or None when
    either APK cannot be normalized, sizes are identical/out of bounds, or the delta does not save
    enough bytes to justify publishing.
    """
    old_apk = Path(old_apk)
    new_apk = Path(new_apk)
    out_dir = Path(out_dir)
    if not old_apk.is_file() or not new_apk.is_file():
        return None
    source_size = old_apk.stat().st_size
    target_size = new_apk.stat().st_size
    if target_size < min_target_bytes:
        return None
    if max_source_bytes is not None and (source_size > max_source_bytes or target_size > max_source_bytes):
        return None

    old_norm_tmp = out_dir / f'.norm-old-{to_artifact_sha256[:12]}.tmp'
    new_norm_tmp = out_dir / f'.norm-new-{to_artifact_sha256[:12]}.tmp'
    patch_tmp = out_dir / f'.patch-{to_artifact_sha256[:12]}.zst.tmp'
    try:
        old_info = normalize_apk(old_apk, old_norm_tmp)
        new_info = normalize_apk(new_apk, new_norm_tmp)
        if old_info is None or new_info is None:
            return None
        if new_info['final_sha256'] != to_artifact_sha256:
            raise ValueError('Target APK SHA-256 differs from expected artifact digest')
        if old_info['final_sha256'] == new_info['final_sha256']:
            return None

        if window_log is None:
            effective_window_log = choose_window_log(old_info['norm_size'], new_info['norm_size'])
        else:
            if type(window_log) is not int or window_log < 10 or window_log > 31:
                raise ValueError('Invalid window_log')
            effective_window_log = window_log

        compress_fn = compressor or (
            lambda src_old, src_new, dst: generate_zstd_patch(
                src_old, src_new, dst, level=level, window_log=effective_window_log
            )
        )
        compress_fn(old_norm_tmp, new_norm_tmp, patch_tmp)
        if not patch_tmp.is_file():
            return None

        patch_size = patch_tmp.stat().st_size
        sig_bytes = new_info['signing_block']
        sig_size = len(sig_bytes)
        if patch_size <= 0 or sig_size <= 0:
            return None

        header = read_zstd_frame_header(patch_tmp)
        if header is None:
            raise ValueError('Generated delta patch is not a valid ZSTD frame')
        if header['frame_content_size'] != new_info['norm_size']:
            raise ValueError(
                f"Generated ZSTD delta Frame_Content_Size ({header['frame_content_size']}) "
                f"does not match normalized APK size ({new_info['norm_size']})"
            )
        max_window_bytes = 1 << effective_window_log
        if header['window_size'] is None or header['window_size'] > max_window_bytes:
            raise ValueError(
                f"Generated ZSTD delta window_size ({header['window_size']}) "
                f"exceeds published window_log={effective_window_log} ({max_window_bytes} bytes)"
            )

        if patch_size + sig_size >= int(target_size * max_ratio):
            return None

        patch_sha = sha256_file(patch_tmp)
        sig_sha = new_info['signing_block_sha256']
        patch_name = f'delta-{patch_sha}.zst'
        sig_name = f'sigblock-{sig_sha}.bin'
        patch_path = out_dir / patch_name
        sig_path = out_dir / sig_name
        if not patch_path.exists():
            shutil.move(str(patch_tmp), str(patch_path))
        if not sig_path.exists():
            sig_path.write_bytes(sig_bytes)

        descriptor = {
            'algorithm': 'ZSTD',
            'window_log': effective_window_log,
            'from_version_code': from_version_code,
            'from_norm_sha256': old_info['norm_sha256'],
            'to_artifact': to_artifact_sha256,
            'patch': {
                'name': patch_name,
                'sha256': patch_sha,
                'size': patch_size,
                'url': url_for(patch_name),
            },
            'signature_block': {
                'name': sig_name,
                'sha256': sig_sha,
                'size': sig_size,
                'url': url_for(sig_name),
            },
        }
        return descriptor, {'patch': patch_path, 'signature_block': sig_path}
    finally:
        for tmp in (old_norm_tmp, new_norm_tmp, patch_tmp):
            if tmp.exists():
                tmp.unlink()
