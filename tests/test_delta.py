import hashlib
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path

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
            self.assertEqual(desc['window_log'], delta.DEFAULT_WINDOW_LOG)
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
