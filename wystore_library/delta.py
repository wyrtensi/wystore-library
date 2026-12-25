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

DEFAULT_MIN_WINDOW_LOG = 20
DEFAULT_MAX_WINDOW_LOG = 28
DEFAULT_WINDOW_LOG = DEFAULT_MAX_WINDOW_LOG
DEFAULT_COMPRESSION_LEVEL = 15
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
    """Return True when either python-zstandard or the zstd CLI is usable."""
    return _load_zstandard() is not None or shutil.which('zstd') is not None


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


def find_signing_block(stream, cd_offset: int):
    """Locate the APK Signing Block preceding cd_offset, returning (start_offset, total_size) or None."""
    if cd_offset < 24:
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
    """Compress new_norm_path using old_norm_path as a raw ZSTD prefix dictionary."""
    old_norm_path = Path(old_norm_path)
    new_norm_path = Path(new_norm_path)
    patch_out_path = Path(patch_out_path)
    patch_out_path.parent.mkdir(parents=True, exist_ok=True)

    zstd = _load_zstandard()
    if zstd is not None:
        dict_data = zstd.ZstdCompressionDict(
            old_norm_path.read_bytes(),
            dict_type=zstd.DICT_TYPE_RAWCONTENT,
        )
        params = zstd.ZstdCompressionParameters.from_level(
            level,
            window_log=window_log,
            enable_ldm=1,
        )
        compressor = zstd.ZstdCompressor(dict_data=dict_data, compression_params=params)
        with new_norm_path.open('rb') as src, patch_out_path.open('wb') as dst:
            compressor.copy_stream(src, dst)
        return

    cli = shutil.which('zstd')
    if cli is None:
        raise RuntimeError('Neither python-zstandard nor zstd CLI is available')
    result = subprocess.run(
        [
            cli,
            f'--patch-from={old_norm_path}',
            f'--long={window_log}',
            f'-{level}',
            '--force',
            '--quiet',
            '-o',
            str(patch_out_path),
            str(new_norm_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0 or not patch_out_path.is_file():
        raise RuntimeError(f'zstd delta compression failed: {result.stderr.strip()}')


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
