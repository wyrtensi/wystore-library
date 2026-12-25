import hashlib
import shutil
import struct
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from wystore_library import delta


def make_zstd_frame_stub(
    content_size,
    *,
    window_log=None,
    payload: bytes = b'stub',
) -> bytes:
    """Build a minimal RFC 8878 ZSTD frame header + arbitrary payload for mock compressors."""
    magic = struct.pack('<I', delta.ZSTD_FRAME_MAGIC)
    if window_log is None:
        if content_size is None:
            raise ValueError('single_segment stub requires content_size')
        # single_segment=1, fcs_flag=2 (4-byte LE Frame_Content_Size)
        fhd = (2 << 6) | (1 << 5)
        return magic + bytes([fhd]) + struct.pack('<I', content_size) + payload
    if window_log < 10 or window_log > 41:
        raise ValueError('window_log out of Window_Descriptor range')
    window_desc = (window_log - 10) << 3
    if content_size is None:
        # single_segment=0, fcs_flag=0 (Frame_Content_Size omitted)
        fhd = 0
        return magic + bytes([fhd, window_desc]) + payload
    # single_segment=0, fcs_flag=2 (4-byte LE Frame_Content_Size)
    fhd = 2 << 6
    return magic + bytes([fhd, window_desc]) + struct.pack('<I', content_size) + payload


def make_synthetic_apk(path: Path, payload: bytes, *, with_signing_block: bool = True, sig_payload: bytes = b'sig-v2-block') -> bytes:
    """Create a valid ZIP file with an optional APK Signing Block v2/v3 before the Central Directory."""
    raw_zip = path.with_suffix('.unsigned.zip')
    with zipfile.ZipFile(raw_zip, 'w', compression=zipfile.ZIP_STORED) as zf:
        zf.writestr('classes.dex', payload)
        zf.writestr('AndroidManifest.xml', b'\x03\x00\x08\x00manifest')
    data = raw_zip.read_bytes()
    raw_zip.unlink()
    if not with_signing_block:
        path.write_bytes(data)
        return data

    # Locate EOCD and Central Directory
    eocd_pos = data.rfind(delta.EOCD_SIGNATURE)
    assert eocd_pos >= 0
    cd_offset = struct.unpack_from('<I', data, eocd_pos + delta.EOCD_CD_OFFSET_FIELD)[0]

    # Build APK Signing Block: [size_of_block (8B)][pairs][size_of_block (8B)][magic (16B)]
    # where size_of_block = len(pairs) + 8 + 16
    pair_body = sig_payload
    pair = struct.pack('<QI', len(pair_body) + 4, 0x7109871A) + pair_body
    block_size = len(pair) + 8 + 16
    sig_block = struct.pack('<Q', block_size) + pair + struct.pack('<Q', block_size) + delta.APK_SIG_BLOCK_MAGIC

    prefix = data[:cd_offset]
    tail = bytearray(data[cd_offset:])
    field_in_tail = (eocd_pos - cd_offset) + delta.EOCD_CD_OFFSET_FIELD
    struct.pack_into('<I', tail, field_in_tail, cd_offset + len(sig_block))

    final = prefix + sig_block + bytes(tail)
    path.write_bytes(final)
    return final


class DeltaTests(unittest.TestCase):
    def test_normalize_and_reattach_is_byte_exact_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            apk = root / 'app.apk'
            original = make_synthetic_apk(apk, b'A' * 4096, with_signing_block=True, sig_payload=b'cert-chain-123456')
            norm = root / 'app.norm'
            rebuilt = root / 'app.rebuilt.apk'

            info = delta.normalize_apk(apk, norm)
            self.assertIsNotNone(info)
            self.assertEqual(info['final_sha256'], hashlib.sha256(original).hexdigest())
            self.assertEqual(info['final_size'], len(original))
            self.assertTrue(info['signing_block'].endswith(delta.APK_SIG_BLOCK_MAGIC))
            self.assertLess(info['norm_size'], len(original))

            delta.reattach_signing_block(norm, info['signing_block'], rebuilt)
            self.assertEqual(rebuilt.read_bytes(), original)

    def test_normalize_returns_none_for_v1_apk_without_signing_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            apk = root / 'v1.apk'
            make_synthetic_apk(apk, b'B' * 1024, with_signing_block=False)
            self.assertIsNone(delta.normalize_apk(apk, root / 'v1.norm'))

    def test_find_signing_block_rejects_mismatched_leading_and_trailing_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            apk = root / 'bad_sig.apk'
            raw = bytearray(make_synthetic_apk(apk, b'A' * 4096, with_signing_block=True, sig_payload=b'cert-chain'))
            with apk.open('rb') as stream:
                eocd = delta.find_eocd(stream, len(raw))
                self.assertIsNotNone(eocd)
                _, cd_offset = eocd
                sig_block = delta.find_signing_block(stream, cd_offset)
                self.assertIsNotNone(sig_block)
                start_offset, total_size = sig_block

            # Corrupt the leading 8-byte size_of_block while leaving trailing size + magic intact
            trailing_block_size = total_size - 8
            struct.pack_into('<Q', raw, start_offset, trailing_block_size + 8)
            corrupt_apk = root / 'corrupt_sig.apk'
            corrupt_apk.write_bytes(bytes(raw))

            with corrupt_apk.open('rb') as stream:
                self.assertIsNone(delta.find_signing_block(stream, cd_offset))
            self.assertIsNone(delta.normalize_apk(corrupt_apk, root / 'corrupt.norm'))

    def test_build_apk_delta_emits_content_addressed_assets_when_below_threshold(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_apk = root / 'old.apk'
            new_apk = root / 'new.apk'
            make_synthetic_apk(old_apk, b'X' * 8192, sig_payload=b'old-sig')
            new_bytes = make_synthetic_apk(new_apk, b'X' * 7000 + b'Y' * 1192, sig_payload=b'new-sig-block')
            new_sha = hashlib.sha256(new_bytes).hexdigest()

            def fake_compressor(old_norm, new_norm, patch_out):
                patch_out.write_bytes(make_zstd_frame_stub(Path(new_norm).stat().st_size, payload=b'compact-zstd-patch'))

            url_for = lambda name: f'https://github.com/owner/repo/releases/download/org.example.app-library/{name}'
            built = delta.build_apk_delta(
                old_apk,
                new_apk,
                root,
                url_for,
                from_version_code=10,
                to_artifact_sha256=new_sha,
                min_target_bytes=1024,
                compressor=fake_compressor,
            )
            self.assertIsNotNone(built)
            desc, paths = built
            self.assertEqual(desc['algorithm'], 'ZSTD')
            self.assertEqual(desc['window_log'], delta.DEFAULT_MIN_WINDOW_LOG)
            self.assertEqual(desc['from_version_code'], 10)
            self.assertEqual(desc['to_artifact'], new_sha)
            self.assertTrue(desc['patch']['name'].startswith('delta-'))
            self.assertTrue(desc['patch']['name'].endswith('.zst'))
            self.assertTrue(desc['signature_block']['name'].startswith('sigblock-'))
            self.assertTrue(desc['signature_block']['name'].endswith('.bin'))
            self.assertTrue(paths['patch'].is_file())
            self.assertTrue(paths['signature_block'].is_file())
            self.assertEqual(delta.sha256_file(paths['patch']), desc['patch']['sha256'])
            self.assertEqual(delta.sha256_file(paths['signature_block']), desc['signature_block']['sha256'])

    def test_build_apk_delta_skips_when_savings_insufficient_or_too_small(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_apk = root / 'old.apk'
            new_apk = root / 'new.apk'
            make_synthetic_apk(old_apk, b'X' * 4096)
            new_bytes = make_synthetic_apk(new_apk, b'Z' * 4096)
            new_sha = hashlib.sha256(new_bytes).hexdigest()
            url_for = lambda name: f'https://github.com/owner/repo/releases/download/org.example.app-library/{name}'

            # Patch is >= 65% of target size -> rejected
            def huge_compressor(old_norm, new_norm, patch_out):
                patch_out.write_bytes(make_zstd_frame_stub(Path(new_norm).stat().st_size, payload=b'P' * len(new_bytes)))

            self.assertIsNone(
                delta.build_apk_delta(
                    old_apk, new_apk, root, url_for,
                    from_version_code=1, to_artifact_sha256=new_sha,
                    min_target_bytes=1024, compressor=huge_compressor,
                )
            )

            # Target below min_target_bytes -> rejected without calling compressor
            called = []
            self.assertIsNone(
                delta.build_apk_delta(
                    old_apk, new_apk, root, url_for,
                    from_version_code=1, to_artifact_sha256=new_sha,
                    min_target_bytes=1024 * 1024, compressor=lambda *a: called.append(a),
                )
            )
            self.assertEqual(called, [])

    def test_ci_safe_and_volume_bounded_defaults(self):
        self.assertEqual(delta.DEFAULT_COMPRESSION_LEVEL, 12)
        self.assertEqual(delta.DEFAULT_MIN_WINDOW_LOG, 20)
        self.assertEqual(delta.DEFAULT_MAX_WINDOW_LOG, 28)
        self.assertEqual(delta.DEFAULT_MAX_SOURCE_BYTES, 256 * 1024 * 1024)
        self.assertEqual(delta.DEFAULT_MIN_TARGET_BYTES, 2 * 1024 * 1024)
        self.assertEqual(delta.DEFAULT_MAX_DELTA_RATIO, 0.65)
        self.assertEqual(delta.MAX_DELTAS_PER_APP, 12)
        self.assertEqual(delta.MAX_DELTA_BYTES_PER_APP, 256 * 1024 * 1024)

    def test_choose_window_log_scales_and_clamps_to_bounds(self):
        mib = 1024 * 1024
        self.assertEqual(delta.choose_window_log(0, 0), 20)
        self.assertEqual(delta.choose_window_log(100_000, 100_000), 20)
        self.assertEqual(delta.choose_window_log(512 * 1024, 512 * 1024), 20)
        self.assertEqual(delta.choose_window_log(512 * 1024, 512 * 1024 + 1), 21)
        self.assertEqual(delta.choose_window_log(10 * mib, 10 * mib), 25)  # 20 MiB <= 32 MiB (2^25)
        self.assertEqual(delta.choose_window_log(64 * mib, 64 * mib), 27)  # 128 MiB == 2^27 (32-bit safe)
        self.assertEqual(delta.choose_window_log(64 * mib + 1, 64 * mib), 28)
        self.assertEqual(delta.choose_window_log(256 * mib, 256 * mib), 28)  # clamped to max_log
        self.assertEqual(delta.choose_window_log(10, 10, 22, 26), 22)
        self.assertEqual(delta.choose_window_log(1 << 27, 0, min_log=20, max_log=26), 26)
        with self.assertRaises(ValueError):
            delta.choose_window_log(10, 10, min_log=28, max_log=20)

    def test_build_apk_delta_respects_max_source_bytes_ratio_and_explicit_window_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_apk = root / 'old.apk'
            new_apk = root / 'new.apk'
            old_bytes = make_synthetic_apk(old_apk, b'A' * 10000, sig_payload=b'old-sig')
            new_bytes = make_synthetic_apk(new_apk, b'A' * 9000 + b'B' * 1000, sig_payload=b'new-sig')
            new_sha = hashlib.sha256(new_bytes).hexdigest()
            url_for = lambda name: f'https://github.com/owner/repo/releases/download/org.example.app-library/{name}'

            # Oversized old or new APK is skipped before calling compressor
            called = []
            self.assertIsNone(
                delta.build_apk_delta(
                    old_apk, new_apk, root, url_for,
                    from_version_code=1, to_artifact_sha256=new_sha,
                    min_target_bytes=1024, max_source_bytes=min(len(old_bytes), len(new_bytes)) - 1,
                    compressor=lambda *a: called.append(a),
                )
            )
            self.assertEqual(called, [])

            # Ratio of 70% is rejected under default max_ratio=0.65
            def ratio_70_compressor(old_norm, new_norm, patch_out):
                patch_out.write_bytes(
                    make_zstd_frame_stub(Path(new_norm).stat().st_size, payload=b'P' * int(len(new_bytes) * 0.70))
                )

            self.assertIsNone(
                delta.build_apk_delta(
                    old_apk, new_apk, root, url_for,
                    from_version_code=1, to_artifact_sha256=new_sha,
                    min_target_bytes=1024, compressor=ratio_70_compressor,
                )
            )

            # Explicit window_log overrides adaptive choice
            built = delta.build_apk_delta(
                old_apk, new_apk, root, url_for,
                from_version_code=1, to_artifact_sha256=new_sha,
                min_target_bytes=1024, window_log=24,
                compressor=lambda _o, n, dst: Path(dst).write_bytes(
                    make_zstd_frame_stub(Path(n).stat().st_size, payload=b'small-patch')
                ),
            )
            self.assertIsNotNone(built)
            self.assertEqual(built[0]['window_log'], 24)

            with self.assertRaises(ValueError):
                delta.build_apk_delta(
                    old_apk, new_apk, root, url_for,
                    from_version_code=1, to_artifact_sha256=new_sha,
                    min_target_bytes=1024, window_log=32,
                    compressor=lambda _o, n, dst: Path(dst).write_bytes(
                        make_zstd_frame_stub(Path(n).stat().st_size, payload=b'small-patch')
                    ),
                )

    def test_build_apk_delta_rejects_oversized_window_and_missing_or_mismatched_frame_content_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_apk = root / 'old.apk'
            new_apk = root / 'new.apk'
            make_synthetic_apk(old_apk, b'A' * 8192, sig_payload=b'old-sig')
            new_bytes = make_synthetic_apk(new_apk, b'A' * 7500 + b'B' * 692, sig_payload=b'new-sig')
            new_sha = hashlib.sha256(new_bytes).hexdigest()
            url_for = lambda name: f'https://github.com/owner/repo/releases/download/org.example.app-library/{name}'

            # Frame declaring window_log=29 (512 MiB) when published window_log=20 (1 MiB) -> rejected
            with self.assertRaisesRegex(ValueError, 'window_size'):
                delta.build_apk_delta(
                    old_apk, new_apk, root, url_for,
                    from_version_code=1, to_artifact_sha256=new_sha,
                    min_target_bytes=1024,
                    compressor=lambda _o, n, dst: Path(dst).write_bytes(
                        make_zstd_frame_stub(Path(n).stat().st_size, window_log=29)
                    ),
                )

            # Frame omitting Frame_Content_Size (single_segment=0, fcs_flag=0) -> rejected
            with self.assertRaisesRegex(ValueError, 'Frame_Content_Size'):
                delta.build_apk_delta(
                    old_apk, new_apk, root, url_for,
                    from_version_code=1, to_artifact_sha256=new_sha,
                    min_target_bytes=1024,
                    compressor=lambda _o, _n, dst: Path(dst).write_bytes(
                        make_zstd_frame_stub(None, window_log=20)
                    ),
                )

            # Frame with mismatched Frame_Content_Size -> rejected
            with self.assertRaisesRegex(ValueError, 'Frame_Content_Size'):
                delta.build_apk_delta(
                    old_apk, new_apk, root, url_for,
                    from_version_code=1, to_artifact_sha256=new_sha,
                    min_target_bytes=1024,
                    compressor=lambda _o, n, dst: Path(dst).write_bytes(
                        make_zstd_frame_stub(Path(n).stat().st_size + 1)
                    ),
                )

            # Non-ZSTD garbage output -> rejected and temp files cleaned up
            with self.assertRaisesRegex(ValueError, 'not a valid ZSTD frame'):
                delta.build_apk_delta(
                    old_apk, new_apk, root, url_for,
                    from_version_code=1, to_artifact_sha256=new_sha,
                    min_target_bytes=1024,
                    compressor=lambda _o, _n, dst: Path(dst).write_bytes(b'not-a-zstd-frame'),
                )
            self.assertEqual([p.name for p in root.glob('delta-*')], [])
            self.assertEqual([p.name for p in root.glob('sigblock-*')], [])
            self.assertEqual([p.name for p in root.glob('.*.tmp')], [])

            # Skippable frame prefix followed by valid ZSTD frame is parsed properly
            new_norm_tmp = root / 'check.norm'
            norm_info = delta.normalize_apk(new_apk, new_norm_tmp)
            skippable = struct.pack('<II', delta.ZSTD_SKIPPABLE_MAGIC_VALUE, 4) + b'meta'
            valid_after_skip = skippable + make_zstd_frame_stub(norm_info['norm_size'], window_log=20)
            parsed = delta.parse_zstd_frame_header(valid_after_skip)
            self.assertIsNotNone(parsed)
            self.assertEqual(parsed['frame_content_size'], norm_info['norm_size'])
            self.assertEqual(parsed['window_size'], 1 << 20)

    def test_build_apk_delta_forwards_default_level_and_adaptive_window_log_to_generate_zstd_patch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_apk = root / 'old.apk'
            new_apk = root / 'new.apk'
            make_synthetic_apk(old_apk, b'A' * 8192, sig_payload=b'old-sig')
            new_bytes = make_synthetic_apk(new_apk, b'A' * 7500 + b'B' * 692, sig_payload=b'new-sig')
            new_sha = hashlib.sha256(new_bytes).hexdigest()
            url_for = lambda name: f'https://github.com/owner/repo/releases/download/org.example.app-library/{name}'

            captured = []

            def fake_generate(old_norm, new_norm, patch_out, *, level, window_log):
                captured.append((level, window_log))
                Path(patch_out).write_bytes(make_zstd_frame_stub(Path(new_norm).stat().st_size))

            with patch('wystore_library.delta.generate_zstd_patch', side_effect=fake_generate):
                built = delta.build_apk_delta(
                    old_apk, new_apk, root, url_for,
                    from_version_code=3, to_artifact_sha256=new_sha,
                    min_target_bytes=1024,
                )
            self.assertIsNotNone(built)
            self.assertEqual(captured, [(12, 20)])
            self.assertEqual(built[0]['window_log'], 20)

    def test_generate_zstd_patch_prefers_cli_with_patch_from_and_multithreading(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_norm = root / 'old.norm'
            new_norm = root / 'new.norm'
            patch_out = root / 'out.zst'
            old_norm.write_bytes(b'old-content')
            new_norm.write_bytes(b'new-content')

            recorded = {}

            def fake_run(cmd, **kwargs):
                recorded['cmd'] = cmd
                recorded['kwargs'] = kwargs
                patch_out.write_bytes(b'\x28\xb5\x2f\xfd-cli-frame')
                return subprocess.CompletedProcess(cmd, 0, '', '')

            with patch('wystore_library.delta.shutil.which', return_value='/usr/bin/zstd'), \
                    patch('wystore_library.delta._load_zstandard', side_effect=AssertionError('CLI must be preferred')), \
                    patch('wystore_library.delta.subprocess.run', side_effect=fake_run):
                delta.generate_zstd_patch(old_norm, new_norm, patch_out, level=12, window_log=24)

            self.assertEqual(
                recorded['cmd'],
                [
                    '/usr/bin/zstd',
                    f'--patch-from={old_norm}',
                    '--long=24',
                    '-12',
                    '-T0',
                    '--force',
                    '--quiet',
                    '-o',
                    str(patch_out),
                    str(new_norm),
                ],
            )
            self.assertTrue(patch_out.is_file())

            # window_log=28 (128-256 MiB APKs) raises --memory=256MB so zstd --patch-from accepts >128 MiB refs
            patch_out_28 = root / 'out28.zst'
            recorded.clear()

            def fake_run_28(cmd, **kwargs):
                recorded['cmd'] = cmd
                patch_out_28.write_bytes(b'\x28\xb5\x2f\xfd-cli-frame-28')
                return subprocess.CompletedProcess(cmd, 0, '', '')

            with patch('wystore_library.delta.shutil.which', return_value='/usr/bin/zstd'), \
                    patch('wystore_library.delta._load_zstandard', side_effect=AssertionError('CLI must be preferred')), \
                    patch('wystore_library.delta.subprocess.run', side_effect=fake_run_28):
                delta.generate_zstd_patch(old_norm, new_norm, patch_out_28, level=12, window_log=28)

            self.assertEqual(
                recorded['cmd'],
                [
                    '/usr/bin/zstd',
                    f'--patch-from={old_norm}',
                    '--long=28',
                    '--memory=256MB',
                    '-12',
                    '-T0',
                    '--force',
                    '--quiet',
                    '-o',
                    str(patch_out_28),
                    str(new_norm),
                ],
            )

            # Non-zero exit raises RuntimeError
            with patch('wystore_library.delta.shutil.which', return_value='/usr/bin/zstd'), \
                    patch(
                        'wystore_library.delta.subprocess.run',
                        return_value=subprocess.CompletedProcess(['zstd'], 1, '', 'boom'),
                    ):
                with self.assertRaisesRegex(RuntimeError, 'zstd delta compression failed: boom'):
                    delta.generate_zstd_patch(old_norm, new_norm, root / 'fail.zst', level=12, window_log=24)

    def test_generate_zstd_patch_python_fallback_passes_size_and_threads(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_norm = root / 'old.norm'
            new_norm = root / 'new.norm'
            patch_out = root / 'out.zst'
            old_norm.write_bytes(b'old-bytes')
            new_payload = b'new-bytes-payload-12345'
            new_norm.write_bytes(new_payload)

            fake_zstd = MagicMock()
            fake_zstd.DICT_TYPE_RAWCONTENT = 1
            fake_compressor = MagicMock()
            fake_zstd.ZstdCompressor.return_value = fake_compressor

            with patch('wystore_library.delta.shutil.which', return_value=None), \
                    patch('wystore_library.delta._load_zstandard', return_value=fake_zstd):
                delta.generate_zstd_patch(old_norm, new_norm, patch_out, level=12, window_log=23)

            fake_zstd.ZstdCompressionDict.assert_called_once_with(
                b'old-bytes',
                dict_type=fake_zstd.DICT_TYPE_RAWCONTENT,
            )
            fake_zstd.ZstdCompressionParameters.from_level.assert_called_once_with(
                12,
                window_log=23,
                enable_ldm=1,
                threads=-1,
            )
            fake_compressor.copy_stream.assert_called_once()
            _, call_kwargs = fake_compressor.copy_stream.call_args
            self.assertEqual(call_kwargs.get('size'), len(new_payload))

    def test_real_python_zstandard_fallback_roundtrip_and_frame_content_size(self):
        zstd = delta._load_zstandard()
        if zstd is None:
            self.skipTest('python-zstandard not installed')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_apk = root / 'old.apk'
            new_apk = root / 'new.apk'
            # Build ~128 KiB pseudo-random shared payload with a small diff
            shared = hashlib.sha256(b'seed').digest() * 4096
            make_synthetic_apk(old_apk, shared, sig_payload=b'sig-v1')
            new_bytes = make_synthetic_apk(new_apk, shared[:65536] + b'PATCHED' + shared[65543:], sig_payload=b'sig-v2-longer')
            new_sha = hashlib.sha256(new_bytes).hexdigest()
            url_for = lambda name: f'https://github.com/owner/repo/releases/download/org.example.app-library/{name}'

            with patch('wystore_library.delta.shutil.which', return_value=None):
                built = delta.build_apk_delta(
                    old_apk, new_apk, root, url_for,
                    from_version_code=5, to_artifact_sha256=new_sha,
                    min_target_bytes=1024,
                )
            self.assertIsNotNone(built)
            desc, paths = built
            self.assertEqual(desc['window_log'], 20)

            old_norm = root / 'old.norm'
            new_norm = root / 'new.norm'
            delta.normalize_apk(old_apk, old_norm)
            new_norm_info = delta.normalize_apk(new_apk, new_norm)
            self.assertIsNotNone(new_norm_info)

            # Parse ZSTD frame header directly and verify Frame_Content_Size == len(new_normalized_apk)
            header = delta.read_zstd_frame_header(paths['patch'])
            self.assertIsNotNone(header)
            self.assertEqual(header['frame_content_size'], new_norm_info['norm_size'])
            self.assertLessEqual(header['window_size'], 1 << desc['window_log'])

            dict_data = zstd.ZstdCompressionDict(old_norm.read_bytes(), dict_type=zstd.DICT_TYPE_RAWCONTENT)
            dctx = zstd.ZstdDecompressor(dict_data=dict_data, max_window_size=1 << desc['window_log'])
            restored_norm = root / 'restored.norm'
            with paths['patch'].open('rb') as src, restored_norm.open('wb') as dst:
                dctx.copy_stream(src, dst)

            rebuilt = root / 'rebuilt.apk'
            delta.reattach_signing_block(restored_norm, paths['signature_block'].read_bytes(), rebuilt)
            self.assertEqual(rebuilt.read_bytes(), new_bytes)

    def test_real_zstd_cli_roundtrip_and_frame_content_size(self):
        cli = shutil.which('zstd')
        if cli is None:
            self.skipTest('zstd CLI not installed')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_apk = root / 'old.apk'
            new_apk = root / 'new.apk'
            shared = hashlib.sha256(b'cli-seed').digest() * 4096
            make_synthetic_apk(old_apk, shared, sig_payload=b'sig-v1')
            new_bytes = make_synthetic_apk(new_apk, shared[:65536] + b'PATCHED' + shared[65543:], sig_payload=b'sig-v2-longer')
            new_sha = hashlib.sha256(new_bytes).hexdigest()
            url_for = lambda name: f'https://github.com/owner/repo/releases/download/org.example.app-library/{name}'

            # Verify both adaptive window_log (20) and max 256 MiB window_log (28 with --memory=256MB)
            for requested_wlog, expected_wlog in ((None, 20), (28, 28)):
                case_dir = root / f'cli-{expected_wlog}'
                case_dir.mkdir()
                with patch('wystore_library.delta._load_zstandard', return_value=None):
                    built = delta.build_apk_delta(
                        old_apk, new_apk, case_dir, url_for,
                        from_version_code=6, to_artifact_sha256=new_sha,
                        min_target_bytes=1024,
                        window_log=requested_wlog,
                    )
                self.assertIsNotNone(built)
                desc, paths = built
                self.assertEqual(desc['window_log'], expected_wlog)

                old_norm = case_dir / 'old.norm'
                new_norm = case_dir / 'new.norm'
                delta.normalize_apk(old_apk, old_norm)
                new_norm_info = delta.normalize_apk(new_apk, new_norm)
                self.assertIsNotNone(new_norm_info)

                header = delta.read_zstd_frame_header(paths['patch'])
                self.assertIsNotNone(header)
                self.assertEqual(header['frame_content_size'], new_norm_info['norm_size'])
                self.assertLessEqual(header['window_size'], 1 << desc['window_log'])

                restored_norm = case_dir / 'restored_cli.norm'
                run_kwargs = {'capture_output': True, 'text': True, 'check': False}
                if hasattr(subprocess, 'CREATE_NO_WINDOW'):
                    run_kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
                res = subprocess.run(
                    [cli, '-d', f'--patch-from={old_norm}', f'--long={expected_wlog}', '--force', '--quiet', '-o', str(restored_norm), str(paths['patch'])],
                    **run_kwargs,
                )
                self.assertEqual(res.returncode, 0, res.stderr)

                rebuilt = case_dir / 'rebuilt_cli.apk'
                delta.reattach_signing_block(restored_norm, paths['signature_block'].read_bytes(), rebuilt)
                self.assertEqual(rebuilt.read_bytes(), new_bytes)
