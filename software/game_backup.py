#!/usr/bin/env python3
"""Version game-save files; count active emulator time and retry offline uploads."""
import argparse
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import signal
import socket
import struct
import subprocess
import sys
import time
import uuid
import zlib

CHUNK = 8 * 1024 * 1024
HEX = re.compile(r'^[0-9a-f]{64}$')


def atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp-' + uuid.uuid4().hex)
    try:
        with temp.open('xb') as f:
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


def write_json(path, value):
    atomic(path, (json.dumps(value, sort_keys=True, indent=2) + '\n').encode())


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        return default


def utc():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def environment(config):
    env = dict(os.environ, GIT_TERMINAL_PROMPT='0')
    if config.get('ssh_key'):
        env['GIT_SSH_COMMAND'] = shlex.join([
            'ssh', '-F', '/dev/null', '-i', config['ssh_key'], '-o', 'IdentitiesOnly=yes',
            '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
            '-o', 'StrictHostKeyChecking=yes',
            '-o', 'UserKnownHostsFile="' + config['known_hosts'].replace('\\','\\\\').replace('"','\\"') + '"',
        ])
    return env


def git(config, *args, timeout=60):
    p = subprocess.run(['git', '-C', config['repository'], *args],
                       env=environment(config), capture_output=True, timeout=timeout)
    if p.returncode:
        raise RuntimeError('git ' + args[0] + ': ' + p.stderr.decode(errors='replace')[-1000:])
    return p.stdout


def initialize(config):
    repo = Path(config['repository'])
    repo.mkdir(parents=True, exist_ok=True)
    if not (repo / '.git').exists():
        git(config, 'init', '-b', config.get('branch', 'rg35xx-pro'))
        git(config, 'config', 'user.name', 'Anbernic Save Backup')
        git(config, 'config', 'user.email', 'anbernic-backup@users.noreply.github.com')
        git(config, 'config', 'core.autocrlf', 'false')
        git(config, 'remote', 'add', 'origin', config['remote'])
    actual = git(config, 'branch', '--show-current').decode().strip()
    if actual != config.get('branch', 'rg35xx-pro'):
        raise RuntimeError('Repository branch differs from configured device branch')


def store_file(repo, path):
    """Read through one FD, reject replacements/writes during capture."""
    chunks = []
    h = hashlib.sha256()
    size = 0
    with path.open('rb') as f:
        before = os.fstat(f.fileno())
        while True:
            block = f.read(CHUNK)
            if not block:
                break
            h.update(block)
            size += len(block)
            key = hashlib.sha256(block).hexdigest()
            target = repo / 'objects' / key[:2] / (key + '.z')
            if not target.exists():
                atomic(target, zlib.compress(block, 3))
            chunks.append({'sha256': key, 'size': len(block)})
        after = os.fstat(f.fileno())
        current = path.stat()
    signature = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    if signature(before) != signature(after) or signature(after) != signature(current):
        raise RuntimeError('File changed while being captured')
    return {'sha256': h.hexdigest(), 'size': size, 'chunks': chunks}


def udp(command, timeout=.35):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        s.sendto((command + '\n').encode(), ('127.0.0.1', 55355))
        try:
            return s.recv(16384).decode(errors='replace').strip()
        except socket.timeout:
            return ''


def active_game():
    status = udp('GET_STATUS')
    if status.startswith('GET_STATUS '):
        rest = status[len('GET_STATUS '):]
        mode, _, game = rest.partition(' ')
        return {'game': game if mode in ('PLAYING', 'PAUSED') else None,
                'playing': mode == 'PLAYING', 'method': 'retroarch-status'}
    names = {'retroarch', 'mgba', 'drastic', 'ppsspp', 'ppssppsdl', 'scummvm',
             'pcsx', 'mupen64plus', 'duckstation', 'mednafen', 'gpsp', 'fceux'}
    for proc in Path('/proc').glob('[0-9]*'):
        try:
            name = (proc / 'comm').read_text().strip().lower()
            if name in names:
                stat = (proc / 'stat').read_text().rpartition(') ')[2].split()
                cmd = (proc / 'cmdline').read_bytes().split(b'\0')
                game = next((Path(x.decode(errors='replace')).name for x in reversed(cmd)
                             if x and not x.startswith(b'-')), name)
                return {'game': name + ':' + game, 'playing': stat[0] not in ('T','t','Z'),
                        'method': 'emulator-process; menu/pause detection unavailable'}
        except (OSError, IndexError):
            pass
    return {'game': None, 'playing': False, 'method': 'none'}


class SaveEvents:
    """Linux close-write/rename notifications avoid repeatedly scanning the card."""
    MASK = 0x8 | 0x80 | 0x100 | 0x400 | 0x800  # close, move-in, create, self-delete/move

    def __init__(self, sources):
        self.lib = ctypes.CDLL(None, use_errno=True)
        self.lib.inotify_init1.argtypes = [ctypes.c_int]
        self.lib.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        self.fd = self.lib.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), 'inotify_init1')
        self.watches = {}
        self.sources = sources
        self.refresh()

    def add(self, directory):
        directory = Path(directory)
        if directory.is_symlink() or not directory.is_dir():
            return
        if directory in self.watches.values():
            return
        wd = self.lib.inotify_add_watch(self.fd, os.fsencode(directory), self.MASK)
        if wd >= 0:
            self.watches[wd] = directory

    def refresh(self):
        for source in self.sources:
            root = Path(source['path'])
            self.add(root)
            if root.is_dir():
                for p in root.rglob('*'):
                    if p.is_dir() and not p.is_symlink():
                        self.add(p)

    def poll(self):
        changed = False
        while True:
            try:
                buffer = os.read(self.fd, 262144)
            except BlockingIOError:
                break
            offset = 0
            while offset + 16 <= len(buffer):
                wd, mask, _, length = struct.unpack_from('iIII', buffer, offset)
                name = os.fsdecode(buffer[offset+16:offset+16+length].split(b'\0',1)[0])
                offset += 16 + length
                if mask & 0x8000:  # invalidated watch
                    self.watches.pop(wd,None)
                    continue
                if mask & 0x4000:  # overflow: capture conservatively
                    changed = True
                base = self.watches.get(wd)
                if base is None:
                    continue
                path = base/name if name else base
                if mask & 0x40000000:  # directory
                    if mask & (0x80|0x100):
                        self.add(path)
                        for p in path.rglob('*'):
                            if p.is_dir():
                                self.add(p)
                    continue
                if mask & (0x8|0x80):
                    changed = True
        return changed

    def close(self):
        os.close(self.fd)


def checkpoint():
    """Request a full state after preserving current files in a preceding commit."""
    before = udp('GET_STATUS')
    if not before.startswith(('GET_STATUS PLAYING ', 'GET_STATUS PAUSED ')):
        return {'requested': False, 'reason': 'No responsive RetroArch content'}
    directory_reply = udp('GET_CONFIG_PARAM savestate_directory')
    prefix = 'GET_CONFIG_PARAM savestate_directory '
    if not directory_reply.startswith(prefix):
        return {'requested': False, 'reason': 'State directory query unsupported'}
    directory = Path(os.path.expanduser(directory_reply[len(prefix):].strip('"')))
    if not directory.is_dir():
        return {'requested': False, 'reason': 'State directory unavailable'}
    def marks():
        return {str(p): (p.stat().st_size, p.stat().st_mtime_ns)
                for p in directory.rglob('*') if p.is_file() and '.state' in p.name
                and not p.is_symlink() and not p.name.endswith('.png')}
    previous = marks()
    udp('SAVE_FILES', .05)
    udp('SAVE_STATE', .05)
    last = None
    for _ in range(16):
        time.sleep(.5)
        current = marks()
        changed = {p:v for p,v in current.items() if previous.get(p) != v and v[0] > 0}
        if changed and changed == last:
            return {'requested': True, 'verified_file_update': True, 'files': sorted(changed)}
        last = changed
    return {'requested': True, 'verified_file_update': False,
            'reason': 'No stable changed state file observed; saved files are still backed up'}


def snapshot(config, reason, details=None):
    initialize(config)
    repo = Path(config['repository'])
    old = read_json(repo / 'latest.json', {'files': {}, 'sequence': 0})
    (repo / 'objects').mkdir(exist_ok=True)
    files = dict(old['files'])
    problems = []
    for source in config['sources']:
        label, root = source['label'], Path(source['path'])
        if not re.fullmatch(r'[A-Za-z0-9_-]+', label):
            raise ValueError('Unsafe source label')
        mount = source.get('required_mount')
        if not root.is_dir() or (mount and not os.path.ismount(mount)):
            # Retain earlier files if a card/root is absent; do not erase the backup.
            continue
        prefix = label + '/'
        present = set()
        for path in sorted(root.rglob('*')):
            if path.is_symlink() or not path.is_file() or '.git' in path.parts:
                continue
            relative = path.relative_to(root).as_posix()
            if any(part.startswith('.') for part in PurePosixPath(relative).parts):
                continue
            key = prefix + relative
            present.add(key)
            try:
                record = None
                for attempt in range(3):
                    try:
                        record = store_file(repo, path)
                        break
                    except RuntimeError:
                        if attempt == 2:
                            raise
                        time.sleep(.1)
                files[key] = record
            except (OSError, RuntimeError) as e:
                problems.append({'file': key, 'error': str(e)})
                if key in files:
                    files[key] = dict(files[key], stale=True)
        for key in list(files):
            if key.startswith(prefix) and key not in present:
                del files[key]
    manifest = {'format': 1, 'sequence': old.get('sequence',0)+1, 'captured_at': utc(),
                'reason': reason, 'details': details or {}, 'files': files,
                'problems': problems}
    write_json(repo / 'latest.json', manifest)
    referenced = {c['sha256'] for v in files.values() for c in v['chunks']}
    for path in (repo / 'objects').glob('*/*.z'):
        if HEX.fullmatch(path.stem) and path.stem not in referenced:
            path.unlink()
    git(config, 'add', '--', 'latest.json', 'objects')
    git(config, 'commit', '-m', 'Save snapshot %06d: %s' % (manifest['sequence'], reason))
    commit = git(config, 'rev-parse', 'HEAD').decode().strip()
    return {'commit': commit, 'sequence': manifest['sequence'], 'files': len(files),
            'problems': problems, 'captured_at': manifest['captured_at']}


def upload(config):
    branch = config.get('branch', 'rg35xx-pro')
    git(config, 'push', 'origin', 'HEAD:refs/heads/' + branch)
    head = git(config, 'rev-parse', 'HEAD').decode().strip()
    remote = git(config, 'ls-remote', 'origin', 'refs/heads/' + branch).decode().split()
    if not remote or remote[0] != head:
        raise RuntimeError('Remote commit verification failed')
    return {'commit': head, 'verified_at': utc()}


def worker(config):
    state = Path(config['state_directory'])
    state.mkdir(parents=True, exist_ok=True)
    with (state / 'worker.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        status = read_json(state / 'status.json', {})
        for request in sorted((state / 'requests').glob('*.json')):
            value = read_json(request, {})
            try:
                details = {'playtime': read_json(state / 'playtime.json', {})}
                if value.get('checkpoint'):
                    # Preserve the selected manual/auto state slot before SAVE_STATE writes it.
                    snapshot(config, 'before checkpoint', details)
                    details['checkpoint'] = checkpoint()
                status['last_snapshot'] = snapshot(config, value.get('reason','scheduled'), details)
                request.unlink()
                status.pop('snapshot_error', None)
            except Exception as e:
                status['snapshot_error'] = str(e)
                break
            finally:
                write_json(state / 'status.json', status)
        try:
            if (Path(config['repository']) / '.git').exists():
                status['last_upload'] = upload(config)
                status.pop('upload_error', None)
        except Exception as e:
            status['upload_error'] = str(e)
        status['pending_requests'] = len(list((state / 'requests').glob('*.json')))
        status['checked_at'] = utc()
        write_json(state / 'status.json', status)


def enqueue(config, reason, with_checkpoint=False):
    p = Path(config['state_directory']) / 'requests' / (str(time.time_ns()) + '-' + uuid.uuid4().hex + '.json')
    write_json(p, {'reason': reason, 'checkpoint': with_checkpoint})


def advance(playtime, elapsed, previous, current, interval=1800):
    # Monotonic time excludes suspend. Count only intervals playing the same content.
    earned = elapsed if previous.get('playing') and current.get('playing') and previous.get('game') == current.get('game') else 0
    playtime['total_seconds'] = playtime.get('total_seconds', 0) + earned
    playtime['since_snapshot_seconds'] = playtime.get('since_snapshot_seconds',0) + earned
    due = playtime['since_snapshot_seconds'] >= interval
    if due:
        playtime['since_snapshot_seconds'] %= interval
    playtime['counting_method'] = current.get('method')
    return due


def daemon(config_path, config):
    state = Path(config['state_directory'])
    state.mkdir(parents=True, exist_ok=True)
    with (state / 'daemon.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        stopped = False
        def stop(*_):
            nonlocal stopped
            stopped = True
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        playtime = read_json(state / 'playtime.json', {})
        previous, then = active_game(), time.monotonic()
        events = SaveEvents(config['sources'])
        last_write, last_refresh = None, then
        enqueue(config, 'boot/startup')
        child, last_retry = None, 0
        while not stopped:
            current, now = active_game(), time.monotonic()
            if advance(playtime, max(0, now-then), previous, current, config.get('interval_seconds',1800)):
                enqueue(config, '30 minutes of active play', True)
            if current['game'] != previous['game']:
                enqueue(config, 'game exit/change' if previous['game'] else 'game launch')
            if events.poll():
                last_write = now
            if last_write is not None and now-last_write >= config.get('save_debounce_seconds',3):
                enqueue(config, 'save file written')
                last_write = None
            if now-last_refresh >= 60:
                events.refresh()
                last_refresh = now
            write_json(state / 'playtime.json', playtime)
            pending = any((state / 'requests').glob('*.json'))
            if (child is None or child.poll() is not None) and (pending or now-last_retry >= 60):
                child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()),
                                          '--config', str(config_path), 'worker'])
                last_retry = now
            previous, then = current, now
            time.sleep(config.get('poll_seconds',2))
        enqueue(config, 'clean service stop')
        events.close()
        write_json(state / 'playtime.json', playtime)
        if child is not None:
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass


def restore(config, destination, commit='HEAD'):
    dest = Path(destination)
    if dest.exists() and any(dest.iterdir()):
        raise RuntimeError('Restore destination must be empty; existing saves will not be overwritten')
    dest.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(git(config, 'show', commit + ':latest.json'))
    for name, record in manifest['files'].items():
        relative = PurePosixPath(name)
        if relative.is_absolute() or '..' in relative.parts or not relative.parts:
            raise ValueError('Unsafe restore path')
        result = dest.joinpath(*relative.parts)
        result.parent.mkdir(parents=True, exist_ok=True)
        h, size = hashlib.sha256(), 0
        with result.open('xb') as f:
            for chunk in record['chunks']:
                key = chunk['sha256']
                if not HEX.fullmatch(key) or not 0 < chunk['size'] <= CHUNK:
                    raise ValueError('Invalid chunk reference')
                packed = git(config, 'show', commit + ':objects/' + key[:2] + '/' + key + '.z')
                decoder = zlib.decompressobj()
                data = decoder.decompress(packed, CHUNK + 1)
                if not decoder.eof or len(data) != chunk['size'] or hashlib.sha256(data).hexdigest() != key:
                    raise ValueError('Chunk integrity check failed')
                f.write(data)
                h.update(data)
                size += len(data)
            f.flush()
            os.fsync(f.fileno())
        if size != record['size'] or h.hexdigest() != record['sha256']:
            raise ValueError('Restored file integrity check failed')
    return len(manifest['files'])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('action', choices=['daemon','worker','snapshot','push','restore','request','status'])
    parser.add_argument('--reason', default='manual')
    parser.add_argument('--destination', type=Path)
    parser.add_argument('--commit', default='HEAD')
    args = parser.parse_args()
    config = read_json(args.config, {})
    if args.action == 'daemon':
        daemon(args.config, config)
    elif args.action == 'worker':
        worker(config)
    elif args.action == 'request':
        enqueue(config, args.reason)
    elif args.action == 'snapshot':
        print(json.dumps(snapshot(config, args.reason), indent=2))
    elif args.action == 'push':
        print(json.dumps(upload(config), indent=2))
    elif args.action == 'restore':
        if not args.destination:
            parser.error('--destination required')
        print('Restored files:', restore(config, args.destination, args.commit))
    else:
        print(json.dumps(read_json(Path(config['state_directory'])/'status.json', {}),indent=2))


if __name__ == '__main__':
    main()
