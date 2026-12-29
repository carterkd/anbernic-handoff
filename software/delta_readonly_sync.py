#!/usr/bin/env python3
"""Archive coherent Delta cloud saves using read-only rclone operations."""
from pathlib import Path
from datetime import datetime,timezone
import argparse
import fcntl
import hashlib
import json
import math
import os
import secrets
import subprocess
import time

ROOT=Path('/home/carter/.local/share/anbernic/sync/delta')
LIBRARY=Path('/home/carter/.local/share/anbernic/staged-library')


class NotReady(RuntimeError):
    pass


def atomic(path,data):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    if not isinstance(data,bytes):data=(json.dumps(data,indent=2)+'\n').encode()
    temp=path.with_name(path.name+'.tmp-'+secrets.token_hex(4))
    with temp.open('xb') as f:f.write(data);f.flush();os.fsync(f.fileno())
    temp.chmod(0o600);os.replace(temp,path)


def read_json(path,default):
    try:return json.loads(Path(path).read_text())
    except FileNotFoundError:return default


class RcloneReadOnly:
    def command(self,*args):
        binary=os.environ.get('RCLONE_BINARY','/usr/bin/rclone')
        p=subprocess.run([binary,'--log-level','ERROR',*args],capture_output=True,timeout=25)
        if p.returncode:
            raise NotReady(p.stderr.decode(errors='replace')[-600:].strip() or 'Cloud source not available')
        return p.stdout

    def read(self,path):
        # Delta can change only a record filename's casing when updating it.
        # rclone 1.60 cat otherwise returns empty output for that old spelling.
        parent,name=path.rsplit('/',1)
        if not hasattr(self,'_file_names'):self._file_names={}
        if parent not in self._file_names:
            data=self.command('lsf',parent,'--files-only','--max-depth','1').decode()
            self._file_names[parent]=data.splitlines()
        candidates=[x for x in self._file_names[parent] if x.casefold()==name.casefold()]
        if len(candidates)!=1:raise NotReady('Cloud filename is missing or ambiguous')
        data=self.command('cat',parent+'/'+candidates[0])
        if not data:raise NotReady('Cloud file is empty; preserve the previous archive')
        return data

    def folders(self,path):
        try:data=self.command('lsf',path,'--dirs-only','--max-depth','1').decode()
        except NotReady:return []
        return [x.rstrip('/') for x in data.splitlines()]


def discover(remote,config):
    explicit=config.get('remote_folder')
    if explicit:return explicit.rstrip('/')
    candidates=[]
    for parent in [config['remote']+':',config['remote']+':Apps']:
        for name in remote.folders(parent):
            if name.casefold() in {'delta emulator','delta'}:
                candidates.append(parent.rstrip('/')+('/' if not parent.endswith(':') else '')+name)
    if len(candidates)!=1:
        raise NotReady('Enable Delta Sync with Dropbox; no unambiguous Delta folder is available' if not candidates else 'Multiple Delta folders found; choose the intended folder explicitly')
    return candidates[0]


def coherent_save(remote,folder,game):
    identifier=game.get('delta_identifier',game['rom_sha1'])
    prefix=folder.rstrip('/')+'/GameSave-'+identifier
    raw=remote.read(prefix)
    if len(raw)>1024*1024:raise NotReady('Unexpectedly large Delta metadata')
    try:record=json.loads(raw)
    except (ValueError,UnicodeDecodeError):raise NotReady('Delta metadata is not ready')
    if not isinstance(record,dict):raise NotReady('Unexpected Delta metadata shape')
    if record.get('type')!='GameSave' or record.get('identifier')!=identifier:
        raise NotReady('Cloud record belongs to a different game')
    relationships=record.get('relationships',{})
    if not isinstance(relationships,dict):raise NotReady('Unexpected Delta relationships')
    relationship=relationships.get('game',{})
    if not isinstance(relationship,dict):raise NotReady('Unexpected Delta game relationship')
    relation=relationship.get('identifier')
    if relation and relation!=identifier:raise NotReady('Cloud game relationship differs')
    files=record.get('files',[])
    entries=[x for x in files if isinstance(x,dict) and x.get('identifier')=='gameSave'] if isinstance(files,list) else []
    if len(entries)!=1:raise NotReady('No unique battery-save attachment is available')
    attachment=entries[0]
    data=remote.read(prefix+'-gameSave')
    if len(data) not in game['accepted_save_sizes'] or attachment.get('size')!=len(data):
        raise NotReady('Unexpected battery-save size; preserve the last good copy')
    expected=attachment.get('sha1Hash')
    if not isinstance(expected,str) or hashlib.sha1(data).hexdigest()!=expected:
        raise NotReady('Delta record and save differ; wait for its upload to finish')
    primary=record.get('record',{})
    if not isinstance(primary,dict):raise NotReady('Unexpected Delta primary record')
    if primary.get('sha1') not in (None,expected):
        raise NotReady('Delta primary-save metadata differs; wait for a coherent copy')
    if remote.read(prefix)!=raw:raise NotReady('Delta changed during capture; retry later')
    return data,record


def poll(config,remote=None):
    cache=Path(config['cache']);cache.mkdir(parents=True,exist_ok=True)
    with (cache/'.capture.lock').open('a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise NotReady('Another capture is already running')
        return capture(config,remote)


def capture(config,remote=None):
    remote=remote or RcloneReadOnly()
    folder=discover(remote,config)
    captured=[]
    for game in config['games']:
        data,record=coherent_save(remote,folder,game)
        digest=hashlib.sha256(data).hexdigest()
        dest=Path(config['cache'])/game['rom_sha1']
        latest=read_json(dest/'latest.json',{})
        save=dest/(digest+'.sav')
        if latest.get('sha256')==digest and save.is_file() and save.read_bytes()==data:
            captured.append({'game':game['title'],'state':'unchanged','sha256':digest});continue
        if save.exists():
            if save.read_bytes()!=data:raise RuntimeError('Existing immutable save archive differs')
        else:atomic(save,data)
        metadata=dest/(digest+'.delta-record.json')
        if not metadata.exists():atomic(metadata,record)
        item={'captured_utc':datetime.now(timezone.utc).isoformat(),'title':game['title'],
              'rom_sha1':game['rom_sha1'],'rom_sha256':game['rom_sha256'],
              'delta_identifier':game.get('delta_identifier',game['rom_sha1']),
              'bytes':len(data),'sha256':digest,'save_file':save.name,
              'record_file':metadata.name,'source':'Delta Dropbox; read-only capture',
              'requires_cold_boot_verification_before_first_install':True}
        atomic(dest/'latest.json',item)
        captured.append({'game':game['title'],'state':'archived','sha256':digest})
    return {'checked_utc':datetime.now(timezone.utc).isoformat(),'remote_folder':folder,
            'cloud_writes_enabled':False,'games':captured,'return_to_delta_requires_native_import':True}


def capture_interval(config,now=None):
    """Briefly observe native imports more often, without accepting downloads as imports."""
    normal=max(5,float(config.get('poll_seconds',30)))
    source=config.get('handoff_capture_window')
    if not source:return normal
    now=time.time() if now is None else now
    try:
        request=read_json(source,{})
        start=float(request['requested_at']);end=float(request['until'])
        if (math.isfinite(start) and math.isfinite(end)
                and now-600<=start<=now and start<end<=start+600 and now<end
                and request.get('phone_import_confirmed') is False):
            return min(normal,5)
    except (OSError,ValueError,KeyError,TypeError):pass
    return normal


def prepare():
    os.umask(0o077);ROOT.mkdir(parents=True,exist_ok=True);ROOT.chmod(0o700)
    rom=LIBRARY/'roms/gba/Pokemon - Unbound v2.1.1.1.gba'
    data=rom.read_bytes()
    existing=read_json(ROOT/'config.json',{})
    config={'remote':'dropbox','remote_folder':existing.get('remote_folder'),
            'cache':str(ROOT/'phone-cache'),'poll_seconds':30,
            'games':[{'title':'Pokémon Unbound','rom_sha1':hashlib.sha1(data).hexdigest(),
                      'rom_sha256':hashlib.sha256(data).hexdigest(),
                      'save_basename':'Pokemon - Unbound v2.1.1.1','accepted_save_sizes':[131072,131088]}]}
    # Keep an explicitly verified Delta ROM identity (e.g. a padding-trimmed copy).
    for old in existing.get('games',[]):
        if old.get('rom_sha256')==config['games'][0]['rom_sha256']:
            for key in ('delta_identifier','rom_identity_verification'):
                if key in old:config['games'][0][key]=old[key]
    Path(config['cache']).mkdir(parents=True,exist_ok=True)
    atomic(ROOT/'config.json',config)
    unit=Path('/home/carter/.config/systemd/user/delta-readonly-sync.service')
    atomic(unit,f'''[Unit]
Description=Read-only Delta cloud save capture
After=network-online.target

[Service]
ExecStart=/usr/bin/python3 {Path(__file__).resolve()} --config {ROOT}/config.json daemon
Restart=on-failure
RestartSec=15
UMask=0077
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=default.target
'''.encode())
    print(json.dumps({'config':str(ROOT/'config.json'),'cloud_writes_enabled':False,
                      'phone_sync_must_be_connected':True,'return_import_automated':False},indent=2))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config',type=Path,default=ROOT/'config.json')
    p.add_argument('action',choices=['prepare','poll','daemon','status'])
    a=p.parse_args()
    if a.action=='prepare':return prepare()
    if a.action=='status':print(json.dumps(read_json(ROOT/'status.json',{}),indent=2));return
    config=read_json(a.config,{})
    while True:
        try:result=poll(config)
        except (NotReady,subprocess.TimeoutExpired) as error:
            result={'checked_utc':datetime.now(timezone.utc).isoformat(),'state':'waiting',
                    'detail':str(error),'cloud_writes_enabled':False,'previous_archives_preserved':True}
        atomic(ROOT/'status.json',result)
        if a.action=='poll':print(json.dumps(result,indent=2));return
        # Check a local handoff request within five seconds, without polling the
        # cloud more often outside its bounded selection window.
        deadline=time.time()+capture_interval(config)
        while time.time()<deadline:
            time.sleep(min(5,max(0,deadline-time.time())))
            deadline=min(deadline,time.time()+capture_interval(config))


if __name__=='__main__':main()
