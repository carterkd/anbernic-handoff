#!/usr/bin/env python3
"""Read private backups/Delta in the cloud and prepare a minimal sealed site."""
from pathlib import Path
from datetime import datetime,timezone
import argparse
import base64
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import time
import game_backup
import delta_readonly_sync as delta
import handheld_phone_export as exporter
from save_handoff import GitSnapshot

ROOT=Path(__file__).resolve().parent.parent
ROM_SHA1=exporter.ROM_SHA1
ROM_SHA256=exporter.ROM_SHA256
DELTA_ID=exporter.DELTA_ID
REMOTE='git@github.com:carterkd/anbernic-game-saves.git'
MINIMUM='15c1cb3b399afa38e56d3b4c71456719e93b3e62'


def files_changed(cache,manifest):
    present={}
    for path in cache.rglob('*'):
        if path.is_file() and not path.is_symlink() and not any(p.startswith('.') for p in path.relative_to(cache).parts):
            present['delta-phone/'+path.relative_to(cache).as_posix()]=hashlib.sha256(path.read_bytes()).hexdigest()
    old={k:v['sha256'] for k,v in manifest['files'].items() if k.startswith('delta-phone/')}
    return present!=old


def prepare(work,key_file,push=False):
    work.mkdir(mode=0o700,parents=True,exist_ok=True)
    repository=work/'private-reader'
    config={'repository':str(repository),'remote':REMOTE,'branch':'native-cloud-sync',
            'ssh_key':str(key_file),'known_hosts':str(ROOT/'software/github_known_hosts'),
            'network_timeout':30,'rom_sha1':ROM_SHA1,'rom_sha256':ROM_SHA256,
            'delta_identifier':DELTA_ID,'minimum_device_commit':MINIMUM,
            'state_directory':str(work/'backup-state')}
    env=game_backup.environment(config)
    if not (repository/'.git').exists():
        cloned=subprocess.run(['git','clone','--quiet','--single-branch','--branch','native-cloud-sync',REMOTE,str(repository)],
                              env=env,capture_output=True,text=True,timeout=60)
        if cloned.returncode:
            raise RuntimeError('Private save history unavailable: '+cloned.stderr[-600:])
    else:
        game_backup.git(config,'fetch','--quiet','origin','refs/heads/native-cloud-sync')
        game_backup.git(config,'reset','--hard','FETCH_HEAD')
    game_backup.git(config,'config','user.name','Anbernic Cloud Save Service')
    game_backup.git(config,'config','user.email','anbernic-cloud@users.noreply.github.com')
    old=json.loads(game_backup.git(config,'show','HEAD:latest.json'))
    restored=work/'restored'
    if restored.exists():shutil.rmtree(restored)
    count=game_backup.restore(config,restored)
    cache=restored/'delta-phone';cache.mkdir(exist_ok=True)
    descriptor=cache/'service-state/cloud-service.json'
    if not descriptor.exists():
        delta.atomic(descriptor,{'format':1,'service':'GitHub Actions cloud handoff',
            'page':'https://carterkd.github.io/anbernic-handoff/',
            'laptop_required':False,'delta_managed_storage_writes':False})
    phone_config={'remote':'dropbox','remote_folder':'dropbox:Delta Emulator','cache':str(cache),
        'games':[{'title':'Pokémon Unbound','rom_sha1':ROM_SHA1,'rom_sha256':ROM_SHA256,
                  'delta_identifier':DELTA_ID,'accepted_save_sizes':[131072]}]}
    phone_ok=False
    try:
        phone_status=delta.poll(phone_config)
        phone_ok=True
    except (delta.NotReady,subprocess.TimeoutExpired):
        phone_status={'state':'waiting','previous_archives_preserved':True}
    (work/'phone-status.json').write_text(json.dumps(phone_status,indent=2)+'\n')
    reader=GitSnapshot(dict(config,branch='rg35xx-pro'))
    raw,metadata=exporter.device(config,reader,reader.fetch())
    if phone_ok:
        mobile=json.loads((cache/ROM_SHA1/'latest.json').read_text())
        if mobile['sha256']==metadata['sha256']:
            exporter.agreement_receipt({'phone_cache':str(cache/ROM_SHA1)},metadata,mobile,time.time())
    changed=files_changed(cache,old)
    if push and changed:
        config['sources']=[{'label':'delta-phone','path':str(cache)}]
        result=game_backup.snapshot(config,'Cloud Delta capture and handoff observation')
        if result['problems']:raise RuntimeError('Phone backup capture was incomplete')
        game_backup.upload(config)
    payload={'format':1,'rom_sha256':ROM_SHA256,'save_sha256':hashlib.sha256(raw).hexdigest(),
             'save_base64':base64.b64encode(raw).decode(),'bytes':len(raw),
             'source_commit':metadata['source_commit'],'backed_up_utc':metadata['captured_at']}
    if payload['save_sha256']==exporter.KNOWN_ROUTE8:
        payload['description']='Carter · 18:00 played · Route 8 · 3 badges'
    frontend=hashlib.sha256()
    assets=['index.html','app.js','save-packet.js','style.css']
    for name in assets:
        path=ROOT/'site'/name
        frontend.update(name.encode());frontend.update(path.read_bytes())
    payload['site_revision']=frontend.hexdigest()
    private=work/'payload.json';private.write_text(json.dumps(payload));private.chmod(0o600)
    output=work/'dist'
    if output.exists():shutil.rmtree(output)
    output.mkdir()
    for name in assets:shutil.copyfile(ROOT/'site'/name,output/name)
    (output/'.nojekyll').write_text('')
    previous=work/'previous-packet.json'
    subprocess.run(['node',str(ROOT/'software/packet.mjs'),'seal',str(private),str(output/'packet.json'),str(previous)],check=True)
    is_new=not previous.exists() or previous.read_bytes()!=(output/'packet.json').read_bytes()
    summary={'device_save_verified':True,'restored_phone_archive_files':count,
             'phone_coherent':phone_ok,'phone_cache_changed':changed,'phone_history_pushed':push and changed,
             'publish_needed':is_new,'download_bytes':len(raw),'laptop_required':False}
    (work/'result.json').write_text(json.dumps(summary,indent=2)+'\n')
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'],'a') as f:f.write('publish_needed='+str(is_new).lower()+'\n')
    print(json.dumps(summary))
    return summary


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work',type=Path,required=True)
    parser.add_argument('--ssh-key',type=Path,required=True)
    parser.add_argument('--push-phone',action='store_true')
    args=parser.parse_args()
    prepare(args.work,args.ssh_key,args.push_phone)
