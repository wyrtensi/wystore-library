import hashlib
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from wystore_library import delta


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

    def test_build_apk_delta_emits_content_addressed_assets_when_below_threshold(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_apk = root / 'old.apk'
            new_apk = root / 'new.apk'
            make_synthetic_apk(old_apk, b'X' * 8192, sig_payload=b'old-sig')
            new_bytes = make_synthetic_apk(new_apk, b'X' * 7000 + b'Y' * 1192, sig_payload=b'new-sig-block')
            new_sha = hashlib.sha256(new_bytes).hexdigest()

            def fake_compressor(old_norm, new_norm, patch_out):
                patch_out.write_bytes(b'compact-zstd-patch')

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

            # Patch is >= 75% of target size -> rejected
            def huge_compressor(old_norm, new_norm, patch_out):
                patch_out.write_bytes(b'P' * len(new_bytes))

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
        self.assertEqual(delta.DEFAULT_COMPRESSION_LEVEL, 15)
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
                patch_out.write_bytes(b'P' * int(len(new_bytes) * 0.70))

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
                compressor=lambda _o, _n, dst: Path(dst).write_bytes(b'small-patch'),
            )
            self.assertIsNotNone(built)
            self.assertEqual(built[0]['window_log'], 24)

            with self.assertRaises(ValueError):
                delta.build_apk_delta(
                    old_apk, new_apk, root, url_for,
                    from_version_code=1, to_artifact_sha256=new_sha,
                    min_target_bytes=1024, window_log=32,
                    compressor=lambda _o, _n, dst: Path(dst).write_bytes(b'small-patch'),
                )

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
                Path(patch_out).write_bytes(b'fake-zstd-frame')

            with patch('wystore_library.delta.generate_zstd_patch', side_effect=fake_generate):
                built = delta.build_apk_delta(
                    old_apk, new_apk, root, url_for,
                    from_version_code=3, to_artifact_sha256=new_sha,
                    min_target_bytes=1024,
                )
            self.assertIsNotNone(built)
            self.assertEqual(captured, [(15, 20)])
            self.assertEqual(built[0]['window_log'], 20)

    def test_real_zstd_roundtrip_with_adaptive_window_log(self):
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

            built = delta.build_apk_delta(
                old_apk, new_apk, root, url_for,
                from_version_code=5, to_artifact_sha256=new_sha,
                min_target_bytes=1024,
            )
            self.assertIsNotNone(built)
            desc, paths = built
            self.assertEqual(desc['window_log'], 20)

            old_norm = root / 'old.norm'
            delta.normalize_apk(old_apk, old_norm)
            dict_data = zstd.ZstdCompressionDict(old_norm.read_bytes(), dict_type=zstd.DICT_TYPE_RAWCONTENT)
            dctx = zstd.ZstdDecompressor(dict_data=dict_data, max_window_size=1 << desc['window_log'])
            restored_norm = root / 'restored.norm'
            with paths['patch'].open('rb') as src, restored_norm.open('wb') as dst:
                dctx.copy_stream(src, dst)

            rebuilt = root / 'rebuilt.apk'
            delta.reattach_signing_block(restored_norm, paths['signature_block'].read_bytes(), rebuilt)
            self.assertEqual(rebuilt.read_bytes(), new_bytes)
