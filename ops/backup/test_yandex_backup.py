import importlib.util
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).parent))
spec = importlib.util.spec_from_file_location('max_foto_yandex_backup',
                                              Path(__file__).with_name('max_foto_yandex_backup.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class YandexArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.state = Path(self.temporary.name)
        self.app = SimpleNamespace(state=self.state, config={'host': 'LogosIT'}, restic=Mock())
        self.archive = module.YandexBackup(self.app)
        self.sources = [{'id': 'default', 'token': 'secret-test-token', 'roots': ['PHOTOS']}]

    def test_recover_preserves_upload_and_only_cleans_marked_restore(self):
        a = self.archive
        a.stage.mkdir()
        (a.stage / 'original').write_bytes(b'photo')
        scratch = a.root / 'verify-abcdefgh'
        scratch.mkdir()
        (scratch / '.restore-only').touch()
        other = a.root / 'verify-12345678'
        other.mkdir()
        a.recover_workspace()
        a.recover_workspace()
        self.assertFalse(scratch.exists())
        self.assertTrue(other.exists())
        self.assertFalse(a.stage.exists())
        self.assertEqual(next(a.root.glob('interrupted-*/original')).read_bytes(), b'photo')

    def test_stream_summary_and_fail_closed(self):
        summary = b'{"message_type":"summary","snapshot_id":"abc12345"}'
        rows = (b'{"message_type":"status"}' if i < 5000 else summary for i in range(5001))
        self.assertEqual(self.archive.read_summary(rows)['snapshot_id'], 'abc12345')
        for events in ([], [summary, summary]):
            with self.assertRaises(module.BackupError):
                self.archive.read_summary(events)

    def test_configuration_cannot_escape_archive_or_select_entire_disk(self):
        for root in ('..', '.', '', '/personal', 'service/../personal', 'x:y', 'x\\y', 'a\nb'):
            with self.subTest(root=root), self.assertRaises(module.BackupError):
                module.YandexBackup.validate_sources([dict(self.sources[0], roots=[root])])
        with self.assertRaises(module.BackupError):
            module.YandexBackup.validate_sources([dict(self.sources[0], id='../outside')])

    def previous(self):
        return dict(schema=2, mode='consolidated', files=1, parents=[], sha256={'files/default/PHOTOS/deleted.jpg': 'a' * 64},
                    index={'files/default/PHOTOS/deleted.jpg': [3, 'b' * 32]})

    def test_only_changes_are_downloaded_and_deleted_paths_survive(self):
        previous = self.previous()
        previous['files'] = 2
        key = 'files/default/PHOTOS/same'
        previous['index'][key] = [3, 'b' * 32]
        previous['sha256'][key] = 'c' * 64
        self.archive.stage.mkdir()

        def transfer(config, action, source, destination=None, *options):
            self.assertEqual(config.stat().st_mode & 0o777, 0o600)
            if source == 'account:':
                return b'[{"Name":"PHOTOS","IsDir":true}]'
            if action == 'lsjson':
                return json.dumps([dict(Path='same', Size=3, Hashes={'MD5': 'b' * 32}),
                                   dict(Path='new', Size=3, Hashes={'MD5': module.hashlib.md5(b'new').hexdigest()})])
            self.assertEqual(action, 'copy')
            self.assertEqual(Path(options[1]).read_text(), 'new\n')
            (destination / 'new').write_bytes(b'new')

        with patch.object(self.archive, 'rclone', side_effect=transfer):
            m = self.archive.capture(self.sources, previous, ['d' * 64])
        self.assertEqual(m['files'], 3)
        self.assertEqual(m['changed'], 1)
        self.assertEqual(m['sha256'][key], 'c' * 64)
        self.assertIn('files/default/PHOTOS/deleted.jpg', m['sha256'])
        self.assertNotIn('secret-test-token', json.dumps(m))
        self.assertEqual(list(self.state.glob('.yandex-auth-*')), [])

    def test_failed_copy_or_upload_never_prunes(self):
        for fail in ('capture', 'publish'):
            with patch.object(self.archive, 'snapshots', return_value=[{'id': 'a' * 64}]), \
                    patch.object(self.archive, 'manifest', return_value=self.previous()), \
                    patch.object(self.archive, 'discover', return_value=self.sources), \
                    patch.object(self.archive, 'capture', return_value=self.previous()), \
                    patch.object(self.archive, 'publish'):
                getattr(self.archive, fail).side_effect = module.BackupError('failed')
                with self.assertRaises(module.BackupError):
                    self.archive.backup()
                self.assertFalse(self.archive.stage.exists())
                self.app.restic.assert_not_called()

    def test_pruning_keeps_base_of_oldest_daily_version_and_excludes_project(self):
        ids = [str(n) * 64 for n in range(10)]
        rows = [dict(id=i, time=i) for i in ids]
        self.app.restic.return_value = SimpleNamespace(stdout=json.dumps(rows))
        with patch.object(self.archive, 'manifest', return_value=dict(schema=2, mode='incremental', parents=[ids[1], ids[2]])):
            self.archive.prune()
        self.assertEqual(self.app.restic.call_args_list[0].args[0][-2:],
                         ['--tag', 'max-foto-yandex-complete'])
        self.assertEqual(self.app.restic.call_args.args[0], ['forget', '--prune', ids[0]])

    def test_missing_dependency_stops_prune(self):
        with patch.object(self.archive, 'snapshots', return_value=[dict(id='a' * 64)]), \
                patch.object(self.archive, 'manifest', return_value=dict(schema=2, mode='incremental', parents=['b' * 64])):
            with self.assertRaises(module.BackupError):
                self.archive.prune()
        self.app.restic.assert_not_called()

    def test_only_read_actions_and_local_destinations_are_allowed(self):
        for action, destination in [('delete', None), ('sync', '/tmp/local'), ('copy', 'other:remote')]:
            with self.subTest(action=action), self.assertRaises(module.BackupError), \
                    patch.object(module, 'run_process') as run:
                module.YandexBackup.rclone('config', action, 'account:PHOTOS', destination)
                run.assert_not_called()

    def test_remote_errors_do_not_expose_token_or_signed_download_url(self):
        result = subprocess.CompletedProcess([], 1, b'', b'https://private/?token=secret-test-token')
        config = self.state / 'auth' / 'rclone.conf'
        config.parent.mkdir()
        config.write_text('token = {"access_token":"secret-test-token"}')
        with patch.object(module, 'run_process', return_value=result):
            with self.assertRaises(module.BackupError) as raised:
                module.YandexBackup.rclone(config, 'copy', 'account:PHOTOS', '/tmp/local')
        self.assertNotIn('secret-test-token', str(raised.exception))
        self.assertNotIn('secret-test-token', (self.state / 'yandex-transfer-error.json').read_text())

    @unittest.skipUnless(shutil.which('restic'), 'requires restic')
    def test_real_restic_overlay_and_weekly_consolidation(self):
        env = dict(PATH=os.environ['PATH'], RESTIC_PASSWORD=secrets.token_hex(),
                   RESTIC_REPOSITORY=str(self.state / 'repo'), HOME=str(self.state))

        def restic(args, output=None):
            return subprocess.run(['restic'] + args, env=env, stdout=output or subprocess.PIPE,
                                  check=True, timeout=120)

        restic(['init'])
        self.app.restic = restic
        a = self.archive
        a.files.mkdir(parents=True)
        changed = a.files / 'old.jpg'
        changed.write_bytes(b'old')
        retained = a.files / 'unchanged'
        retained.write_bytes(b'keep')
        m = dict(schema=2, mode='consolidated', parents=[], files=2, bytes=7, sources=[], changed=0,
                 sha256={'files/old.jpg': module.file_hash(changed),
                         'files/unchanged': module.file_hash(retained)})
        base = a.publish(m, module.utcnow())
        retained.unlink()
        changed.write_bytes(b'new')
        m['sha256']['files/old.jpg'] = module.file_hash(changed)
        m.update(parents=[base], mode='incremental', changed=1)
        a.publish(m, module.utcnow())
        shutil.rmtree(a.stage)
        status = (self.state / 'yandex-last-success.json').read_bytes()
        a.verify()
        self.assertEqual((self.state / 'yandex-last-success.json').read_bytes(), status)
        self.assertFalse(a.stage.exists())
        self.assertEqual(len(a.snapshots()), 3)
        restored, manifest = a.restore(a.snapshots()[-1]['id'], self.state / 'restored')
        self.assertEqual(manifest['parents'], [])
        self.assertEqual((restored / 'files/old.jpg').read_bytes(), b'new')
        self.assertEqual((restored / 'files/unchanged').read_bytes(), b'keep')

    def test_restore_detects_corrupted_photo(self):
        m = dict(schema=2, mode='consolidated', parents=[], bytes=3, sha256={'files/photo.jpg': '0' * 64})
        self.archive.snapshots = Mock(return_value=[dict(id='a' * 64)])
        self.archive.manifest = Mock(return_value=m)

        def restore(args):
            root = Path(args[-1]) / str(self.archive.stage).lstrip('/')
            (root / 'files').mkdir(parents=True)
            (root / 'files/photo.jpg').write_bytes(b'bad')
            (root / 'manifest.json').write_text(json.dumps(m))

        self.app.restic.side_effect = restore
        with self.assertRaisesRegex(module.BackupError, 'checksum'):
            self.archive.verify()
        self.assertFalse((self.state / 'yandex-last-verification.json').exists())
        self.assertEqual(list(self.archive.root.glob('verify-*')), [])


if __name__ == '__main__':
    unittest.main()
