#!/usr/bin/env python3
"""Prepare ordinary Delta-importable saves from verified handheld Git snapshots.

This does not write Delta or its managed cloud storage. Automatic downloads
remain gated by phone coherence and agreement. A separate user-selected backup
export keeps every device-source check without claiming automatic reconciliation.
"""
from pathlib import Path
from datetime import datetime, timezone
import argparse
import fcntl
import hashlib
import json
import os
import re
import subprocess
import time

from save_handoff import GitSnapshot, atomic, read_json

ROOT = Path('/home/carter/.local/share/anbernic/sync/handheld-export')
SOURCE = 'stock-ra-saves/Roms/GBA/mGBA/Pokemon - Unbound v2.1.1.1.srm'
ROM_SHA1 = 'b4776b82a4c7915d0fadeaa27e013523f99dfd94'
ROM_SHA256 = '7aa25bbf568f7cfcf6ee1cf2e9e6ff637350b3d0705c2375cabb6baa7d9739f7'
DELTA_ID = '60e9bcebf51da1e692587bdcd40efb76d8f44f9d'
SIZE = 131072
HEX = re.compile(r'^[0-9a-f]{64}$')
COMMIT = re.compile(r'^[0-9a-f]{40}$')
DOWNLOAD_NAME = 'Unbound - Anbernic.sav'
KNOWN_ROUTE8 = '42931df017cc08d3369441b195ad55e2227d87e995f164d67d7d3cdf170ce77f'


class Waiting(Exception):
    def __init__(self, state, detail):
        super().__init__(detail)
        self.state = state
        self.detail = detail


def digest(data):
    return hashlib.sha256(data).hexdigest()


def timestamp(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()


def phone(config, now=None):
    """Require the immutable phone copy and a fresh coherent cloud check."""
    now = time.time() if now is None else now
    status_path = Path(config['phone_status'])
    pointer = Path(config['phone_cache'])/'latest.json'
    raw_pointer = pointer.read_bytes()
    metadata = json.loads(raw_pointer)
    raw_status = status_path.read_bytes()
    status = json.loads(raw_status)
    checked = timestamp(status['checked_utc'])
    if (status.get('state') == 'waiting' or now-checked > config.get('fresh_seconds',180)
            or checked-now > 60):
        raise Waiting('phone_sync_pending', 'Wait for Delta Sync and a current coherent phone capture.')
    key = metadata.get('sha256','')
    if (not HEX.fullmatch(key) or metadata.get('save_file') != key+'.sav'
            or metadata.get('rom_sha1') != ROM_SHA1 or metadata.get('rom_sha256') != ROM_SHA256
            or metadata.get('delta_identifier') != DELTA_ID or metadata.get('bytes') != SIZE):
        raise ValueError('Phone save identity or format did not verify.')
    if not any(g.get('sha256') == key for g in status.get('games',[])):
        raise Waiting('phone_sync_pending', 'Phone pointer and the latest coherent cloud check differ.')
    path = pointer.parent/(key+'.sav')
    if path.is_symlink():
        raise ValueError('Phone archive must be a regular local file.')
    data = path.read_bytes()
    if len(data) != SIZE or digest(data) != key:
        raise ValueError('Phone archive bytes did not verify.')
    if pointer.read_bytes() != raw_pointer:
        raise Waiting('phone_sync_pending', 'Phone capture changed during comparison.')
    if status_path.read_bytes() != raw_status:
        raise Waiting('phone_sync_pending', 'The phone cloud check changed during comparison.')
    manual = read_json(config.get('manual_upload_status','/nonexistent'),{})
    if (manual.get('sha256') and manual['sha256'] != key and
            timestamp(manual['received_utc']) > timestamp(metadata['captured_utc'])):
        raise Waiting('manual_phone_verification_pending','A newer manual phone copy needs verification before importing.')
    return data, metadata


def device(config, reader, commit):
    """Accept only the exact new factory save path from an approved lineage."""
    minimum = config.get('minimum_device_commit')
    if not minimum:
        raise Waiting('waiting_device_verification', 'Waiting for the first verified Anbernic save.')
    if not COMMIT.fullmatch(minimum) or not COMMIT.fullmatch(commit):
        raise ValueError('Invalid device commit identifier.')
    reader.git('merge-base','--is-ancestor',minimum,commit)
    manifest = json.loads(reader.show(commit,'latest.json'))
    if manifest.get('format') != 1 or not isinstance(manifest.get('files'),dict):
        raise ValueError('Unsupported handheld backup manifest.')
    if SOURCE not in manifest['files']:
        raise Waiting('waiting_device_save', 'The current backup has no factory Unbound save yet.')
    entry = manifest['files'][SOURCE]
    if entry.get('size') != SIZE or not HEX.fullmatch(entry.get('sha256','')) or entry.get('stale'):
        raise ValueError('Handheld save is stale or has an unverified format.')
    timestamp(manifest['captured_at'])
    data = reader.file(commit,manifest,SOURCE,SIZE)
    if len(data) != SIZE:
        raise ValueError('Handheld save has an unexpected byte count.')
    metadata = {'sha256':digest(data),'source_commit':commit,
                'captured_at':manifest.get('captured_at'),'snapshot_sequence':manifest.get('sequence')}
    modified = entry.get('file_modified_utc')
    if isinstance(modified,str) and len(modified)<=48:
        try:
            stamp = datetime.fromisoformat(modified.replace('Z','+00:00'))
            if stamp.tzinfo is None or stamp.utcoffset()!=timezone.utc.utcoffset(stamp):
                raise ValueError('Expected UTC file time')
            value = stamp.timestamp()
            if 946684800 <= value <= timestamp(manifest['captured_at']) + 120:
                metadata['save_modified_utc'] = datetime.fromtimestamp(value,timezone.utc).isoformat()
        except (ValueError,TypeError,OverflowError):
            pass
    return data, metadata


def decide(base, handheld, mobile):
    if handheld == mobile:
        return 'same'
    if handheld == base:
        return 'phone_ahead'
    if mobile == base:
        return 'ready'
    return 'conflict'


def preserve(directory, data):
    key = digest(data)
    path = Path(directory)/(key+'.sav')
    if path.exists():
        if path.is_symlink() or path.read_bytes() != data:
            raise ValueError('Immutable export archive differs from the saved bytes.')
    else:
        atomic(path,data)
    return path


def remember_device(config,raw,metadata,now=None):
    """Retain the fully verified device result even while phone sync is pending."""
    now=time.time() if now is None else now
    root=Path(config['state_directory'])
    preserve(root/'versions',raw)
    pointer=dict(metadata,format=1,source=SOURCE,bytes=SIZE,checked_at=now)
    archive=root/'device-snapshots'/(metadata['sha256']+'.json')
    if not archive.exists():atomic(archive,pointer)
    atomic(root/'latest-device.json',pointer)


def progress_label(metadata):
    if metadata['sha256']==KNOWN_ROUTE8:
        return 'Carter, 18:00 played, Route 8, 3 badges'
    stamp=datetime.fromtimestamp(timestamp(metadata['captured_at'])).astimezone()
    return 'Anbernic backup dated '+stamp.strftime('%b %-d, %Y at %-I:%M %p')


def retained_device_snapshot(config,sha256=None,reader=None):
    """Reverify the retained exact source; its timestamp is not a freshness claim."""
    pointer=read_json(Path(config['state_directory'])/'latest-device.json',{})
    if sha256 is not None and pointer.get('sha256')!=sha256:
        if not HEX.fullmatch(sha256):raise KeyError('Unknown retained snapshot.')
        pointer=read_json(Path(config['state_directory'])/'device-snapshots'/(sha256+'.json'),{})
    key=pointer.get('sha256','')
    if (pointer.get('format')!=1 or pointer.get('source')!=SOURCE
            or pointer.get('bytes')!=SIZE or not HEX.fullmatch(key)
            or (sha256 is not None and key!=sha256)):
        raise KeyError('No matching retained device snapshot.')
    reader=reader or GitSnapshot(config)
    raw,metadata=device(config,reader,pointer['source_commit'])
    if metadata['sha256']!=key:
        raise ValueError('Retained snapshot differs from its device source.')
    return raw,dict(metadata,label=progress_label(metadata),bytes=SIZE,
                    filename=DOWNLOAD_NAME,checked_at=pointer['checked_at'],
                    manual_user_choice=True,automatically_reconciled=False,
                    retained_device_snapshot=True)


def selected_device_download(config,sha256,reader=None,now=None):
    """An explicit selection must still be the newest source at download time."""
    if not isinstance(sha256,str) or not HEX.fullmatch(sha256):
        raise KeyError('Unknown selected snapshot.')
    # Require this to be a previously verified displayed choice, then fetch the
    # current remote source. A newer save is shown for a new explicit selection.
    retained_device_snapshot(config,sha256,reader)
    reader=reader or GitSnapshot(config)
    try:
        raw,metadata=device(config,reader,reader.fetch())
    except (OSError,RuntimeError,ValueError,KeyError,TypeError,subprocess.TimeoutExpired):
        raise Waiting('device_check_pending','The latest Anbernic backup could not be checked. A dated preserved copy is available under Saved backups.')
    remember_device(config,raw,metadata,now)
    if metadata['sha256']!=sha256:
        raise Waiting('newer_device_save','A newer Anbernic save is available. Check its label and choose Download selected save again.')
    return retained_device_snapshot(config,sha256,reader)


def agreement_receipt(config,handheld,mobile,now):
    """Archive an observed coherent equality, never an intended/downloaded import."""
    key=handheld['sha256']
    if (mobile.get('sha256')!=key or not HEX.fullmatch(key)
            or not COMMIT.fullmatch(handheld.get('source_commit',''))
            or mobile.get('rom_sha1')!=ROM_SHA1 or mobile.get('rom_sha256')!=ROM_SHA256
            or mobile.get('delta_identifier')!=DELTA_ID or mobile.get('bytes')!=SIZE):
        raise ValueError('An agreement requires verified matching phone and device bytes.')
    root=Path(config['phone_cache']).parent/'handoff-agreements'/ROM_SHA1
    record={'format':1,'rom_sha1':ROM_SHA1,'rom_sha256':ROM_SHA256,
            'delta_identifier':DELTA_ID,'sha256':key,
            'source_commit':handheld['source_commit'],
            'confirmed_utc':datetime.fromtimestamp(now,timezone.utc).isoformat()}
    path=root/(key+'.json')
    if path.exists():
        old=read_json(path,{})
        if (path.is_symlink() or any(old.get(k)!=record[k] for k in
                ['format','rom_sha1','rom_sha256','delta_identifier','sha256'])
                or not COMMIT.fullmatch(old.get('source_commit',''))):
            raise ValueError('The immutable observed-agreement receipt differs.')
        timestamp(old['confirmed_utc'])
    else:
        atomic(path,record)
    return path


class DropboxOrdinaryFile:
    """Writes ordinary user files only, outside Delta-managed storage."""
    def __init__(self, directory):
        if directory != 'dropbox:Anbernic Transfers':
            raise ValueError('Dropbox export directory must be the ordinary Anbernic Transfers folder.')
        self.directory = directory

    def publish(self, local, sha256, captured_at):
        instant = datetime.fromtimestamp(timestamp(captured_at),timezone.utc)
        name = 'Pokemon - Unbound - Anbernic-'+instant.strftime('%Y%m%dT%H%M%SZ')+'-'+sha256[:8]+'.sav'
        return self._publish(local,sha256,name)

    def publish_selected(self,local,sha256):
        """A stable Files-picker name, only after an explicit user choice."""
        return self._publish(local,sha256,DOWNLOAD_NAME)

    def _publish(self,local,sha256,name):
        path=Path(local)
        raw=path.read_bytes()
        if (path.is_symlink() or not HEX.fullmatch(sha256) or len(raw)!=SIZE
                or digest(raw)!=sha256 or Path(name).name!=name):
            raise ValueError('Export bytes changed before publication.')
        remote = self.directory+'/'+name
        p = subprocess.run(['/usr/bin/rclone','--log-level','ERROR','copyto',str(local),remote],
                           capture_output=True,timeout=20)
        if p.returncode:
            raise RuntimeError('Dropbox save-file upload did not complete.')
        p = subprocess.run(['/usr/bin/rclone','--log-level','ERROR','cat','--count',str(SIZE+1),remote],
                           capture_output=True,timeout=20)
        if p.returncode or len(p.stdout) != SIZE or digest(p.stdout) != sha256:
            raise ValueError('Dropbox save-file readback did not match.')
        return {'sha256':sha256,'filename':name,'verified_at':time.time(),
                'directory':'Anbernic Transfers','bytes':SIZE}


def poll(config, reader=None, cloud=None, now=None):
    now = time.time() if now is None else now
    root = Path(config['state_directory'])
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    result = {'checked_at':now,'available':False,'return_import_automated':False,
              'delta_managed_storage_writes':False}
    with (root/'export.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        try:
            if not config.get('minimum_device_commit'):
                raise Waiting('waiting_device_verification','Waiting for the first verified Anbernic save.')
            reader = reader or GitSnapshot(config)
            raw, metadata = device(config,reader,reader.fetch())
            saved = preserve(root/'versions',raw)
            remember_device(config,raw,metadata,now)
            result.update(metadata)
            mobile, mobile_metadata = phone(config,now)
            base = read_json(root/'agreement.json',{}).get('sha256',config['initial_agreement_sha256'])
            if not HEX.fullmatch(base or ''):
                raise ValueError('Handoff agreement is not initialized.')
            action = decide(base,metadata['sha256'],mobile_metadata['sha256'])
            result.update(state=action,phone_sha256=mobile_metadata['sha256'],base_sha256=base)
            if action == 'same':
                agreement_receipt(config,metadata,mobile_metadata,now)
                atomic(root/'agreement.json',{'sha256':metadata['sha256'],
                                             'source_commit':metadata['source_commit'],'checked_at':now})
            if action in ('same','ready'):
                result.update(available=True,bytes=SIZE,filename=DOWNLOAD_NAME)
                published = read_json(root/'published.json',{})
                if config.get('publish_dropbox'):
                    try:
                        if published.get('sha256') != metadata['sha256']:
                            cloud = cloud or DropboxOrdinaryFile(config['dropbox_directory'])
                            published = cloud.publish(saved,metadata['sha256'],metadata['captured_at'])
                            atomic(root/'published.json',published)
                        result['dropbox_copy'] = published
                    except (OSError,RuntimeError,ValueError,subprocess.TimeoutExpired):
                        result['dropbox_pending'] = True
                if action == 'same':
                    result['detail'] = 'The latest verified Anbernic save matches the phone copy.'
                else:
                    result['detail'] = 'Anbernic progress is ready for Delta’s normal save-file import.'
            elif action == 'phone_ahead':
                result['detail'] = 'The phone copy changed since the last handoff; the Anbernic still has the agreed save.'
            else:
                result['detail'] = 'Both devices changed; both versions are preserved for comparison.'
        except Waiting as exc:
            result.update(available=False,state=exc.state,detail=exc.detail)
        except (OSError,RuntimeError,ValueError,KeyError,TypeError,subprocess.TimeoutExpired):
            result.update(available=False,state='waiting_for_current_backup',detail='Waiting for a current verified save backup.')
        atomic(root/'status.json',result)
    return result


def download(config, now=None):
    """Recheck current phone coherence for every HTTP download request."""
    now = time.time() if now is None else now
    root = Path(config['state_directory'])
    status = read_json(root/'status.json',{})
    if (not status.get('available') or status.get('state') not in ('ready','same')
            or now-status.get('checked_at',0)>config.get('fresh_seconds',180)
            or status.get('checked_at',0)-now>60):
        raise Waiting(status.get('state','waiting_device_verification'),status.get('detail','Waiting for a verified Anbernic save.'))
    _, mobile = phone(config,now)
    if mobile['sha256'] != status.get('phone_sha256'):
        raise Waiting('phone_sync_pending','The phone save changed; wait for a fresh comparison.')
    key = status.get('sha256','')
    if not HEX.fullmatch(key):
        raise ValueError('Invalid export pointer.')
    path = root/'versions'/(key+'.sav')
    if path.is_symlink():
        raise ValueError('Export must be a regular file.')
    raw = path.read_bytes()
    if len(raw) != SIZE or digest(raw) != key:
        raise ValueError('Export bytes did not verify.')
    return raw,status


def manual_snapshot(config, sha256, reader=None):
    """Export a specifically approved backup chosen by the user.

    This path verifies the same device lineage, fixed save path, size and every
    chunk/file hash. It does not reconcile phone progress, alter the agreement,
    publish a cloud file or write Delta. The caller labels it as a manual choice.
    """
    if not isinstance(sha256,str) or not HEX.fullmatch(sha256):
        raise KeyError('Unknown snapshot.')
    choices = [x for x in config.get('manual_snapshots',[])
               if isinstance(x,dict) and x.get('sha256') == sha256]
    if not choices:
        return retained_device_snapshot(config,sha256,reader)
    if len(choices) != 1:
        raise KeyError('Unknown snapshot.')
    chosen = choices[0]
    if (chosen.get('verified') is not True or chosen.get('source') != SOURCE
            or chosen.get('bytes') != SIZE or not isinstance(chosen.get('label'),str)
            or not 0 < len(chosen['label']) <= 240):
        raise ValueError('Snapshot approval does not match the supported save.')
    reader = reader or GitSnapshot(config)
    raw, metadata = device(config,reader,chosen['commit'])
    if metadata['sha256'] != sha256 or len(raw) != chosen['bytes']:
        raise ValueError('Approved snapshot bytes differ from the verified source.')
    preserve(Path(config['state_directory'])/'versions',raw)
    return raw,dict(metadata,label=chosen['label'],bytes=SIZE,
                    filename=DOWNLOAD_NAME,
                    manual_user_choice=True,automatically_reconciled=False)


def note_selection(config,record,now=None):
    """Request a bounded faster READ-ONLY check; never acknowledge an import."""
    now=time.time() if now is None else now
    if not HEX.fullmatch(record.get('sha256','')) or record.get('bytes')!=SIZE:
        raise ValueError('Selection is not a verified ordinary save.')
    root=Path(config['state_directory'])
    atomic(root/'phone-capture-window.json',{
        'requested_at':now,'until':now+600,'sha256':record['sha256'],
        'source_commit':record.get('source_commit'),'bytes':SIZE,
        'event':'verified save selected; native Delta import not confirmed',
        'phone_import_confirmed':False})


def manual_dropbox(config,sha256,reader=None,cloud=None):
    """Explicit normal export to a stable file outside Delta-managed storage."""
    raw,record=manual_snapshot(config,sha256,reader)
    root=Path(config['state_directory'])
    with (root/'manual-publish.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        saved=preserve(root/'versions',raw)
        cloud=cloud or DropboxOrdinaryFile('dropbox:Anbernic Transfers')
        published=cloud.publish_selected(saved,sha256)
        atomic(root/'manual-dropbox.json',dict(published,
            source_commit=record['source_commit'],manual_user_choice=True,
            phone_import_confirmed=False))
    note_selection(config,record)
    return record,published


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,default=ROOT/'config.json')
    parser.add_argument('action',choices=['once','daemon','status'])
    args = parser.parse_args()
    config = read_json(args.config,{})
    if args.action == 'status':
        print(json.dumps(read_json(Path(config['state_directory'])/'status.json',{}),indent=2))
        return
    while True:
        result = poll(config)
        if args.action == 'once':
            print(json.dumps(result,indent=2))
            return
        time.sleep(config.get('poll_seconds',30))


if __name__ == '__main__':
    main()
