import copy
import hashlib
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from wystore_library.variant_sync import run
from wystore_library.profiles import load_profiles


class VariantSyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = self.root / 'apps.json'
        self.config.write_text(json.dumps({'schema': 1, 'apps': [{'package': 'org.example.app', 'name': 'Example', 'profiles': ['px_9a']}]}))
        self.profiles = load_profiles('delivery-profiles.json')
        self.client, self.publisher = Mock(), Mock()
        self.publisher.read_index.return_value = {'schema': 1, 'entries': []}
        self.publisher.read_index.side_effect = lambda: copy.deepcopy(self.committed or self.publisher.read_index.return_value)
        self.client.info.side_effect = lambda package, profile: {'app': {'package': package, 'version_code': 2, 'version_name': '2', 'free': True}, 'device': {k: self.profiles[profile][k] for k in ('sdk', 'abis', 'density', 'locale')}}
        def pull(package, profile, version, folder):
            (folder / 'base.apk').write_bytes(b'abc')
            return {'device': self.client.info(package, profile)['device']}
        self.client.pull.side_effect = pull
        self.publisher.publish_application.side_effect = lambda package, paths, expected, **kw: {name: f'https://github.com/owner/repo/releases/download/{package}-library/{name}' for name in expected}
        self.committed = {}
        self.events = []
        self.publisher.publish_index.side_effect = lambda path: (self.committed.update(json.loads(path.read_text(encoding='utf-8'))), self.events.append('index'))
        self.publisher.cleanup_applications.side_effect = lambda apps, profiles, **kwargs: self.events.append('cleanup')
        self.verified = {'package': 'org.example.app', 'version_code': 2, 'certificate_sha256': ['c' * 64], 'files': [{'name': 'base.apk', 'size': 3, 'sha256': hashlib.sha256(b'abc').hexdigest(), 'role': 'base', 'split': ''}]}

    @patch('wystore_library.variant_sync.collect_compatibility', return_value={'min_sdk': 26})
    @patch('wystore_library.variant_sync.verify_manifest')
    def test_migrates_all_profiles_deduplicates_and_commits_before_cleanup(self, verify, compatibility):
        verify.return_value = self.verified
        self.assertTrue(run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles))
        app = self.committed['applications'][0]
        self.assertEqual({v['id'] for v in app['variants']}, set(self.profiles))
        self.assertEqual(len(app['artifacts']), 1)
        self.assertEqual(len(self.committed['entries']), 1)
        self.assertEqual(self.committed['entries'][0]['assets'][0]['name'], self.verified['files'][0]['sha256'] + '.apk')
        self.assertEqual(self.events, ['index', 'cleanup'])
        self.assertEqual(self.client.pull.call_count, len(self.profiles))

    @patch('wystore_library.variant_sync.collect_compatibility', return_value={'min_sdk': 26})
    @patch('wystore_library.variant_sync.verify_manifest')
    def test_noop_retries_cleanup_without_pulls_or_index_write(self, verify, compatibility):
        verify.return_value = self.verified
        run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles)
        self.publisher.read_index.return_value = copy.deepcopy(self.committed)
        self.client.pull.reset_mock(); self.publisher.publish_index.reset_mock(); self.publisher.publish_application.reset_mock(); self.publisher.cleanup_applications.reset_mock()
        self.assertFalse(run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles))
        self.client.pull.assert_not_called(); self.publisher.publish_index.assert_not_called(); self.publisher.publish_application.assert_not_called()
        self.publisher.cleanup_applications.assert_called_once()

    @patch('wystore_library.variant_sync.verify_manifest', side_effect=ValueError('signature failure'))
    def test_verification_failure_does_not_commit_or_clean(self, verify):
        with self.assertRaisesRegex(ValueError, 'signature failure'):
            run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles)
        self.publisher.publish_index.assert_not_called(); self.publisher.cleanup_applications.assert_not_called()

    @patch('wystore_library.variant_sync.collect_compatibility')
    @patch('wystore_library.variant_sync.verify_manifest')
    def test_incompatible_profile_recorded_and_not_downloaded_again(self, verify, compatibility):
        from wystore_library.compatibility import ProfileIncompatible
        verify.return_value = self.verified
        def compatible(folder, verified, profile, device):
            if profile['id'] == 'legacy_armv7_en':
                raise ProfileIncompatible('abi')
            return {'min_sdk': 26}
        compatibility.side_effect = compatible
        run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles)
        self.assertEqual(self.committed['applications'][0]['unavailable'][0]['id'], 'legacy_armv7_en')
        self.publisher.read_index.return_value = copy.deepcopy(self.committed)
        self.client.pull.reset_mock(); self.publisher.publish_index.reset_mock()
        self.assertFalse(run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles))
        self.client.pull.assert_not_called(); self.publisher.publish_index.assert_not_called()

    @patch('wystore_library.variant_sync.collect_compatibility', return_value={'min_sdk': 26})
    @patch('wystore_library.variant_sync.verify_manifest')
    def test_legacy_default_newer_than_play_requests_and_verifies_published_version(self, verify, compatibility):
        old = {'package': 'org.example.app', 'profile': 'px_9a', 'version_code': 3, 'version_name': '3.0', 'certificate_sha256': ['c' * 64]}
        self.publisher.read_index.return_value['entries'] = [old]
        verify.side_effect = lambda manifest, folder, package, version, certs, **kwargs: {**self.verified, 'version_code': version}
        run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles)
        default_pull = next(c for c in self.client.pull.call_args_list if c.args[1] == 'px_9a')
        self.assertEqual(default_pull.args[2], 3)
        self.assertEqual(verify.call_args_list[0].args[3:5], (3, ['c' * 64]))
        default = next(v for v in self.committed['applications'][0]['variants'] if v['id'] == 'px_9a')
        self.assertEqual((default['version_code'], default['version_name']), (3, '3.0'))
        self.assertEqual(self.committed['entries'][0]['version_code'], 3)

    @patch('wystore_library.variant_sync.collect_compatibility', return_value={'min_sdk': 26})
    @patch('wystore_library.variant_sync.verify_manifest')
    def test_later_application_failure_preserves_checkpointed_application(self, verify, compatibility):
        self.config.write_text(json.dumps({'schema': 1, 'apps': [{'package': 'org.example.app', 'profiles': ['px_9a']}, {'package': 'org.example.other', 'profiles': ['px_9a']}]}))
        verify.return_value = self.verified
        original_info = self.client.info.side_effect
        def info(package, profile):
            if package == 'org.example.other':
                raise RuntimeError('Play unavailable')
            return original_info(package, profile)
        self.client.info.side_effect = info
        with self.assertRaisesRegex(RuntimeError, 'Play unavailable'):
            run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles)
        self.publisher.publish_index.assert_called_once()
        self.publisher.cleanup_applications.assert_called_once()
        self.assertEqual(self.committed['applications'][0]['package'], 'org.example.app')
        self.assertEqual(self.committed['migration_pending'], ['org.example.other'])

    @patch('wystore_library.variant_sync.collect_compatibility', return_value={'min_sdk': 26})
    @patch('wystore_library.variant_sync.verify_manifest')
    def test_partial_migration_keeps_legacy_entries_and_pending_packages(self, verify, compatibility):
        self.config.write_text(json.dumps({'schema': 1, 'apps': [{'package': 'org.example.app', 'profiles': ['px_9a']}, {'package': 'org.example.other', 'profiles': ['px_9a']}]}))
        old = {'package': 'org.example.other', 'profile': 'px_9a', 'version_code': 1, 'certificate_sha256': ['d' * 64]}
        self.publisher.read_index.return_value['entries'] = [old]
        verify.return_value = self.verified
        run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles, packages=['org.example.app'])
        self.assertIn(old, self.committed['entries'])
        self.assertEqual(self.committed['migration_pending'], ['org.example.other'])

    @patch('wystore_library.variant_sync.collect_compatibility', return_value={'min_sdk': 26})
    @patch('wystore_library.variant_sync.verify_manifest')
    def test_updated_profile_checks_prior_signer_and_reuses_other_variants(self, verify, compatibility):
        verify.return_value = self.verified
        run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles)
        self.publisher.read_index.return_value = copy.deepcopy(self.committed)
        self.committed.clear(); self.client.pull.reset_mock(); verify.reset_mock()
        changed_profiles = copy.deepcopy(self.profiles)
        changed_profiles['legacy_armv7_en']['density'] = 321
        run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, changed_profiles)
        self.assertEqual(self.client.pull.call_count, 1)
        self.assertEqual(self.client.pull.call_args.args[1], 'legacy_armv7_en')
        self.assertEqual(verify.call_args.args[4], ['c' * 64])
        self.assertEqual(len(self.committed['applications'][0]['artifacts']), 1)

    @patch('wystore_library.variant_sync.collect_compatibility', return_value={'min_sdk': 26})
    @patch('wystore_library.variant_sync.verify_manifest')
    def test_play_rollback_preserves_newer_canonical_variants(self, verify, compatibility):
        verify.return_value = self.verified
        run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles)
        self.publisher.read_index.return_value = copy.deepcopy(self.committed)
        self.client.info.side_effect = lambda package, profile: {'app': {'package': package, 'version_code': 1, 'version_name': '1', 'free': True}}
        self.client.pull.reset_mock(); self.publisher.publish_index.reset_mock()
        self.assertFalse(run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles))
        self.client.pull.assert_not_called(); self.publisher.publish_index.assert_not_called()

    @patch('wystore_library.variant_sync.collect_compatibility', return_value={'min_sdk': 26})
    @patch('wystore_library.variant_sync.verify_manifest')
    def test_unavailable_play_profile_is_recorded_without_pull(self, verify, compatibility):
        verify.return_value = self.verified
        original = self.client.info.side_effect
        def info(package, profile):
            if profile == 'legacy_armv7_en':
                return {'app': {'package': package, 'version_code': 0, 'version_name': '', 'free': True}}
            return original(package, profile)
        self.client.info.side_effect = info
        run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles)
        unavailable = self.committed['applications'][0]['unavailable'][0]
        self.assertEqual((unavailable['id'], unavailable['version_code'], unavailable['reason']), ('legacy_armv7_en', 0, 'play_unavailable'))
        self.assertFalse(any(call.args[1] == 'legacy_armv7_en' for call in self.client.pull.call_args_list))
        self.publisher.read_index.return_value = copy.deepcopy(self.committed)
        self.client.pull.reset_mock(); self.publisher.publish_index.reset_mock()
        self.assertFalse(run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles))
        self.client.pull.assert_not_called(); self.publisher.publish_index.assert_not_called()

    def test_missing_default_play_version_stops_migration(self):
        self.client.info.return_value = {'app': {'package': 'org.example.app', 'version_code': 0, 'version_name': '', 'free': True}}
        self.client.info.side_effect = None
        with self.assertRaisesRegex(ValueError, 'default'):
            run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles)
        self.publisher.publish_index.assert_not_called()

    @patch('wystore_library.variant_sync.collect_compatibility', return_value={'min_sdk': 26})
    @patch('wystore_library.variant_sync.verify_manifest')
    def test_releases_each_profile_and_application_staging_before_next_download(self, verify, compatibility):
        self.config.write_text(json.dumps({'schema': 1, 'apps': [{'package': 'org.example.app', 'profiles': ['px_9a']}, {'package': 'org.example.other', 'profiles': ['px_9a']}]}))
        verify.return_value = self.verified
        profile_folders, first_app_files = [], []
        def pull(package, profile, version, folder):
            self.assertTrue(all(not previous.exists() for previous in profile_folders))
            if package == 'org.example.other' and profile == 'px_9a':
                self.assertTrue(first_app_files)
                self.assertTrue(all(not path.exists() for path in first_app_files))
            profile_folders.append(folder)
            (folder / 'base.apk').write_bytes(b'abc')
            return {'device': {k: self.profiles[profile][k] for k in ('sdk', 'abis', 'density', 'locale')}}
        self.client.pull.side_effect = pull
        def publish(package, paths, expected, **kwargs):
            self.assertTrue(all(path.is_file() for path in paths))
            if package == 'org.example.app':
                first_app_files.extend(paths)
            return {name: f'https://github.com/owner/repo/releases/download/{package}-library/{name}' for name in expected}
        self.publisher.publish_application.side_effect = publish
        run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles)
        self.assertEqual(self.events, ['index', 'cleanup', 'index', 'cleanup'])

    @patch('wystore_library.variant_sync.collect_compatibility', return_value={'min_sdk': 26})
    @patch('wystore_library.variant_sync.verify_manifest')
    def test_concurrent_index_change_refuses_second_checkpoint(self, verify, compatibility):
        self.config.write_text(json.dumps({'schema': 1, 'apps': [{'package': 'org.example.app', 'profiles': ['px_9a']}, {'package': 'org.example.other', 'profiles': ['px_9a']}]}))
        verify.return_value = self.verified
        original = self.publisher.read_index.side_effect
        reads = []
        def read_index():
            value = original()
            if reads:
                value['external_change'] = True
            reads.append(True)
            return value
        self.publisher.read_index.side_effect = read_index
        with self.assertRaisesRegex(RuntimeError, 'changed during synchronization'):
            run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles)
        self.publisher.publish_index.assert_called_once()
        self.assertEqual(len(self.committed['applications']), 1)
        self.assertEqual(self.committed['migration_pending'], ['org.example.other'])

    def test_unavailable_pinned_delivery_keeps_previous_index_and_release(self):
        old = {'package': 'org.example.app', 'profile': 'px_9a', 'version_code': 3, 'version_name': '3.0', 'certificate_sha256': ['c' * 64]}
        self.publisher.read_index.return_value['entries'] = [old]
        self.client.pull.side_effect = RuntimeError('Pinned delivery unavailable')
        with self.assertRaisesRegex(RuntimeError, 'Pinned delivery unavailable'):
            run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles)
        self.assertEqual(self.client.pull.call_args.args[2], 3)
        self.publisher.publish_index.assert_not_called()
        self.publisher.cleanup_applications.assert_not_called()
        self.assertEqual(self.publisher.read_index.return_value['entries'], [old])

    @patch('wystore_library.variant_sync.collect_compatibility', return_value={'min_sdk': 26})
    @patch('wystore_library.variant_sync.verify_manifest')
    def test_cleanup_retry_precedes_later_application_failure(self, verify, compatibility):
        verify.return_value = self.verified
        run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles)
        self.publisher.cleanup_applications.reset_mock()
        self.client.info.side_effect = RuntimeError('Play unavailable')
        with self.assertRaisesRegex(RuntimeError, 'Play unavailable'):
            run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles)
        self.publisher.cleanup_applications.assert_called_once()

    @patch('wystore_library.variant_sync.collect_compatibility', return_value={'min_sdk': 26})
    @patch('wystore_library.variant_sync.verify_manifest')
    def test_each_checkpoint_cleans_only_its_application(self, verify, compatibility):
        self.config.write_text(json.dumps({'schema': 1, 'apps': [{'package': 'org.example.app', 'profiles': ['px_9a']}, {'package': 'org.example.other', 'profiles': ['px_9a']}]}))
        verify.return_value = self.verified
        run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles)
        calls = self.publisher.cleanup_applications.call_args_list
        self.assertEqual([[a['package'] for a in c.args[0]] for c in calls], [['org.example.app'], ['org.example.other']])
        self.assertEqual([c.kwargs['configured_packages'] for c in calls], [{'org.example.app'}, {'org.example.other'}])

    @patch('wystore_library.variant_sync.collect_compatibility', return_value={'min_sdk': 26})
    @patch('wystore_library.variant_sync.verify_manifest')
    def test_first_application_failure_still_syncs_and_checkpoints_later_applications(self, verify, compatibility):
        self.config.write_text(json.dumps({'schema': 1, 'apps': [{'package': 'org.example.bad', 'profiles': ['px_9a']}, {'package': 'org.example.good', 'profiles': ['px_9a']}]}))
        verify.side_effect = lambda manifest, folder, package, version, certs, **kwargs: {**self.verified, 'package': package}
        original_info = self.client.info.side_effect
        def info(package, profile):
            if package == 'org.example.bad':
                raise RuntimeError('Play temporary error')
            return original_info(package, profile)
        self.client.info.side_effect = info
        with self.assertRaisesRegex(RuntimeError, 'Play temporary error'):
            run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles)
        self.publisher.publish_index.assert_called_once()
        self.assertEqual([a['package'] for a in self.committed['applications']], ['org.example.good'])
        self.assertEqual(self.committed['migration_pending'], ['org.example.bad'])

    @patch('wystore_library.variant_sync.collect_compatibility')
    @patch('wystore_library.variant_sync.verify_manifest')
    def test_max_sdk_incompatibility_records_reason_and_maximum_sdk(self, verify, compatibility):
        from wystore_library.compatibility import ProfileIncompatible
        verify.return_value = self.verified
        def compatible(folder, verified, profile, device):
            if profile['id'] == 'android17_arm64_en':
                raise ProfileIncompatible('max_sdk', maximum_sdk=36)
            return {'min_sdk': 26}
        compatibility.side_effect = compatible
        run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles)
        unavailable = self.committed['applications'][0]['unavailable']
        self.assertEqual(len(unavailable), 1)
        self.assertEqual((unavailable[0]['id'], unavailable[0]['reason'], unavailable[0]['maximum_sdk']), ('android17_arm64_en', 'max_sdk', 36))

    @patch('wystore_library.variant_sync.collect_compatibility', return_value={'min_sdk': 26})
    @patch('wystore_library.variant_sync.verify_manifest')
    def test_version_upgrade_builds_publishes_and_indexes_static_delta(self, verify, compatibility):
        from test_delta import make_synthetic_apk, make_zstd_frame_stub
        from wystore_library import delta

        v2_apk = self.root / 'v2.apk'
        v3_apk = self.root / 'v3.apk'
        v2_bytes = make_synthetic_apk(v2_apk, b'A' * 8192, sig_payload=b'sig-v2')
        v3_bytes = make_synthetic_apk(v3_apk, b'A' * 7000 + b'B' * 1192, sig_payload=b'sig-v3')
        v2_sha = hashlib.sha256(v2_bytes).hexdigest()
        v3_sha = hashlib.sha256(v3_bytes).hexdigest()

        # First sync publishes version 2
        self.client.pull.side_effect = lambda pkg, prof, ver, folder: (
            (folder / 'base.apk').write_bytes(v2_bytes if ver == 2 else v3_bytes),
            {'device': self.client.info(pkg, prof)['device']},
        )[1]
        verify.side_effect = lambda manifest, folder, pkg, ver, certs, **kw: {
            'package': pkg,
            'version_code': ver,
            'certificate_sha256': ['c' * 64],
            'files': [{
                'name': 'base.apk',
                'size': len(v2_bytes if ver == 2 else v3_bytes),
                'sha256': v2_sha if ver == 2 else v3_sha,
                'role': 'base',
                'split': '',
            }],
        }
        run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles)
        self.assertNotIn('deltas', self.committed['applications'][0])

        # Second sync upgrades to version 3 and builds delta from v2 -> v3
        self.publisher.read_index.return_value = copy.deepcopy(self.committed)
        self.committed.clear()
        self.publisher.publish_application.reset_mock()
        self.client.info.side_effect = lambda pkg, prof: {
            'app': {'package': pkg, 'version_code': 3, 'version_name': '3', 'free': True},
            'device': {k: self.profiles[prof][k] for k in ('sdk', 'abis', 'density', 'locale')},
        }
        self.publisher.download_asset.side_effect = lambda url, dst, expected_sha256: (
            Path(dst).write_bytes(v2_bytes),
            Path(dst),
        )[1]

        def fake_delta_builder(old_apk, new_apk, out_dir, url_for, *, from_version_code, to_artifact_sha256):
            return delta.build_apk_delta(
                old_apk, new_apk, out_dir, url_for,
                from_version_code=from_version_code,
                to_artifact_sha256=to_artifact_sha256,
                min_target_bytes=1024,
                compressor=lambda _old, new_norm, dst: Path(dst).write_bytes(
                    make_zstd_frame_stub(Path(new_norm).stat().st_size, payload=b'tiny-zstd-frame')
                ),
            )

        self.assertTrue(
            run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles, delta_builder=fake_delta_builder)
        )
        app = self.committed['applications'][0]
        self.assertIn('deltas', app)
        self.assertEqual(len(app['deltas']), 1)
        d = app['deltas'][0]
        self.assertEqual(d['from_version_code'], 2)
        self.assertEqual(d['to_artifact'], v3_sha)
        expected_assets = self.publisher.publish_application.call_args.args[2]
        self.assertIn(d['patch']['name'], expected_assets)
        self.assertIn(d['signature_block']['name'], expected_assets)

    @patch('wystore_library.variant_sync.collect_compatibility', return_value={'min_sdk': 26})
    @patch('wystore_library.variant_sync.verify_manifest')
    def test_staggered_profile_upgrade_preserves_live_delta_and_drops_missing_assets(self, verify, compatibility):
        from test_delta import make_synthetic_apk, make_zstd_frame_stub
        from wystore_library import delta

        arm64_v2 = make_synthetic_apk(self.root / 'arm64_v2.apk', b'A' * 8192, sig_payload=b'sig-a2')
        arm64_v3 = make_synthetic_apk(self.root / 'arm64_v3.apk', b'A' * 7200 + b'B' * 992, sig_payload=b'sig-a3')
        armv7_v2 = make_synthetic_apk(self.root / 'armv7_v2.apk', b'C' * 8192, sig_payload=b'sig-b2')
        armv7_v3 = make_synthetic_apk(self.root / 'armv7_v3.apk', b'C' * 7200 + b'D' * 992, sig_payload=b'sig-b3')
        blobs = {
            ('arm64', 2): (arm64_v2, hashlib.sha256(arm64_v2).hexdigest()),
            ('arm64', 3): (arm64_v3, hashlib.sha256(arm64_v3).hexdigest()),
            ('armv7', 2): (armv7_v2, hashlib.sha256(armv7_v2).hexdigest()),
            ('armv7', 3): (armv7_v3, hashlib.sha256(armv7_v3).hexdigest()),
        }
        by_sha = {sha: raw for raw, sha in blobs.values()}

        def abi_of(profile_id):
            return 'armv7' if 'armv7' in profile_id else 'arm64'

        versions = {pid: 2 for pid in self.profiles}
        self.client.info.side_effect = lambda pkg, prof: {
            'app': {'package': pkg, 'version_code': versions[prof], 'version_name': str(versions[prof]), 'free': True},
            'device': {k: self.profiles[prof][k] for k in ('sdk', 'abis', 'density', 'locale')},
        }

        def pull(pkg, prof, ver, folder):
            raw, _ = blobs[(abi_of(prof), ver)]
            (folder / 'base.apk').write_bytes(raw)
            return {'device': self.client.info(pkg, prof)['device']}

        self.client.pull.side_effect = pull
        verify.side_effect = lambda manifest, folder, pkg, ver, certs, **kw: {
            'package': pkg,
            'version_code': ver,
            'certificate_sha256': ['c' * 64],
            'files': [{
                'name': 'base.apk',
                'size': len((folder / 'base.apk').read_bytes()),
                'sha256': hashlib.sha256((folder / 'base.apk').read_bytes()).hexdigest(),
                'role': 'base',
                'split': '',
            }],
        }
        self.publisher.download_asset.side_effect = lambda url, dst, expected_sha256: (
            Path(dst).write_bytes(by_sha[expected_sha256]),
            Path(dst),
        )[1]

        def fake_delta_builder(old_apk, new_apk, out_dir, url_for, *, from_version_code, to_artifact_sha256):
            return delta.build_apk_delta(
                old_apk, new_apk, out_dir, url_for,
                from_version_code=from_version_code,
                to_artifact_sha256=to_artifact_sha256,
                min_target_bytes=1024,
                compressor=lambda _old, new_norm, dst: Path(dst).write_bytes(
                    make_zstd_frame_stub(Path(new_norm).stat().st_size, payload=b'patch-' + to_artifact_sha256[:8].encode())
                ),
            )

        # Run 1: publish v2 for all profiles
        run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles, delta_builder=fake_delta_builder)

        # Run 2: only arm64 profiles upgrade to v3
        for pid in self.profiles:
            if abi_of(pid) == 'arm64':
                versions[pid] = 3
        self.publisher.read_index.return_value = copy.deepcopy(self.committed)
        self.committed.clear()
        run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles, delta_builder=fake_delta_builder)
        arm64_delta = self.committed['applications'][0]['deltas'][0]
        self.assertEqual(arm64_delta['to_artifact'], blobs[('arm64', 3)][1])

        # Live release holds arm64_delta's assets
        live_assets = [
            {
                'id': idx + 1,
                'name': arm64_delta[kind]['name'],
                'size': arm64_delta[kind]['size'],
                'digest': 'sha256:' + arm64_delta[kind]['sha256'],
                'state': 'uploaded',
                'browser_download_url': arm64_delta[kind]['url'],
            }
            for idx, kind in enumerate(('patch', 'signature_block'))
        ]
        self.publisher.release.return_value = {'id': 10, 'tag_name': 'org.example.app-library', 'draft': False, 'assets': live_assets}

        # Run 3: armv7 profiles catch up to v3; arm64 delta must be preserved alongside new armv7 delta
        for pid in self.profiles:
            if abi_of(pid) == 'armv7':
                versions[pid] = 3
        self.publisher.read_index.return_value = copy.deepcopy(self.committed)
        run2_index = copy.deepcopy(self.committed)
        self.committed.clear()
        self.publisher.publish_application.reset_mock()
        run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles, delta_builder=fake_delta_builder)
        deltas_run3 = self.committed['applications'][0]['deltas']
        self.assertEqual({d['to_artifact'] for d in deltas_run3}, {blobs[('arm64', 3)][1], blobs[('armv7', 3)][1]})
        upload_paths = {p.name for p in self.publisher.publish_application.call_args.args[1]}
        expected_assets = self.publisher.publish_application.call_args.args[2]
        # Preserved arm64 delta is in expected but NOT re-uploaded in paths
        self.assertIn(arm64_delta['patch']['name'], expected_assets)
        self.assertNotIn(arm64_delta['patch']['name'], upload_paths)

        # Run 3b (retry from Run 2 state): if live release is missing the preserved patch asset, drop it safely without failing sync
        self.publisher.read_index.return_value = copy.deepcopy(run2_index)
        self.committed.clear()
        self.publisher.release.return_value = {'id': 10, 'tag_name': 'org.example.app-library', 'draft': False, 'assets': [live_assets[1]]}
        self.assertTrue(
            run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles, delta_builder=fake_delta_builder)
        )
        deltas_missing = self.committed['applications'][0]['deltas']
        self.assertEqual([d['to_artifact'] for d in deltas_missing], [blobs[('armv7', 3)][1]])

        # Run 3c: if publisher.release raises, sync still succeeds and drops preserved delta safely
        self.publisher.read_index.return_value = copy.deepcopy(run2_index)
        self.committed.clear()
        self.publisher.release.side_effect = RuntimeError('GitHub API 502')
        self.assertTrue(
            run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles, delta_builder=fake_delta_builder)
        )
        self.assertEqual([d['to_artifact'] for d in self.committed['applications'][0]['deltas']], [blobs[('armv7', 3)][1]])

    def test_preserved_deltas_filter_out_of_bounds_and_select_deltas_enforces_count_and_byte_caps(self):
        from wystore_library import delta, variant_sync

        tag = 'org.example.app-library'
        url_for = lambda name: f'https://github.com/owner/repo/releases/download/{tag}/{name}'
        mib = 1024 * 1024

        def make_delta(idx, *, to_sha, patch_size, sig_sha=None, sig_size=4096, window_log=26, from_vc=10):
            p_sha = f'{idx:064x}'
            s_sha = sig_sha or f'{(idx + 1000):064x}'
            p_name = f'delta-{p_sha}.zst'
            s_name = f'sigblock-{s_sha}.bin'
            return {
                'algorithm': 'ZSTD',
                'window_log': window_log,
                'from_version_code': from_vc,
                'from_norm_sha256': f'{(idx + 2000):064x}',
                'to_artifact': to_sha,
                'patch': {'name': p_name, 'sha256': p_sha, 'size': patch_size, 'url': url_for(p_name)},
                'signature_block': {'name': s_name, 'sha256': s_sha, 'size': sig_size, 'url': url_for(s_name)},
            }

        # Build 15 artifacts of 100 MiB each + 1 oversized (300 MiB) + 1 tiny (1 MiB)
        artifacts = {f'{i:064x}': {'name': f'{i:064x}.apk', 'sha256': f'{i:064x}', 'size': 100 * mib, 'url': url_for(f'{i:064x}.apk')} for i in range(1, 16)}
        oversized_sha = 'a' * 64
        tiny_sha = 'b' * 64
        artifacts[oversized_sha] = {'name': oversized_sha + '.apk', 'sha256': oversized_sha, 'size': 300 * mib, 'url': url_for(oversized_sha + '.apk')}
        artifacts[tiny_sha] = {'name': tiny_sha + '.apk', 'sha256': tiny_sha, 'size': 1 * mib, 'url': url_for(tiny_sha + '.apk')}
        used = set(artifacts)

        valid_d = make_delta(1, to_sha=f'{1:064x}', patch_size=10 * mib)
        bad_wlog = make_delta(2, to_sha=f'{2:064x}', patch_size=10 * mib, window_log=30)
        bad_ratio = make_delta(3, to_sha=f'{3:064x}', patch_size=70 * mib)
        bad_oversized = make_delta(4, to_sha=oversized_sha, patch_size=10 * mib)
        bad_tiny = make_delta(5, to_sha=tiny_sha, patch_size=100 * 1024)
        superseded = make_delta(6, to_sha=f'{6:064x}', patch_size=10 * mib)
        all_old = [valid_d, bad_wlog, bad_ratio, bad_oversized, bad_tiny, superseded]

        live_assets = []
        for idx, d in enumerate(all_old):
            for k_i, kind in enumerate(('patch', 'signature_block')):
                live_assets.append({
                    'id': idx * 2 + k_i + 1,
                    'name': d[kind]['name'],
                    'size': d[kind]['size'],
                    'digest': 'sha256:' + d[kind]['sha256'],
                    'state': 'uploaded',
                    'browser_download_url': d[kind]['url'],
                })
        pub = Mock()
        pub.release.return_value = {'id': 1, 'tag_name': tag, 'draft': False, 'assets': live_assets}

        kept = variant_sync._preserved_deltas(
            {'deltas': all_old},
            used,
            artifacts,
            url_for,
            seen_delta_keys={(superseded['from_norm_sha256'], superseded['to_artifact'])},
            publisher=pub,
            tag=tag,
            enforce_min_target=True,
        )
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]['patch']['name'], valid_d['patch']['name'])

        # Enforce MAX_DELTAS_PER_APP (12) across merged set of 15 small deltas
        many_built = [make_delta(i, to_sha=f'{i:064x}', patch_size=5 * mib) for i in range(1, 9)]
        many_preserved = [make_delta(i, to_sha=f'{i:064x}', patch_size=5 * mib) for i in range(9, 16)]
        selected, descs = variant_sync._select_deltas(many_built, many_preserved, artifacts)
        self.assertEqual(len(selected), delta.MAX_DELTAS_PER_APP)
        self.assertLessEqual(sum(a['size'] for a in descs.values()), delta.MAX_DELTA_BYTES_PER_APP)

        # Enforce MAX_DELTA_BYTES_PER_APP (256 MiB) counting shared sigblock once
        shared_sig_sha = 'f' * 64
        shared_sig_size = 16 * mib
        # 5 deltas with 50 MiB patch each + shared 16 MiB sigblock:
        # 4 fit = 4*50 + 16 = 216 MiB <= 256 MiB; 5th would be 266 MiB > 256 MiB;
        # a 6th with 35 MiB patch fits = 216 + 35 = 251 MiB <= 256 MiB!
        big_deltas = [
            make_delta(i, to_sha=f'{1:064x}', patch_size=50 * mib, sig_sha=shared_sig_sha, sig_size=shared_sig_size, from_vc=10 + i)
            for i in range(1, 6)
        ]
        small_fit = make_delta(6, to_sha=f'{2:064x}', patch_size=35 * mib, sig_sha=shared_sig_sha, sig_size=shared_sig_size, from_vc=9)
        selected_bytes, descs_bytes = variant_sync._select_deltas(big_deltas, [small_fit], artifacts)
        self.assertEqual(len(selected_bytes), 5)
        self.assertEqual(sum(a['size'] for a in descs_bytes.values()), 251 * mib)
        self.assertLessEqual(sum(a['size'] for a in descs_bytes.values()), delta.MAX_DELTA_BYTES_PER_APP)

    @patch('wystore_library.variant_sync.zstd_available', return_value=True)
    @patch('wystore_library.variant_sync.collect_compatibility', return_value={'min_sdk': 26})
    @patch('wystore_library.variant_sync.verify_manifest')
    def test_default_sync_skips_downloading_old_apks_outside_size_bounds(self, verify, compatibility, _zstd):
        oversized_sha = '1' * 64
        tiny_sha = '2' * 64
        new_oversized_sha = '3' * 64
        new_tiny_sha = '4' * 64
        tag = 'org.example.app-library'
        url = lambda name: f'https://github.com/owner/repo/releases/download/{tag}/{name}'

        old_app = {
            'package': 'org.example.app',
            'name': 'Example',
            'default_variant': 'px_9a',
            'variants': [
                {
                    'id': pid,
                    'profile_fingerprint': 'old',
                    'version_code': 2,
                    'version_name': '2',
                    'certificate_sha256': ['c' * 64],
                    'compatibility': {'min_sdk': 26},
                    'files': [
                        {'artifact': oversized_sha, 'original_name': 'base.apk', 'role': 'base', 'split': ''},
                        {'artifact': tiny_sha, 'original_name': 'split_en.apk', 'role': 'split', 'split': 'en'},
                    ],
                }
                for pid in self.profiles
            ],
            'artifacts': [
                {'name': oversized_sha + '.apk', 'sha256': oversized_sha, 'size': 300 * 1024 * 1024, 'url': url(oversized_sha + '.apk')},
                {'name': tiny_sha + '.apk', 'sha256': tiny_sha, 'size': 512 * 1024, 'url': url(tiny_sha + '.apk')},
            ],
            'unavailable': [],
        }
        self.publisher.read_index.return_value = {'schema': 1, 'entries': [], 'applications': [old_app]}
        self.client.info.side_effect = lambda pkg, prof: {
            'app': {'package': pkg, 'version_code': 3, 'version_name': '3', 'free': True},
            'device': {k: self.profiles[prof][k] for k in ('sdk', 'abis', 'density', 'locale')},
        }
        def pull(pkg, prof, ver, folder):
            (folder / 'base.apk').write_bytes(b'x')
            (folder / 'split_en.apk').write_bytes(b'y')
            return {'device': self.client.info(pkg, prof)['device']}
        self.client.pull.side_effect = pull
        verify.return_value = {
            'package': 'org.example.app',
            'version_code': 3,
            'certificate_sha256': ['c' * 64],
            'files': [
                {'name': 'base.apk', 'size': 310 * 1024 * 1024, 'sha256': new_oversized_sha, 'role': 'base', 'split': ''},
                {'name': 'split_en.apk', 'size': 600 * 1024, 'sha256': new_tiny_sha, 'role': 'split', 'split': 'en'},
            ],
        }
        self.assertTrue(run(self.config, 'owner/repo', self.root / 'out', self.client, self.publisher, self.profiles))
        self.publisher.download_asset.assert_not_called()
        self.assertNotIn('deltas', self.committed['applications'][0])
