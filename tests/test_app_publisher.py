import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from wystore_library.app_publisher import AppPublisher

PACKAGE = 'org.example.app'
TAG = PACKAGE + '-library'
DATA = b'abc'
SHA = hashlib.sha256(DATA).hexdigest()
NAME = SHA + '.apk'
URL = f'https://github.com/owner/repo/releases/download/{TAG}/{NAME}'


def asset(name=NAME, sha=SHA, size=3, number=1):
    return {'id': number, 'name': name, 'size': size, 'digest': 'sha256:' + sha,
            'state': 'uploaded', 'browser_download_url': f'https://github.com/owner/repo/releases/download/{TAG}/{name}'}


def release(assets):
    return {'id': 10, 'tag_name': TAG, 'draft': False, 'html_url': f'https://github.com/owner/repo/releases/tag/{TAG}', 'assets': assets}


def application():
    catalog_sha = 'b' * 64
    manifest_sha = 'c' * 64
    def descriptor(prefix, sha):
        name = prefix + '-' + sha + '.json'
        return {'name': name, 'sha256': sha, 'size': 4, 'url': f'https://github.com/owner/repo/releases/download/{TAG}/{name}'}
    return {'package': PACKAGE, 'name': 'Example', 'variants': [{'id': 'phone', 'version_code': 1, 'version_name': '1', 'compatibility': {'min_sdk': 26, 'abis': ['arm64-v8a'], 'density': 420, 'languages': ['en']}, 'files': [{'artifact': SHA, 'original_name': 'base.apk', 'role': 'base', 'split': None}]}],
            'artifacts': [{'name': NAME, 'sha256': SHA, 'size': 3, 'url': URL}],
            'publication': {'tag': TAG, 'release_url': f'https://github.com/owner/repo/releases/tag/{TAG}', 'catalog': descriptor('catalog', catalog_sha), 'compat_manifest': descriptor('manifest', manifest_sha)}}


def keeper(app):
    descriptors = app['artifacts'] + [app['publication']['catalog'], app['publication']['compat_manifest']]
    return release([asset(x['name'], x['sha256'], x['size'], i + 1) for i, x in enumerate(descriptors)])


class AppPublisherTests(unittest.TestCase):
    def setUp(self):
        self.pub = AppPublisher('owner/repo')
        self.pub._gh = Mock()
        self.pub.release = Mock()

    def test_reuses_expected_asset_and_tolerates_old_managed_asset(self):
        self.pub.release.return_value = release([asset(), asset('d' * 64 + '.apk', 'd' * 64, 5, 2)])
        result = self.pub.publish_application(PACKAGE, [], {NAME: {'sha256': SHA, 'size': 3}}, title='Name', notes='Notes')
        self.assertEqual(result, {NAME: URL})
        self.pub._gh.assert_not_called()

    def test_rejects_unknown_or_corrupt_existing_assets_before_upload(self):
        for broken in ({**asset(), 'digest': None}, {**asset(), 'digest': 'sha256:' + 'e' * 64}, {**asset(), 'browser_download_url': 'https://evil.test/a'}, {**asset(), 'name': 'manual.apk'}):
            with self.subTest(broken=broken):
                self.pub.release.return_value = release([broken])
                with self.assertRaises((ValueError, RuntimeError)):
                    self.pub.publish_application(PACKAGE, [], {NAME: {'sha256': SHA, 'size': 3}}, title='Name', notes='Notes')
                self.pub._gh.assert_not_called()

    def test_all_keepers_preflight_before_mutation(self):
        app = application()
        other = copy.deepcopy(app)
        other['package'] = 'org.example.other'
        other['publication']['tag'] = 'org.example.other-library'
        self.pub.release.side_effect = [keeper(app), None]
        with self.assertRaises((ValueError, RuntimeError)):
            self.pub.cleanup_applications([app, other], ['px_9a'])
        self.pub._gh.assert_not_called()

    def test_uploads_only_missing_then_verifies_without_changing_public_presentation(self):
        self.pub.release.return_value = release([])
        self.pub._gh.side_effect = ['{}', json.dumps(release([asset()]))]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / NAME
            path.write_bytes(DATA)
            result = self.pub.publish_application(PACKAGE, [path], {NAME: {'sha256': SHA, 'size': 3}}, title='Name', notes='Notes')
        self.assertEqual(result, {NAME: URL})
        self.assertEqual(self.pub._gh.call_args_list[0].args[3], f'https://uploads.github.com/repos/owner/repo/releases/10/assets?name={NAME}')
        self.assertEqual(len(self.pub._gh.call_args_list), 2)

    def test_draft_is_published_only_after_uploaded_assets_are_verified(self):
        draft = {**release([]), 'draft': True}
        completed = {**release([asset()]), 'draft': True}
        self.pub.release.return_value = None
        self.pub._gh.side_effect = [json.dumps(draft), '{}', json.dumps(completed), json.dumps(release([asset()]))]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / NAME
            path.write_bytes(DATA)
            self.assertEqual(self.pub.publish_application(PACKAGE, [path], {NAME: {'sha256': SHA, 'size': 3}}, title='Name', notes='Notes'), {NAME: URL})
        self.assertEqual(self.pub._gh.call_args_list[-1].args[:3], ('api', '--method', 'PATCH'))
        self.assertEqual(json.loads(self.pub._gh.call_args_list[-1].kwargs['input_data']), {'draft': False})

    def test_cleanup_removes_only_unreferenced_assets_and_exact_legacy_tags_across_pages(self):
        app = application()
        old = asset('d' * 64 + '.apk', 'd' * 64, 5, 99)
        self.pub.release.return_value = keeper(app)
        self.pub.release.return_value['assets'].append(old)
        pages = [[{'tag_name': PACKAGE + '-px_9a-3'}, {'tag_name': PACKAGE + '-px_9a-0'}], [{'tag_name': PACKAGE + '-px_9a-4'}, {'tag_name': PACKAGE + '-other-5'}, {'tag_name': 'manual'}]]
        self.pub._gh.side_effect = [json.dumps(pages), '{}', '', '', '']
        self.pub.cleanup_applications([app], ['px_9a'])
        calls = [call.args for call in self.pub._gh.call_args_list]
        self.assertIn(('api', '--method', 'DELETE', 'repos/owner/repo/releases/assets/99'), calls)
        self.assertEqual([args[2] for args in calls if args[:2] == ('release', 'delete')], [PACKAGE + '-px_9a-3', PACKAGE + '-px_9a-4'])
        body = json.loads(self.pub._gh.call_args_list[1].kwargs['input_data'])['body']
        self.assertIn('ONE compatible variant', body)
        self.assertIn('arm64-v8a', body)
        self.assertIn(NAME, body)

    def test_cleanup_rejects_bad_url_missing_digest_and_unknown_asset_before_mutations(self):
        app = application()
        for broken in ({**asset(), 'digest': None}, {**asset(), 'browser_download_url': 'https://evil.test/file'}, {**asset(), 'name': 'manual.apk'}):
            with self.subTest(broken=broken):
                actual = keeper(app)
                actual['assets'][0] = broken
                self.pub.release.return_value = actual
                with self.assertRaises((ValueError, RuntimeError)):
                    self.pub.cleanup_applications([app], ['px_9a'])
                self.pub._gh.assert_not_called()

    def test_cleanup_failure_can_retry_with_remaining_assets(self):
        app = application()
        state = keeper(app)
        state['assets'].extend([asset('d' * 64 + '.apk', 'd' * 64, 5, 99), asset('e' * 64 + '.apk', 'e' * 64, 5, 100)])
        self.pub.release.side_effect = lambda tag: copy.deepcopy(state)
        fail = [True]
        def gh(*args, **kwargs):
            if args == ('api', 'repos/owner/repo/releases', '--paginate', '--slurp'):
                return '[]'
            if args[:3] == ('api', '--method', 'DELETE'):
                number = int(args[3].split('/')[-1])
                if number == 100 and fail[0]:
                    fail[0] = False
                    raise RuntimeError('delete failed')
                state['assets'] = [a for a in state['assets'] if a['id'] != number]
            return '{}'
        self.pub._gh.side_effect = gh
        with self.assertRaises(RuntimeError):
            self.pub.cleanup_applications([app], [])
        self.assertIn(100, [a['id'] for a in state['assets']])
        self.pub.cleanup_applications([app], [])
        self.assertEqual({a['id'] for a in state['assets']}, {1, 2, 3})

    def test_cleanup_rejects_variant_reference_absent_from_artifacts(self):
        app = application()
        app['variants'][0]['files'][0]['artifact'] = 'f' * 64
        self.pub.release.return_value = keeper(app)
        with self.assertRaises((ValueError, RuntimeError)):
            self.pub.cleanup_applications([app], [])
        self.pub._gh.assert_not_called()

    def test_rejects_expected_existing_size_mismatch(self):
        self.pub.release.return_value = release([asset(size=5)])
        with self.assertRaises(RuntimeError):
            self.pub.publish_application(PACKAGE, [], {NAME: {'sha256': SHA, 'size': 3}}, title='Name', notes='Notes')
        self.pub._gh.assert_not_called()

    def test_failed_post_upload_verification_keeps_draft_unpublished(self):
        draft = {**release([]), 'draft': True}
        invalid = {**release([{**asset(), 'digest': None}]), 'draft': True}
        self.pub.release.return_value = None
        self.pub._gh.side_effect = [json.dumps(draft), '{}', json.dumps(invalid)]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / NAME
            path.write_bytes(DATA)
            with self.assertRaises(RuntimeError):
                self.pub.publish_application(PACKAGE, [path], {NAME: {'sha256': SHA, 'size': 3}}, title='Name', notes='Notes')
        self.assertFalse(any(call.args[:3] == ('api', '--method', 'PATCH') for call in self.pub._gh.call_args_list))

    def test_cleanup_preserves_legacy_tags_for_unconfigured_canonical_applications(self):
        app = application()
        self.pub.release.return_value = keeper(app)
        self.pub._gh.side_effect = [json.dumps([[{'tag_name': PACKAGE + '-px_9a-3'}]]), '{}']
        self.pub.cleanup_applications([app], ['px_9a'], configured_packages=[])
        self.assertFalse(any(call.args[:2] == ('release', 'delete') for call in self.pub._gh.call_args_list))

    def test_cleanup_does_not_mutate_unconfigured_release(self):
        app = application()
        state = keeper(app)
        state['assets'].append(asset('d' * 64 + '.apk', 'd' * 64, 5, 99))
        self.pub.release.return_value = state
        self.pub._gh.side_effect = [json.dumps([[{'tag_name': PACKAGE + '-px_9a-3'}]])]
        self.pub.cleanup_applications([app], ['px_9a'], configured_packages=[])
        self.assertFalse(any(call.args[:3] in [('api', '--method', 'PATCH'), ('api', '--method', 'DELETE')] for call in self.pub._gh.call_args_list))

    def test_draft_untagged_url_is_accepted_only_until_publication(self):
        draft = {**release([]), 'draft': True}
        draft_asset = {**asset(), 'browser_download_url': f'https://github.com/owner/repo/releases/download/untagged-a485f209157fb834415d/{NAME}'}
        completed = {**release([draft_asset]), 'draft': True}
        self.pub.release.return_value = None
        self.pub._gh.side_effect = [json.dumps(draft), '{}', json.dumps(completed), json.dumps(release([asset()]))]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / NAME
            path.write_bytes(DATA)
            result = self.pub.publish_application(PACKAGE, [path], {NAME: {'sha256': SHA, 'size': 3}}, title='Name', notes='Notes')
        self.assertEqual(result, {NAME: URL})

    def test_draft_rejects_wrong_temporary_url_and_public_release_rejects_untagged(self):
        wrong = f'https://github.com/other/repo/releases/download/untagged-a485f209157fb834415d/{NAME}'
        temporary = f'https://github.com/owner/repo/releases/download/untagged-a485f209157fb834415d/{NAME}'
        for draft, url in ((True, wrong), (False, temporary), (True, temporary.replace('untagged-a485', 'untagged-XYZ'))):
            with self.subTest(draft=draft, url=url):
                self.pub.release.return_value = {**release([{**asset(), 'browser_download_url': url}]), 'draft': draft}
                with self.assertRaises((ValueError, RuntimeError)):
                    self.pub.publish_application(PACKAGE, [], {NAME: {'sha256': SHA, 'size': 3}}, title='Name', notes='Notes')
                self.pub._gh.assert_not_called()

    def test_cleanup_avoids_unchanged_release_writes(self):
        app = application()
        state = keeper(app)
        state.update(name=app['name'], body=self.pub._presentation(app, {SHA}))
        self.pub.release.return_value = state
        self.pub._gh.side_effect = ['[]']
        self.pub.cleanup_applications([app], ['px_9a'])
        self.assertEqual(len(self.pub._gh.call_args_list), 1)

    def test_cleanup_retains_referenced_delta_assets_and_removes_obsolete_deltas(self):
        app = application()
        patch_sha = '1' * 64
        sig_sha = '2' * 64
        old_patch_sha = '9' * 64
        patch_name = f'delta-{patch_sha}.zst'
        sig_name = f'sigblock-{sig_sha}.bin'
        app['deltas'] = [{
            'algorithm': 'ZSTD',
            'window_log': 30,
            'from_version_code': 1,
            'from_norm_sha256': '3' * 64,
            'to_artifact': SHA,
            'patch': {'name': patch_name, 'sha256': patch_sha, 'size': 12, 'url': f'https://github.com/owner/repo/releases/download/{TAG}/{patch_name}'},
            'signature_block': {'name': sig_name, 'sha256': sig_sha, 'size': 8, 'url': f'https://github.com/owner/repo/releases/download/{TAG}/{sig_name}'},
        }]
        state = keeper(app)
        state['assets'].extend([
            asset(patch_name, patch_sha, 12, 10),
            asset(sig_name, sig_sha, 8, 11),
            asset(f'delta-{old_patch_sha}.zst', old_patch_sha, 15, 99),
        ])
        self.pub.release.return_value = state
        self.pub._gh.side_effect = ['[]', '{}', '']
        self.pub.cleanup_applications([app], [])
        calls = [call.args for call in self.pub._gh.call_args_list]
        self.assertIn(('api', '--method', 'DELETE', 'repos/owner/repo/releases/assets/99'), calls)
        self.assertNotIn(('api', '--method', 'DELETE', 'repos/owner/repo/releases/assets/10'), calls)
        self.assertNotIn(('api', '--method', 'DELETE', 'repos/owner/repo/releases/assets/11'), calls)

    def test_cleanup_rejects_delta_for_unknown_artifact_or_wrong_extension(self):
        app = application()
        app['deltas'] = [{
            'algorithm': 'ZSTD',
            'window_log': 28,
            'from_version_code': 1,
            'from_norm_sha256': '3' * 64,
            'to_artifact': 'f' * 64,
            'patch': {'name': 'delta-' + '1' * 64 + '.zst', 'sha256': '1' * 64, 'size': 12, 'url': f'https://github.com/owner/repo/releases/download/{TAG}/delta-' + '1' * 64 + '.zst'},
            'signature_block': {'name': 'sigblock-' + '2' * 64 + '.bin', 'sha256': '2' * 64, 'size': 8, 'url': f'https://github.com/owner/repo/releases/download/{TAG}/sigblock-' + '2' * 64 + '.bin'},
        }]
        self.pub.release.return_value = keeper(app)
        with self.assertRaises(ValueError):
            self.pub.cleanup_applications([app], [])
        self.pub._gh.assert_not_called()

    def test_cleanup_prunes_superseded_apks_old_deltas_unreferenced_sigblocks_and_old_metadata(self):
        app = application()
        patch_sha = '1' * 64
        sig_sha = '2' * 64
        patch_name = f'delta-{patch_sha}.zst'
        sig_name = f'sigblock-{sig_sha}.bin'
        app['deltas'] = [{
            'algorithm': 'ZSTD',
            'window_log': 26,
            'from_version_code': 1,
            'from_norm_sha256': '3' * 64,
            'to_artifact': SHA,
            'patch': {'name': patch_name, 'sha256': patch_sha, 'size': 12, 'url': f'https://github.com/owner/repo/releases/download/{TAG}/{patch_name}'},
            'signature_block': {'name': sig_name, 'sha256': sig_sha, 'size': 8, 'url': f'https://github.com/owner/repo/releases/download/{TAG}/{sig_name}'},
        }]
        state = keeper(app)
        state['assets'].extend([
            asset(patch_name, patch_sha, 12, 10),
            asset(sig_name, sig_sha, 8, 11),
            # Superseded / orphaned assets that must all be deleted
            asset('d' * 64 + '.apk', 'd' * 64, 50, 91),
            asset('delta-' + '9' * 64 + '.zst', '9' * 64, 15, 92),
            asset('sigblock-' + '8' * 64 + '.bin', '8' * 64, 8, 93),
            asset('catalog-' + '7' * 64 + '.json', '7' * 64, 4, 94),
            asset('manifest-' + '6' * 64 + '.json', '6' * 64, 4, 95),
        ])
        self.pub.release.return_value = state
        self.pub._gh.side_effect = ['[]', '{}', '', '', '', '', '']
        self.pub.cleanup_applications([app], [])
        deleted = {
            call.args[3].split('/')[-1]
            for call in self.pub._gh.call_args_list
            if call.args[:3] == ('api', '--method', 'DELETE')
        }
        self.assertEqual(deleted, {'91', '92', '93', '94', '95'})

    def test_cleanup_supports_shared_sigblock_across_multiple_deltas_and_prunes_when_removed(self):
        app = application()
        p1_sha, p2_sha = '1' * 64, '2' * 64
        shared_sig_sha, orphan_sig_sha = '3' * 64, '4' * 64
        p1_name, p2_name = f'delta-{p1_sha}.zst', f'delta-{p2_sha}.zst'
        shared_sig_name = f'sigblock-{shared_sig_sha}.bin'
        orphan_sig_name = f'sigblock-{orphan_sig_sha}.bin'
        shared_sig_desc = {
            'name': shared_sig_name,
            'sha256': shared_sig_sha,
            'size': 16,
            'url': f'https://github.com/owner/repo/releases/download/{TAG}/{shared_sig_name}',
        }
        app['deltas'] = [
            {
                'algorithm': 'ZSTD',
                'window_log': 25,
                'from_version_code': 2,
                'from_norm_sha256': 'a' * 64,
                'to_artifact': SHA,
                'patch': {'name': p1_name, 'sha256': p1_sha, 'size': 12, 'url': f'https://github.com/owner/repo/releases/download/{TAG}/{p1_name}'},
                'signature_block': copy.deepcopy(shared_sig_desc),
            },
            {
                'algorithm': 'ZSTD',
                'window_log': 25,
                'from_version_code': 1,
                'from_norm_sha256': 'b' * 64,
                'to_artifact': SHA,
                'patch': {'name': p2_name, 'sha256': p2_sha, 'size': 14, 'url': f'https://github.com/owner/repo/releases/download/{TAG}/{p2_name}'},
                'signature_block': copy.deepcopy(shared_sig_desc),
            },
        ]
        state = keeper(app)
        state['assets'].extend([
            asset(p1_name, p1_sha, 12, 10),
            asset(p2_name, p2_sha, 14, 11),
            asset(shared_sig_name, shared_sig_sha, 16, 12),
            asset(orphan_sig_name, orphan_sig_sha, 16, 99),
        ])
        self.pub.release.return_value = state
        self.pub._gh.side_effect = ['[]', '{}', '']
        self.pub.cleanup_applications([app], [])
        deleted = [
            call.args[3].split('/')[-1]
            for call in self.pub._gh.call_args_list
            if call.args[:3] == ('api', '--method', 'DELETE')
        ]
        self.assertEqual(deleted, ['99'])

        # When deltas are later dropped completely, both patches and the shared sigblock are deleted
        app_no_deltas = copy.deepcopy(app)
        app_no_deltas.pop('deltas')
        state2 = keeper(app_no_deltas)
        state2['assets'].extend([
            asset(p1_name, p1_sha, 12, 10),
            asset(p2_name, p2_sha, 14, 11),
            asset(shared_sig_name, shared_sig_sha, 16, 12),
        ])
        self.pub._gh.reset_mock()
        self.pub.release.return_value = state2
        self.pub._gh.side_effect = ['[]', '{}', '', '', '']
        self.pub.cleanup_applications([app_no_deltas], [])
        deleted2 = {
            call.args[3].split('/')[-1]
            for call in self.pub._gh.call_args_list
            if call.args[:3] == ('api', '--method', 'DELETE')
        }
        self.assertEqual(deleted2, {'10', '11', '12'})

    def test_cleanup_rejects_conflicting_shared_sigblock_descriptors_before_mutation(self):
        app = application()
        p1_sha, p2_sha, sig_sha = '1' * 64, '2' * 64, '3' * 64
        sig_name = f'sigblock-{sig_sha}.bin'
        app['deltas'] = [
            {
                'algorithm': 'ZSTD',
                'window_log': 25,
                'from_version_code': 2,
                'from_norm_sha256': 'a' * 64,
                'to_artifact': SHA,
                'patch': {'name': f'delta-{p1_sha}.zst', 'sha256': p1_sha, 'size': 12, 'url': f'https://github.com/owner/repo/releases/download/{TAG}/delta-{p1_sha}.zst'},
                'signature_block': {'name': sig_name, 'sha256': sig_sha, 'size': 16, 'url': f'https://github.com/owner/repo/releases/download/{TAG}/{sig_name}'},
            },
            {
                'algorithm': 'ZSTD',
                'window_log': 25,
                'from_version_code': 1,
                'from_norm_sha256': 'b' * 64,
                'to_artifact': SHA,
                'patch': {'name': f'delta-{p2_sha}.zst', 'sha256': p2_sha, 'size': 14, 'url': f'https://github.com/owner/repo/releases/download/{TAG}/delta-{p2_sha}.zst'},
                'signature_block': {'name': sig_name, 'sha256': sig_sha, 'size': 32, 'url': f'https://github.com/owner/repo/releases/download/{TAG}/{sig_name}'},
            },
        ]
        self.pub.release.return_value = keeper(app)
        with self.assertRaisesRegex(ValueError, 'Conflicting delta asset descriptor'):
            self.pub.cleanup_applications([app], [])
        self.pub._gh.assert_not_called()
