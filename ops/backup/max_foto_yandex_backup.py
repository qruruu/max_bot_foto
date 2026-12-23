#!/usr/bin/env python3
"""Read service-owned Yandex folders into a cumulative, encrypted photo archive."""
import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import uuid
from pathlib import Path

from max_foto_backup import (
    Backup,
    BackupError,
    atomic_json,
    file_hash,
    interrupted,
    run_process,
    utcnow,
)

# Executed inside the existing API container. Tokens go only to a private pipe,
# then a temporary 0600 rclone config; never to arguments, journals or snapshots.
SOURCE_DISCOVERY = '''
import json
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.config import base_settings
from app.db import engine
from app.disk_folders import folder_sets

sources = {}
def collect(key, token):
    if not token:
        raise RuntimeError("Yandex token is not configured")
    with Session(engine()) as db:
        roots = {name for group in folder_sets(db) for name in vars(group).values()}
    source = sources.setdefault(key, {"id": key, "token": token, "roots": set()})
    if source["token"] != token:
        raise RuntimeError("Conflicting Yandex account configuration")
    source["roots"].update(roots)

cfg = base_settings()
if cfg.yandex_disk_token:
    collect("default", cfg.yandex_disk_token)
if cfg.organizations_enabled:
    from app.disk_accounts import configured_token
    from app.models import Organization
    from app.organization_context import organization_scope
    from app.organization_registry import control_session, scope_for
    with control_session() as control:
        records = list(control.scalars(select(Organization).where(
            Organization.status.in_(["ACTIVE", "PAUSED"]))))
        for record in records:
            with organization_scope(scope_for(record)):
                collect(record.disk_account_id or "default", configured_token())
for source in sources.values():
    source["roots"] = sorted(source["roots"])
print(json.dumps(list(sources.values()), ensure_ascii=False))
'''


class YandexBackup:
    tag = 'max-foto-yandex-complete'
    candidate_tag = 'max-foto-yandex-candidate'

    def __init__(self, app):
        self.app = app
        self.root = app.state / 'yandex-disk'
        self.stage = self.root / 'staging'
        self.files = self.stage / 'files'
        for path in (self.root, self.stage, self.files):
            if path.is_symlink():
                raise BackupError('Yandex archive must not be a symlink')
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)

    @staticmethod
    def validate_sources(sources):
        if not isinstance(sources, list) or not sources:
            raise BackupError('No configured Yandex sources')
        seen = set()
        for source in sources:
            key = source.get('id', '')
            roots = source.get('roots')
            if (not isinstance(key, str) or not re.fullmatch(r'[a-z0-9-]{1,64}', key)
                    or key in seen or not isinstance(source.get('token'), str)
                    or not source['token'] or not isinstance(roots, list) or not roots):
                raise BackupError('Invalid Yandex account configuration')
            seen.add(key)
            for root in roots:
                if (not isinstance(root, str) or not root or root in ('.', '..')
                        or any(c in root for c in '/\\:')
                        or any(ord(c) < 32 or ord(c) == 127 for c in root)):
                    raise BackupError('Invalid Yandex service folder')
        return sources

    def discover(self):
        try:
            raw = self.app.dc(['exec', '-T', 'api', 'python', '-c', SOURCE_DISCOVERY])
            sources = json.loads(raw.stdout)
        except (BackupError, ValueError, subprocess.SubprocessError):
            # Child errors may contain sensitive URLs; do not echo them.
            raise BackupError('Cannot read Yandex configuration from the API container') from None
        return self.validate_sources(sources)

    @staticmethod
    def rclone(config, action, source, destination=None, *options):
        if action not in ('lsjson', 'copy') or not source.startswith('account:'):
            raise BackupError('Only read operations on Yandex are permitted')
        if action == 'copy':
            if destination is None or not Path(destination).is_absolute():
                raise BackupError('Yandex destination must be a local absolute path')
        args = ['rclone', '--config', str(config), '--log-level', 'ERROR',
                '--retries', '3', '--low-level-retries', '5', '--contimeout', '20s',
                '--timeout', '2m', '--tpslimit', '32', action, source]
        if destination is not None:
            args.append(str(destination))
        args.extend(options)
        try:
            result = run_process(args, timeout=7200)
        except subprocess.TimeoutExpired:
            raise BackupError(f'Yandex {action} timed out; previous copies kept') from None
        if result.returncode:
            detail = result.stderr.decode(errors='replace')
            # Preserve actionable diagnostics without OAuth tokens or signed URLs.
            for token in re.findall(r'"access_token"\s*:\s*"([^"]+)"', Path(config).read_text()):
                detail = detail.replace(token, '[REDACTED]')
            detail = re.sub(r'https?://\S+', '[URL]', detail)
            diagnostic = Path(config).parent.parent / 'yandex-transfer-error.json'
            atomic_json(diagnostic, {'time': utcnow(), 'action': action,
                                    'code': result.returncode, 'detail': detail[-16000:]})
            kinds = [text for text in ('file name too long', '500 Internal Server Error',
                     '403 Forbidden', '401 Unauthorized', 'directory not found',
                     'corrupted on transfer', 'no space left on device') if text.lower() in detail.lower()]
            raise BackupError(f'Yandex {action} failed (code {result.returncode}); '
                              f'{", ".join(kinds) or "see yandex-transfer-error.json"}; previous copies kept')
        return result.stdout

    def snapshots(self):
        rows = json.loads(self.app.restic(['snapshots', '--json', '--host',
                          self.app.config['host'], '--tag', self.tag]).stdout)
        if not rows:
            raise BackupError('No completed Yandex archive found')
        return sorted(rows, key=lambda row: row['time'])

    def manifest(self, snapshot):
        if not re.fullmatch('[a-f0-9]{64}', snapshot):
            raise BackupError('Expected full snapshot ID')
        with tempfile.TemporaryFile(dir=self.root) as stream:
            self.app.restic(['dump', snapshot, str(self.stage / 'manifest.json')], output=stream)
            stream.seek(0)
            return json.load(stream)

    def check_uploaded_manifest(self, snapshot):
        path = self.stage / 'manifest.json'
        with tempfile.TemporaryFile(dir=self.root) as remote, path.open('rb') as local:
            self.app.restic(['dump', snapshot, str(path)], output=remote)
            remote.seek(0)
            while True:
                block = local.read(1024 * 1024)
                if remote.read(1024 * 1024) != block:
                    raise BackupError('Uploaded manifest mismatch')
                if not block:
                    break

    @staticmethod
    def chain(manifest):
        if manifest.get('schema') == 1 and manifest.get('mode') == 'cumulative-copy':
            return []
        if manifest.get('schema') != 2 or not isinstance(manifest.get('parents'), list):
            raise BackupError('Unknown archive schema')
        parents = manifest['parents']
        if (manifest.get('mode') not in ('incremental', 'consolidated')
                or bool(parents) != (manifest['mode'] == 'incremental')
                or any(not re.fullmatch('[a-f0-9]{64}', part) for part in parents)
                or len(set(parents)) != len(parents)):
            raise BackupError('Invalid archive chain')
        return parents

    def capture(self, sources, previous, parents):
        hashes = previous['sha256'].copy()
        index = previous['index'].copy()
        if not hashes or hashes.keys() != index.keys() or len(hashes) != previous['files']:
            raise BackupError('Incomplete previous archive index')
        inventory = []
        changed = 0
        with tempfile.TemporaryDirectory(prefix='.yandex-auth-', dir=self.app.state) as temporary:
            config = Path(temporary) / 'rclone.conf'
            for source in sources:
                # This application already has a static OAuth token, without a
                # refresh token. rclone's Yandex backend insists on a nonempty
                # refresh field even for zero-expiry tokens. The sentinel is
                # never used: OAuth2 treats zero expiry as non-expiring. A
                # revoked access token still fails the backup normally.
                token = json.dumps({'access_token': source['token'], 'token_type': 'OAuth',
                                    'refresh_token': 'unused-with-static-access-token',
                                    'expiry': '0001-01-01T00:00:00Z'})
                config.write_text('[account]\ntype = yandex\ntoken = ' + token + '\n')
                os.chmod(config, 0o600)
                listing = json.loads(self.rclone(config, 'lsjson', 'account:', None, '--dirs-only'))
                present = {item['Name'] for item in listing if item.get('IsDir')}
                for name in source['roots']:
                    entry = {'account': source['id'], 'folder': name, 'present': name in present}
                    inventory.append(entry)
                    if name not in present:
                        continue
                    destination = self.files / source['id'] / name
                    for ancestor in (destination.parent, destination):
                        if ancestor.is_symlink():
                            raise BackupError('Refusing a symlink in the photo archive')
                    remote = 'account:' + name
                    rows = json.loads(self.rclone(config, 'lsjson', remote, None,
                                                  '-R', '--files-only', '--hash-type', 'MD5'))
                    pending = {}
                    total = 0
                    seen = set()
                    for row in rows:
                        path = row['Path']
                        if (not path or Path(path).is_absolute() or '..' in Path(path).parts
                                or str(Path(path)) != path or any(c in path for c in '\r\n\0')
                                or path in seen):
                            raise BackupError('Invalid or duplicate file path')
                        seen.add(path)
                        size = row['Size']
                        md5 = row['Hashes']['MD5'].lower()
                        if size < 0 or not re.fullmatch('[a-f0-9]{32}', md5):
                            raise BackupError('Invalid Yandex file metadata')
                        total += size
                        key = str((destination / path).relative_to(self.stage))
                        if index.get(key) != [size, md5]:
                            pending[path] = (key, size, md5)
                    entry.update(source_files=len(rows), source_bytes=total)
                    if not pending:
                        continue
                    if shutil.disk_usage(self.root).free < sum(v[1] for v in pending.values()) + 2 * 1024**3:
                        raise BackupError('Insufficient free space for changed files')
                    selection = config.parent / 'paths'
                    selection.write_text(''.join(p + '\n' for p in pending))
                    destination.mkdir(parents=True, mode=0o700, exist_ok=True)
                    self.rclone(config, 'copy', remote, destination, '--files-from-raw',
                                str(selection), '--no-traverse', '--transfers', '16',
                                '--checkers', '8', '--buffer-size', '1M', '--bwlimit', '6M')
                    actual = {str(p.relative_to(destination)) for p in destination.rglob('*') if p.is_file()}
                    if actual != pending.keys():
                        raise BackupError('Unexpected changed file set')
                    for path, (key, size, md5) in pending.items():
                        local = destination / path
                        digest = hashlib.md5()
                        with local.open('rb') as stream:
                            for block in iter(lambda: stream.read(1024 * 1024), b''):
                                digest.update(block)
                        if local.is_symlink() or local.stat().st_size != size or digest.hexdigest() != md5:
                            raise BackupError('Yandex checksum mismatch')
                        hashes[key] = file_hash(local)
                        index[key] = [size, md5]
                    changed += len(pending)
        if not any(item.get('source_files') for item in inventory):
            raise BackupError('Empty Yandex inventory')
        return dict(schema=2, mode='incremental', parents=parents, captured_at=utcnow(),
                    sources=inventory, sha256=hashes, index=index, files=len(index),
                    bytes=sum(v[0] for v in index.values()), changed=changed,
                    recovered_originals=previous.get('recovered_originals', []))

    @staticmethod
    def read_summary(events):
        summary = None
        for line in events:
            if not line.startswith(b'{'):
                continue
            row = json.loads(line)
            if row.get('message_type') == 'summary':
                if summary is not None:
                    raise BackupError('Multiple backup summaries')
                summary = row
        if not summary or not summary.get('snapshot_id'):
            raise BackupError('Missing backup summary')
        return summary

    def recover_workspace(self):
        # Only disposable isolated restores have this generated name. Never remove an upload.
        for path in self.root.glob('verify-*'):
            if (re.fullmatch(r'verify-[a-z0-9_]{8}', path.name) and not path.is_symlink()
                    and path.is_dir() and not path.is_mount() and (path / '.restore-only').is_file()):
                shutil.rmtree(path)
        if self.stage.exists():
            if self.stage.is_symlink() or not self.stage.is_dir() or self.stage.is_mount():
                raise BackupError('Unsafe staging directory')
            saved = self.root / ('interrupted-' + uuid.uuid4().hex)
            self.stage.rename(saved)
            print('Preserved interrupted staging in ' + saved.name, flush=True)

    def publish(self, manifest, started):
        atomic_json(self.stage / 'manifest.json', manifest)
        # Restic progress may contain paths for every file. Never buffer the event log in RAM.
        with tempfile.TemporaryFile(dir=self.root) as events:
            self.app.restic(['backup', '--force', '--host', self.app.config['host'], '--tag',
                             self.candidate_tag, '--json', str(self.stage)], output=events)
            events.seek(0)
            summary = self.read_summary(events)
        candidate = summary['snapshot_id']
        if not re.fullmatch('[a-f0-9]{8,64}', candidate):
            raise BackupError('Invalid candidate ID')
        self.check_uploaded_manifest(candidate)
        self.app.restic(['tag', '--remove', self.candidate_tag, '--add', self.tag, candidate])
        latest = self.snapshots()[-1]
        self.check_uploaded_manifest(latest['id'])
        if manifest['mode'] == 'consolidated':
            # Repacking a verified snapshot does not constitute a fresh Yandex download.
            print(json.dumps({'consolidated': latest['id']}), flush=True)
            return latest['id']
        status = {'success': True, 'started_at': started, 'finished_at': utcnow(),
                  'snapshot_id': latest['id'], 'files': manifest['files'], 'bytes': manifest['bytes'],
                  'data_added': summary.get('data_added'), 'sources': manifest['sources'],
                  'changed': manifest['changed'], 'parents': manifest['parents'],
                  'recovered_originals': len(manifest.get('recovered_originals', []))}
        atomic_json(self.app.state / 'yandex-last-success.json', status)
        atomic_json(self.app.state / 'yandex-last-attempt.json', status)
        print(json.dumps(status, ensure_ascii=False), flush=True)
        return latest['id']

    def backup(self):
        started = utcnow()
        rows = self.snapshots()
        latest = rows[-1]['id']
        status_file = self.app.state / 'yandex-last-success.json'
        if status_file.exists():
            last = json.loads(status_file.read_text())['snapshot_id']
            if last not in {r['id'] for r in rows}:
                raise BackupError('Last successful archive missing, refusing to regress')
        previous = self.manifest(latest)
        parents = self.chain(previous) + [latest]
        if not set(parents) <= {r['id'] for r in rows}:
            raise BackupError('Missing archive dependency')
        if previous['schema'] == 1:
            # One-time upgrade from a verified cumulative archive.
            seed = self.root / 'migration'
            if previous != json.loads((seed / 'manifest.json').read_text()):
                raise BackupError('Migration source differs from Selectel')
            previous['index'] = json.loads((self.root / 'migration-index.json').read_text())
        self.recover_workspace()
        self.stage.mkdir(mode=0o700)
        try:
            manifest = self.capture(self.discover(), previous, parents)
            del previous
            self.publish(manifest, started)
        finally:
            shutil.rmtree(self.stage)

    def restore(self, snapshot, target):
        manifest = self.manifest(snapshot)
        if shutil.disk_usage(target.parent).free < manifest['bytes'] + 2 * 1024**3:
            raise BackupError('Insufficient free space for isolated restore')
        target.mkdir(mode=0o700)
        for part in self.chain(manifest) + [snapshot]:
            if not re.fullmatch('[a-f0-9]{64}', part):
                raise BackupError('Invalid restore dependency')
            self.app.restic(['restore', part, '--target', str(target)])
        restored = target / str(self.stage).lstrip('/')
        if json.loads((restored / 'manifest.json').read_text()) != manifest:
            raise BackupError('Restored manifest mismatch')
        actual = set()
        for path in restored.rglob('*'):
            if path.is_symlink():
                raise BackupError('Unexpected symlink')
            if path.is_file():
                actual.add(str(path.relative_to(restored)))
        if actual != set(manifest['sha256']) | {'manifest.json'}:
            raise BackupError('Restored photo file set differs from manifest')
        for relative, expected in manifest['sha256'].items():
            if file_hash(restored / relative) != expected:
                raise BackupError('Restored photo checksum mismatch')
        return restored, manifest

    def prune(self):
        rows = self.snapshots()
        # Keep at least seven daily versions plus weekly consolidation points.
        keep = max(7, int(self.app.config.get('yandex_keep_last', 7)))
        protected = set()
        daily = 0
        for row in reversed(rows):
            manifest = self.manifest(row['id'])
            protected.update(self.chain(manifest))
            protected.add(row['id'])
            if manifest.get('mode') != 'consolidated':
                daily += 1
            del manifest
            if daily >= keep:
                break
        ids = {row['id'] for row in rows}
        if not protected <= ids:
            raise BackupError('Missing required snapshots, refusing retention')
        expired = sorted(ids - protected)
        if expired:
            self.app.restic(['forget', '--prune', *expired])

    def verify(self):
        started = utcnow()
        self.recover_workspace()
        snapshot = self.snapshots()[-1]['id']
        with tempfile.TemporaryDirectory(prefix='verify-', dir=self.root) as temporary:
            (Path(temporary) / '.restore-only').touch(mode=0o600)
            restored, manifest = self.restore(snapshot, Path(temporary) / 'data')
            checked = len(manifest['sha256'])
            if self.chain(manifest):
                # Reuse the verified restore as next week's base, with no second download.
                manifest.update(mode='consolidated', parents=[], changed=0)
                if self.stage.exists():
                    raise BackupError('Unexpected staging directory')
                restored.rename(self.stage)
                try:
                    self.publish(manifest, started)
                finally:
                    shutil.rmtree(self.stage)
                del manifest
                self.prune()
        result = {'success': True, 'snapshot_id': snapshot,
                  'verified_at': utcnow(), 'files_checked': checked}
        atomic_json(self.app.state / 'yandex-last-verification.json', result)
        print(json.dumps(result), flush=True)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['backup', 'verify', 'status', 'restore'])
    parser.add_argument('--snapshot')
    parser.add_argument('--target', type=Path)
    args = parser.parse_args()
    action = args.action
    app = Backup()
    if action == 'status':
        for name in ('yandex-last-success.json', 'yandex-last-attempt.json', 'yandex-last-verification.json'):
            path = app.state / name
            if path.exists():
                print(name + ': ' + path.read_text())
        return
    with (app.state / 'operation.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BackupError('Another backup operation is already running') from None
        signal.signal(signal.SIGTERM, interrupted)
        signal.signal(signal.SIGINT, interrupted)
        try:
            archive = YandexBackup(app)
            if action == 'restore':
                if not args.snapshot or not args.target or not args.target.is_absolute():
                    parser.error('Specify --snapshot FULL_ID --target /new/directory')
                archive.restore(args.snapshot, args.target)
                return
            getattr(archive, action)()
        except BaseException:
            if action == 'restore':
                raise
            name = 'yandex-last-attempt.json' if action == 'backup' else 'yandex-last-verification.json'
            atomic_json(app.state / name, {'success': False, 'action': action, 'failed_at': utcnow(),
                                         'error': 'Yandex backup operation failed; see service result'})
            raise


if __name__ == '__main__':
    try:
        main()
    except (BackupError, OSError, ValueError, subprocess.SubprocessError) as error:
        print('ERROR: ' + str(error), flush=True)
        raise SystemExit(1) from None
