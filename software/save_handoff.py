#!/usr/bin/env python3
"""Prepare safe Delta-to-handheld handoffs from versioned GitHub snapshots.

No writes to Delta/Dropbox. Default operation is a plan; --apply is explicit.
Install this behind a before-launch hook only after testing the actual handheld.
"""
from pathlib import Path
import argparse
import fcntl
import hashlib
import json
import os
import re
import secrets
import shlex
import signal
import subprocess
import time
import zlib

HEX = re.compile(r'^[0-9a-f]{64}$')
CHUNK = 8 * 1024 * 1024


def digest(data):
    return hashlib.sha256(data).hexdigest()


def atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not isinstance(data, bytes):
        data = (json.dumps(data, indent=2) + '\n').encode()
    temp = path.with_name('.' + path.name + '.tmp-' + secrets.token_hex(4))
    try:
        with temp.open('xb') as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        temp.unlink(missing_ok=True)


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        return default


class GitSnapshot:
    """An independent read-only consumer of the save-backup branch."""
    def __init__(self, config):
        self.config = config

    def git(self, *args):
        c = self.config
        env = dict(os.environ, GIT_TERMINAL_PROMPT='0')
        env['GIT_SSH_COMMAND'] = shlex.join([
            'ssh', '-F', '/dev/null', '-i', c['ssh_key'],
            '-o', 'IdentitiesOnly=yes', '-o', 'BatchMode=yes',
            '-o', 'ConnectTimeout=3', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'UserKnownHostsFile="' + c['known_hosts'].replace('\\', '\\\\').replace('"', '\\"') + '"'])
        p = subprocess.Popen([c.get('git', 'git'), '-C', c['repository'], *args],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             env=env, start_new_session=True)
        try:
            stdout, stderr = p.communicate(timeout=c.get('network_timeout', 8))
        except BaseException as error:
            os.killpg(p.pid, signal.SIGKILL)
            p.communicate()
            if isinstance(error, subprocess.TimeoutExpired):
                raise TimeoutError('Save history connection timed out') from None
            raise
        if p.returncode:
            raise RuntimeError('Save history unavailable: ' + stderr.decode(errors='replace')[-300:])
        return stdout

    def fetch(self):
        repo = Path(self.config['repository'])
        repo.mkdir(parents=True, exist_ok=True)
        if not (repo / '.git').exists():
            self.git('init', '--quiet', '-b', 'handoff-reader')
            self.git('remote', 'add', 'origin', self.config['remote'])
        self.git('config', 'core.filemode', 'false')
        # This repository is separate from the device's backup writer.
        self.git('fetch', '--quiet', '--no-tags', 'origin',
                 'refs/heads/' + self.config['branch'])
        return self.git('rev-parse', 'FETCH_HEAD').decode().strip()

    def show(self, commit, path):
        return self.git('show', commit + ':' + path)

    def file(self, commit, manifest, path, limit):
        entry = manifest['files'][path]
        if entry.get('stale') or not 0 <= entry['size'] <= limit:
            raise ValueError('Incomplete or oversized saved file')
        result = bytearray()
        for chunk in entry['chunks']:
            key, size = chunk['sha256'], chunk['size']
            if not HEX.fullmatch(key) or not 0 < size <= min(CHUNK, limit):
                raise ValueError('Invalid saved-file chunk')
            packed = self.show(commit, 'objects/' + key[:2] + '/' + key + '.z')
            decoder = zlib.decompressobj()
            data = decoder.decompress(packed, size + 1)
            if (not decoder.eof or decoder.unused_data or decoder.unconsumed_tail or
                    len(data) != size or digest(data) != key):
                raise ValueError('Saved-file chunk did not verify')
            result.extend(data)
            if len(result) > limit:
                raise ValueError('Saved file exceeds allowed size')
        data = bytes(result)
        if len(data) != entry['size'] or digest(data) != entry['sha256']:
            raise ValueError('Saved file did not verify')
        return data

    def latest_phone(self, commit):
        manifest = json.loads(self.show(commit, 'latest.json'))
        if manifest.get('format') != 1:
            raise ValueError('Unsupported backup format')
        c = self.config
        prefix = 'delta-phone/' + c['rom_sha1'] + '/'
        metadata = json.loads(self.file(commit, manifest, prefix + 'latest.json', 16384))
        key = metadata['sha256']
        if (not HEX.fullmatch(key) or metadata.get('save_file') != key + '.sav' or
                metadata.get('rom_sha256') != c['rom_sha256'] or
                metadata.get('rom_sha1') != c['rom_sha1'] or
                metadata.get('delta_identifier') != c['delta_identifier']):
            raise ValueError('Phone save identity differs from the configured game')
        data = self.file(commit, manifest, prefix + key + '.sav', 512 * 1024)
        if digest(data) != key or len(data) != metadata['bytes']:
            raise ValueError('Phone save and pointer differ')
        return data, dict(metadata, source_commit=commit)

    def confirmed_return(self, commit, key):
        """Read an actual phone-observation receipt, never a download receipt."""
        if not HEX.fullmatch(key):
            raise ValueError('Invalid agreement key')
        manifest = json.loads(self.show(commit, 'latest.json'))
        c = self.config
        path = 'delta-phone/handoff-agreements/' + c['rom_sha1'] + '/' + key + '.json'
        if path not in manifest['files']:
            return None
        receipt = json.loads(self.file(commit, manifest, path, 16384))
        if (receipt.get('format') != 1 or receipt.get('sha256') != key or
                receipt.get('rom_sha1') != c['rom_sha1'] or
                receipt.get('rom_sha256') != c['rom_sha256'] or
                receipt.get('delta_identifier') != c['delta_identifier'] or
                not receipt.get('confirmed_utc') or
                not re.fullmatch(r'[0-9a-f]{40}', receipt.get('source_commit', ''))):
            raise ValueError('Phone agreement receipt did not verify')
        return receipt


def game_running():
    for proc in Path('/proc').glob('[0-9]*'):
        try:
            if (proc / 'comm').read_text().strip() in {'retroarch', 'retroarch32', 'mgba'}:
                return True
        except (OSError, ProcessLookupError):
            pass
    return False


def decide(base, local, phone):
    if local == phone:
        return 'agreed'
    if base is None:
        return 'conflict'
    if local == base:
        return 'phone-ahead'
    if phone == base:
        return 'handheld-ahead'
    return 'conflict'


def reconcile(config, phone, metadata, apply=False, confirmed_return=None):
    """Only replace an unchanged local save; retain divergent versions."""
    save = Path(config['save'])
    if save.is_symlink() or not save.is_file():
        raise ValueError('Expected a regular existing handheld save')
    if len(phone) not in config['accepted_save_sizes']:
        raise ValueError('Save format needs verification before installation')
    if digest(Path(config['rom']).read_bytes()) != config['rom_sha256']:
        raise ValueError('Handheld game version differs')
    if metadata['rom_sha256'] != config['rom_sha256'] or digest(phone) != metadata['sha256']:
        raise ValueError('Incoming save identity does not verify')
    local = save.read_bytes()
    if len(local) not in config['accepted_save_sizes']:
        raise ValueError('Existing save format needs verification')
    state_path = Path(config['state_directory']) / 'agreement.json'
    state = read_json(state_path, {})
    base = state.get('sha256')
    prior_base = base
    if confirmed_return is not None:
        if (confirmed_return.get('sha256') != digest(local) or
                confirmed_return.get('rom_sha256') != config['rom_sha256'] or
                not confirmed_return.get('confirmed_utc')):
            raise ValueError('Agreement receipt does not describe this handheld save')
        base = digest(local)
    if base is None and digest(local) == config.get('initial_save_sha256'):
        base = digest(local)
    if base is None and config.get('seed_agreement_sha256') == config.get('initial_save_sha256'):
        candidate = config.get('seed_agreement_sha256', '')
        if HEX.fullmatch(candidate):
            base = candidate
    action = decide(base, digest(local), digest(phone))
    # A previously agreed copy may reappear after a delayed/replayed cloud sync.
    # It cannot become a new phone-only update merely because local == base.
    agreed_history = set(state.get('agreed_history', []))
    agreed_history.update(x for x in [base, prior_base, config.get('initial_save_sha256')] if x)
    if digest(phone) != base and digest(phone) != digest(local) and digest(phone) in agreed_history:
        action = 'stale-phone'
    result = {'checked_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
              'action': action, 'applied': False, 'local_sha256': digest(local),
              'phone_sha256': digest(phone), 'base_sha256': base,
              'source_commit': metadata.get('source_commit'),
              'return_to_delta_requires_native_import': True}
    if not apply:
        return result
    if not config.get('enabled'):
        raise ValueError('Handheld integration has not been enabled/verified')
    if game_running():
        raise RuntimeError('Close the running game before applying a save')
    root = Path(config['state_directory'])
    root.mkdir(parents=True, exist_ok=True)
    with (root / 'handoff.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if save.read_bytes() != local or game_running() or read_json(state_path, {}) != state:
            raise RuntimeError('Game/save changed while preparing handoff; retry when closed')
        # Immutable originals precede any replacement, including conflict handling.
        for label, data in [('handheld', local), ('phone', phone)]:
            target = root / 'versions' / label / (digest(data) + '.sav')
            if target.exists():
                if target.read_bytes() != data:
                    raise RuntimeError('Existing archive differs')
            else:
                atomic(target, data)
        if action == 'phone-ahead':
            atomic(save, phone)
            result['applied'] = True
        if action in {'phone-ahead', 'agreed'}:
            atomic(state_path, {'sha256': digest(phone),
                               'agreed_history': sorted(agreed_history | {digest(phone)}),
                               'source_commit': metadata.get('source_commit'),
                               'checked_at': result['checked_at']})
        elif confirmed_return is not None:
            atomic(state_path, {'sha256': base,
                               'agreed_history': sorted(agreed_history),
                               'confirmed_return': confirmed_return,
                               'checked_at': result['checked_at']})
        if action == 'handheld-ahead':
            # A normal .sav for Delta's native Import Save File, never a cloud rewrite.
            atomic(root / 'return-to-delta.sav', local)
        atomic(root / 'status.json', result)
        if action == 'conflict':
            atomic(root / 'conflicts' / (str(time.time_ns()) + '.json'), result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    config = read_json(args.config, {})
    reader = GitSnapshot(config)
    data, metadata = reader.latest_phone(reader.fetch())
    print(json.dumps(reconcile(config, data, metadata, args.apply), indent=2))


if __name__ == '__main__':
    main()
