import unittest
from pathlib import Path
from wystore_library.profiles import load_profiles, profile_fingerprint

class ProfilesTests(unittest.TestCase):
    def test_registry_and_fingerprint(self):
        profiles = load_profiles(Path('delivery-profiles.json'))
        self.assertEqual(len({profile_fingerprint(p) for p in profiles.values()}), len(profiles))
        self.assertEqual(profiles['legacy_armv7_ru']['abis'], ['armeabi-v7a'])
        self.assertEqual(profiles['legacy_arm64_en']['base'], 'op_3')
        self.assertEqual(profiles['legacy_arm64_ru']['base'], 'op_3')
        self.assertEqual(len(profile_fingerprint(profiles['px_9a'])), 64)
        self.assertNotEqual(profile_fingerprint(profiles['px_9a']), profile_fingerprint(profiles['modern_arm64_ru']))
    def test_reject_invalid(self):
        with self.assertRaises(ValueError): profile_fingerprint({'id':'x'})

    def test_android14_and_android17_profiles(self):
        profiles = load_profiles(Path('delivery-profiles.json'))
        expected = {
            'android14_arm64_en': {'id': 'android14_arm64_en', 'base': 'px_9a', 'sdk': 34, 'abis': ['arm64-v8a'], 'density': 420, 'locale': 'en_US'},
            'android14_arm64_ru': {'id': 'android14_arm64_ru', 'base': 'px_9a', 'sdk': 34, 'abis': ['arm64-v8a'], 'density': 420, 'locale': 'ru_RU'},
            'android17_arm64_en': {'id': 'android17_arm64_en', 'base': 'px_9a', 'sdk': 37, 'abis': ['arm64-v8a'], 'density': 480, 'locale': 'en_US'},
            'android17_arm64_ru': {'id': 'android17_arm64_ru', 'base': 'px_9a', 'sdk': 37, 'abis': ['arm64-v8a'], 'density': 480, 'locale': 'ru_RU'},
        }
        for profile_id, definition in expected.items():
            self.assertEqual(profiles[profile_id], definition)

    def test_existing_profile_fingerprints_unchanged(self):
        profiles = load_profiles(Path('delivery-profiles.json'))
        expected = {
            'px_9a': '70530b19b4e8d093ad7860d9d1ff917dfa84e4d573e9029207a5318e786be551',
            'modern_arm64_ru': '8734ac74040962198bd5e0567097587d4f22b8fe3462affeee816dc3a1d50af2',
            'legacy_arm64_en': '91cc26493d11810c8f04a37fa03497e556be1c6f73d130483d3b2e630e9eb103',
            'legacy_arm64_ru': 'bfc545382d85cca26a12ac52510dd69a78e2ce333b19b9408988e24334789e2f',
            'legacy_armv7_en': '1f5a19af795b870baa8e348fa48d82820cba897cc1c70306b1e226abc03ee70f',
            'legacy_armv7_ru': 'fb82da1b9fa1adfaa332d706e4394923030e10da3946fc4fcdb6aca3aee91c2a',
            'android9_arm64_en': 'be05300b1a1a01b7e63da9d8df1e2a5c558be09f3dee7b831bf4b63aae2344d2',
            'android9_arm64_ru': 'dd34bd49045a6d0eb1f4351ab95578fcb34ec50f82213af3ee6a03de1fe039e0',
            'android12_arm64_en': 'b46a053e2d89cdb497864cefc1b75ada16dd86f7ac9dceae3d8c6fcb5f69dbad',
            'android12_arm64_ru': '5a2267b4736decfe804b29899f1f137060dde5906293c25dda370e1fe4ff3aad',
            'android13_arm64_en': '92895fa7549b617587b8424e0e13ffcf98fbd5405e01fd2e28a133568ac1633d',
            'android13_arm64_ru': 'b23f7adb65a6a5f447ff8185436c3502b6fc52d5bded813093149ee9f2c00e35',
            'android16_arm64_en': '2ef808a1bf89123640233b5e1890fe12353a73e1956c8b9109ed45a8de2f6a7c',
            'android16_arm64_ru': '9fad77fdc89e8b8dd671b3a7ecb6febde6074f9e3e3e94bbe93574fe64b6e192',
            'android12_armv7_en': '1108100f0f480b96380a24c7d638f15618c82cb6ddff7cc0ee3295e3cd5bd145',
            'android12_armv7_ru': '2830283704806e77a6c06ecc8a4f0d5a9d2ac823a35a01347263e15e315f04ee',
            'android13_x86_64_en': 'f4d3e6dd6e6f38ccfa491eb8bd9a2838da32b208aa1a87033ff85cf96973fdec',
            'android13_x86_64_ru': 'b8b764e9a5c9d8ca06ede89547ee24fd1cbfe9b4b9a03363cd728e0e49d09163',
        }
        for profile_id, fingerprint in expected.items():
            self.assertEqual(profile_fingerprint(profiles[profile_id]), fingerprint)

class MinimumSdkTests(unittest.TestCase):
    def test_minimum_above_requested_sdk_is_typed_even_without_selected_signer(self):
        from subprocess import CompletedProcess
        from unittest.mock import patch
        from wystore_library.verification import inspect_apk_details
        from wystore_library.compatibility import ProfileIncompatible
        signature = 'V3.1 Signer: (minSdkVersion=33, maxSdkVersion=100) certificate SHA-256 digest: ' + 'a'*64 + '\nV3.1 Signer: (minSdkVersion=33, maxSdkVersion=100) certificate SHA-1 digest: ' + 'b'*40
        badging = "package: name='org.example.app' versionCode='1'\nminSdkVersion:'33'"
        with patch('wystore_library.verification.subprocess.run', side_effect=[CompletedProcess([],0,signature,''), CompletedProcess([],0,badging,'')]):
            with self.assertRaises(ProfileIncompatible) as error: inspect_apk_details('base.apk', 29)
        self.assertEqual((error.exception.reason, error.exception.minimum_sdk), ('min_sdk',33))

    def test_malformed_signer_does_not_become_unavailability(self):
        from subprocess import CompletedProcess
        from unittest.mock import patch
        from wystore_library.verification import inspect_apk_details
        from wystore_library.compatibility import ProfileIncompatible
        badging = "package: name='org.example.app' versionCode='1'\nminSdkVersion:'33'"
        with patch('wystore_library.verification.subprocess.run', side_effect=[CompletedProcess([],0,'broken',''), CompletedProcess([],0,badging,'')]):
            with self.assertRaises(ValueError) as error: inspect_apk_details('base.apk', 29)
        self.assertNotIsInstance(error.exception, ProfileIncompatible)

class IncompatibleSetVerificationTests(unittest.TestCase):
    def test_wrong_package_is_not_reported_as_unavailable(self):
        import hashlib
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from wystore_library import verification
        from wystore_library.compatibility import ProfileIncompatible
        with TemporaryDirectory() as tmp:
            root = Path(tmp); (root/'base.apk').write_bytes(b'base')
            digest = hashlib.sha256(b'base').hexdigest()
            manifest = {'schema':'playfetch/v1', 'device':{'sdk':29}, 'app':{'package':'org.example.app','version_code':1}, 'files':[{'name':'base.apk','role':'base','size':4,'local':{'sha256':digest},'play_sha256':digest}]}
            other = verification.ApkInspection('org.example.other', 1, '', {'a'*64}, {'b'*40}, min_sdk=33)
            with patch('wystore_library.verification.inspect_apk_details', side_effect=[ProfileIncompatible('min_sdk',33), other]):
                with self.assertRaisesRegex(ValueError, 'package or version mismatch') as error:
                    verification.verify_manifest(manifest, root, 'org.example.app', 1, None, sdk=29)
            self.assertNotIsInstance(error.exception, ProfileIncompatible)

    def test_corrupt_split_is_not_reported_as_unavailable(self):
        import hashlib
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from wystore_library import verification
        from wystore_library.compatibility import ProfileIncompatible
        with TemporaryDirectory() as tmp:
            root=Path(tmp); (root/'base.apk').write_bytes(b'base'); (root/'split.apk').write_bytes(b'broken')
            digest=hashlib.sha256(b'base').hexdigest()
            files=[{'name':'base.apk','role':'base','size':4,'local':{'sha256':digest},'play_sha256':digest}, {'name':'split.apk','role':'split','split':'config.en','size':1,'local':{'sha256':digest},'play_sha256':digest}]
            manifest={'schema':'playfetch/v1','device':{'sdk':29},'app':{'package':'org.example.app','version_code':1},'files':files}
            base=verification.ApkInspection('org.example.app',1,'',{'a'*64},{'b'*40},min_sdk=33)
            with patch('wystore_library.verification.inspect_apk_details', side_effect=[ProfileIncompatible('min_sdk',33),base]):
                with self.assertRaisesRegex(ValueError, 'hash or size') as error: verification.verify_manifest(manifest, root, 'org.example.app', 1, None, sdk=29)
            self.assertNotIsInstance(error.exception, ProfileIncompatible)
