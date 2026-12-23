import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from subprocess import CompletedProcess
import zipfile
import hashlib
from wystore_library.compatibility import collect_compatibility, ProfileIncompatible
from wystore_library.profiles import load_profiles

class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.profile = load_profiles(Path('delivery-profiles.json'))['px_9a']
        self.device = {k:self.profile[k] for k in ('sdk','abis','density','locale')}
        with zipfile.ZipFile(self.root/'base.apk','w') as z: z.writestr('lib/arm64-v8a/libx.so', b'x')
        data = (self.root/'base.apk').read_bytes()
        self.manifest = {'files':[{'name':'base.apk','role':'base','split':'','size':len(data),'sha256':hashlib.sha256(data).hexdigest()}]}
    def tools(self, args, **kwargs):
        output = "package: name='org.example.app' versionCode='1'\nsdkVersion:'26'\nlocales: '--_--' 'en' 'ru'\nuses-feature: name='android.hardware.camera'\n"
        if 'xmltree' in args: output = 'E: manifest (line=1)\n'
        return CompletedProcess(args, 0, output, '')
    def test_actual_metadata(self):
        with patch('wystore_library.compatibility.subprocess.run', side_effect=self.tools):
            result = collect_compatibility(self.root, self.manifest, self.profile, self.device)
        self.assertEqual(result['min_sdk'], 26)
        self.assertEqual(result['native_abis'], ['arm64-v8a'])
        self.assertIn('ru', result['languages'])
    def test_required_split_types_and_dependencies_must_be_present(self):
        def tools(args, **kwargs):
            if 'badging' in args: return self.tools(args, **kwargs)
            return CompletedProcess(args, 0, 'E: manifest (line=1)\n  A: android:requiredSplitTypes(0x0101064e)="base__abi"\n  E: uses-split (line=2)\n    A: android:name(0x01010003)="feature"\n', '')
        with patch('wystore_library.compatibility.subprocess.run', side_effect=tools):
            with self.assertRaisesRegex(ValueError, 'Incomplete'): collect_compatibility(self.root, self.manifest, self.profile, self.device)

    def test_digest_and_tool_failure_are_not_unavailability(self):
        self.manifest['files'][0]['sha256'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'changed'): collect_compatibility(self.root, self.manifest, self.profile, self.device)

    def test_missing_native_libraries_keeps_requested_constraint(self):
        with zipfile.ZipFile(self.root/'base.apk','w'): pass
        data = (self.root/'base.apk').read_bytes()
        self.manifest['files'][0].update(size=len(data), sha256=hashlib.sha256(data).hexdigest())
        with patch('wystore_library.compatibility.subprocess.run', side_effect=self.tools):
            result = collect_compatibility(self.root, self.manifest, self.profile, self.device)
        self.assertEqual(result['native_abis'], [])
        self.assertEqual(result['abis'], ['arm64-v8a'])

    def test_gles_typed_aapt2_xml_value_is_retained(self):
        def tools(args, **kwargs):
            if 'badging' in args:
                return self.tools(args, **kwargs)
            return CompletedProcess(args, 0, 'E: manifest (line=1)\n  E: uses-feature (line=2)\n    A: android:glEsVersion(0x01010281)=(type 0x11)0x30002\n', '')
        with patch('wystore_library.compatibility.subprocess.run', side_effect=tools):
            result = collect_compatibility(self.root, self.manifest, self.profile, self.device)
        self.assertEqual(result['gl_es_version'], 0x30002)

    def test_invalid_gles_xml_fails_instead_of_losing_constraint(self):
        def tools(args, **kwargs):
            if 'badging' in args:
                return self.tools(args, **kwargs)
            return CompletedProcess(args, 0, 'E: manifest (line=1)\n  A: android:glEsVersion(0x01010281)=(type 0x11)invalid\n', '')
        with patch('wystore_library.compatibility.subprocess.run', side_effect=tools):
            with self.assertRaisesRegex(ValueError, 'OpenGL ES'): collect_compatibility(self.root, self.manifest, self.profile, self.device)

    def test_device_mismatch_rejected(self):
        self.device['sdk'] = 29
        with self.assertRaises(ValueError): collect_compatibility(self.root, self.manifest, self.profile, self.device)
    def test_abi_incompatible(self):
        with zipfile.ZipFile(self.root/'base.apk','w') as z: z.writestr('lib/x86/libx.so', b'x')
        data = (self.root/'base.apk').read_bytes()
        self.manifest['files'][0].update(size=len(data), sha256=hashlib.sha256(data).hexdigest())
        with patch('wystore_library.compatibility.subprocess.run', side_effect=self.tools):
            with self.assertRaises(ProfileIncompatible) as error: collect_compatibility(self.root, self.manifest, self.profile, self.device)
        self.assertEqual(error.exception.reason, 'abi')

    def test_max_sdk_omitted_when_not_declared(self):
        with patch('wystore_library.compatibility.subprocess.run', side_effect=self.tools):
            result = collect_compatibility(self.root, self.manifest, self.profile, self.device)
        self.assertNotIn('max_sdk', result)

    def test_max_sdk_extracted_from_badging_and_xmltree_when_compatible(self):
        cases = [
            ("package: name='org.example.app' versionCode='1'\nsdkVersion:'26'\nmaxSdkVersion:'35'\n", 'E: manifest (line=1)\n', 35),
            ("package: name='org.example.app' versionCode='1'\nsdkVersion:'26'\n", 'E: manifest (line=1)\n  E: uses-sdk (line=2)\n    A: android:maxSdkVersion(0x01010271)=(type 0x10)0x25\n', 37),
            ("package: name='org.example.app' versionCode='1'\nsdkVersion:'26'\nmaxSdkVersion:'36'\n", 'E: manifest (line=1)\n  E: uses-sdk (line=2)\n    A: http://schemas.android.com/apk/res/android:maxSdkVersion(0x01010271)=36\n', 36),
        ]
        for badging, xml, expected in cases:
            with self.subTest(expected=expected):
                def tools(args, **kwargs):
                    return CompletedProcess(args, 0, xml if 'xmltree' in args else badging, '')
                with patch('wystore_library.compatibility.subprocess.run', side_effect=tools):
                    result = collect_compatibility(self.root, self.manifest, self.profile, self.device)
                self.assertEqual(result['max_sdk'], expected)

    def test_max_sdk_below_profile_sdk_raises_incompatible(self):
        cases = [
            ("package: name='org.example.app' versionCode='1'\nsdkVersion:'26'\nmaxSdkVersion:'34'\n", 'E: manifest (line=1)\n'),
            ("package: name='org.example.app' versionCode='1'\nsdkVersion:'26'\n", 'E: manifest (line=1)\n  E: uses-sdk (line=2)\n    A: android:maxSdkVersion(0x01010271)=34\n'),
        ]
        for badging, xml in cases:
            with self.subTest(xml=xml):
                def tools(args, **kwargs):
                    return CompletedProcess(args, 0, xml if 'xmltree' in args else badging, '')
                with patch('wystore_library.compatibility.subprocess.run', side_effect=tools):
                    with self.assertRaises(ProfileIncompatible) as error:
                        collect_compatibility(self.root, self.manifest, self.profile, self.device)
                self.assertEqual((error.exception.reason, error.exception.maximum_sdk), ('max_sdk', 34))

    def test_uses_permission_max_sdk_is_not_treated_as_app_max_sdk(self):
        badging = (
            "package: name='org.example.app' versionCode='1'\n"
            "sdkVersion:'26'\n"
            "uses-permission: name='android.permission.WRITE_EXTERNAL_STORAGE' maxSdkVersion='28'\n"
        )
        xml = (
            'E: manifest (line=1)\n'
            '  E: uses-sdk (line=2)\n'
            '    A: http://schemas.android.com/apk/res/android:minSdkVersion(0x0101020c)=26\n'
            '  E: uses-permission (line=3)\n'
            '    A: http://schemas.android.com/apk/res/android:name(0x01010003)="android.permission.WRITE_EXTERNAL_STORAGE"\n'
            '    A: http://schemas.android.com/apk/res/android:maxSdkVersion(0x01010271)=28\n'
        )
        def tools(args, **kwargs):
            return CompletedProcess(args, 0, xml if 'xmltree' in args else badging, '')
        with patch('wystore_library.compatibility.subprocess.run', side_effect=tools):
            result = collect_compatibility(self.root, self.manifest, self.profile, self.device)
        self.assertNotIn('max_sdk', result)

    def test_invalid_or_conflicting_max_sdk_fails_as_value_error(self):
        cases = [
            ("package: name='org.example.app' versionCode='1'\nsdkVersion:'26'\nmaxSdkVersion:'0'\n", 'E: manifest (line=1)\n'),
            ("package: name='org.example.app' versionCode='1'\nsdkVersion:'26'\nmaxSdkVersion:'abc'\n", 'E: manifest (line=1)\n'),
            ("package: name='org.example.app' versionCode='1'\nsdkVersion:'26'\nmaxSdkVersion:'25'\n", 'E: manifest (line=1)\n'),
            ("package: name='org.example.app' versionCode='1'\nsdkVersion:'26'\nmaxSdkVersion:'35'\n", 'E: manifest (line=1)\n  E: uses-sdk (line=2)\n    A: android:maxSdkVersion(0x01010271)=36\n'),
            ("package: name='org.example.app' versionCode='1'\nsdkVersion:'26'\n", 'E: manifest (line=1)\n  E: uses-sdk (line=2)\n    A: android:maxSdkVersion(0x01010271)=(type 0x10)invalid\n'),
        ]
        for badging, xml in cases:
            with self.subTest(badging=badging, xml=xml):
                def tools(args, **kwargs):
                    return CompletedProcess(args, 0, xml if 'xmltree' in args else badging, '')
                with patch('wystore_library.compatibility.subprocess.run', side_effect=tools):
                    with self.assertRaisesRegex(ValueError, 'maximum Android SDK') as error:
                        collect_compatibility(self.root, self.manifest, self.profile, self.device)
                self.assertNotIsInstance(error.exception, ProfileIncompatible)

    def test_optional_and_not_required_features_are_excluded(self):
        badging = '\n'.join([
            "package: name='org.example.app' versionCode='1'",
            "sdkVersion:'26'",
            "feature-group: label=''",
            "  uses-feature: name='android.hardware.camera'",
            "  uses-feature: name='android.hardware.touchscreen' required='true'",
            '  uses-feature: name=\'android.hardware.location\' required="true"',
            "  uses-feature: name='android.hardware.nfc' required='false'",
            '  uses-feature: name=\'android.hardware.bluetooth\' required="false"',
            "  uses-feature: name='android.hardware.telephony' required=false",
            "  uses-feature-not-required: name='android.hardware.microphone'",
            "  uses-implied-feature: name='android.hardware.wifi' reason='requested permission'",
        ]) + '\n'
        def tools(args, **kwargs):
            return CompletedProcess(args, 0, 'E: manifest (line=1)\n' if 'xmltree' in args else badging, '')
        with patch('wystore_library.compatibility.subprocess.run', side_effect=tools):
            result = collect_compatibility(self.root, self.manifest, self.profile, self.device)
        self.assertEqual(
            result['required_features'],
            ['android.hardware.camera', 'android.hardware.location', 'android.hardware.touchscreen'],
        )

    def test_malformed_uses_feature_required_attribute_is_rejected(self):
        badging = "package: name='org.example.app' versionCode='1'\nsdkVersion:'26'\nuses-feature: name='android.hardware.nfc' required='maybe'\n"
        def tools(args, **kwargs):
            return CompletedProcess(args, 0, 'E: manifest (line=1)\n' if 'xmltree' in args else badging, '')
        with patch('wystore_library.compatibility.subprocess.run', side_effect=tools):
            with self.assertRaisesRegex(ValueError, 'Malformed feature metadata'):
                collect_compatibility(self.root, self.manifest, self.profile, self.device)

    def test_profile_incompatible_max_sdk_constructor(self):
        plain = ProfileIncompatible('max_sdk')
        self.assertEqual((plain.reason, plain.maximum_sdk), ('max_sdk', None))
        detailed = ProfileIncompatible('max_sdk', maximum_sdk=34)
        self.assertEqual((detailed.reason, detailed.maximum_sdk), ('max_sdk', 34))
        for bad in (0, -1, True, '34'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ProfileIncompatible('max_sdk', maximum_sdk=bad)
