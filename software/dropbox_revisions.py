#!/usr/bin/env python3
"""Read Delta's published, revision-pinned saves through normal Dropbox APIs."""
from pathlib import Path
from datetime import datetime, timezone
import configparser
import hashlib
import json
import os
import re
import subprocess
import urllib.error
import urllib.request
import delta_readonly_sync as delta

REV=re.compile(r'^[0-9a-f]{9,64}$')
SHA1=re.compile(r'^[0-9a-f]{40}$')


def content_hash(data):
    blocks=b''.join(hashlib.sha256(data[i:i+4*1024*1024]).digest()
                    for i in range(0,len(data),4*1024*1024))
    return hashlib.sha256(blocks).hexdigest()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        raise delta.NotReady('Unexpected redirect from the Dropbox API')


class DropboxReader:
    """Only metadata, revision lists and downloads; no managed-cloud writes."""
    def __init__(self,token):
        self._token=token
        self._opener=urllib.request.build_opener(NoRedirect)

    @classmethod
    def from_rclone(cls,folder):
        # Let established rclone OAuth handling refresh its existing credential.
        delta.RcloneReadOnly().command('lsf',folder,'--files-only','--max-depth','1')
        path=os.environ.get('RCLONE_CONFIG')
        if not path:
            result=subprocess.run(['rclone','config','file'],capture_output=True,text=True,check=True)
            path=result.stdout.strip().splitlines()[-1]
        parser=configparser.ConfigParser(interpolation=None)
        parser.read(path)
        token=json.loads(parser.get('dropbox','token'))['access_token']
        if not token:raise delta.NotReady('Dropbox account access is unavailable')
        return cls(token)

    def request(self,route,arguments,limit=1024*1024,download=False):
        allowed={'files/download','files/get_metadata','files/list_revisions'}
        if route not in allowed:raise ValueError('Only approved read-only routes are available')
        base='https://content.dropboxapi.com/2/' if download else 'https://api.dropboxapi.com/2/'
        headers={'Authorization':'Bearer '+self._token}
        if download:
            headers['Dropbox-API-Arg']=json.dumps(arguments,ensure_ascii=True)
            data=None
        else:
            headers['Content-Type']='application/json'
            data=json.dumps(arguments).encode()
        request=urllib.request.Request(base+route,data=data,headers=headers,method='POST')
        try:
            with self._opener.open(request,timeout=15) as response:
                raw=response.read(limit+1)
                if len(raw)>limit:raise delta.NotReady('Dropbox response exceeds the allowed size')
                if download:
                    metadata=json.loads(response.headers['Dropbox-API-Result'])
                    if metadata.get('size')!=len(raw) or metadata.get('content_hash')!=content_hash(raw):
                        raise delta.NotReady('Dropbox file content did not verify')
                    return raw,metadata
                return json.loads(raw)
        except urllib.error.HTTPError as error:
            raise delta.NotReady('Dropbox read unavailable (HTTP '+str(error.code)+')') from None
        except (urllib.error.URLError,TimeoutError,ValueError,KeyError) as error:
            raise delta.NotReady('Dropbox read response did not verify') from None

    def download(self,path,revision=None,limit=1024*1024):
        arguments={'path':path}
        if revision:
            if not REV.fullmatch(revision):raise delta.NotReady('Invalid Dropbox file revision')
            arguments['rev']=revision
        raw,metadata=self.request('files/download',arguments,limit,download=True)
        if revision and metadata.get('rev')!=revision:
            raise delta.NotReady('Dropbox returned a different revision')
        return raw,metadata

    def metadata(self,path):
        return self.request('files/get_metadata',{'path':path})

    def revisions(self,path,limit=30):
        data=self.request('files/list_revisions',{'path':path,'mode':{'.tag':'path'},'limit':limit})
        if data.get('is_deleted') or not isinstance(data.get('entries'),list):
            raise delta.NotReady('The Delta record revision list is unavailable')
        return data['entries']


def paths(game):
    identifier=game['delta_identifier']
    if not SHA1.fullmatch(identifier):raise ValueError('Invalid configured game identity')
    record='/Delta Emulator/GameSave-'+identifier
    return record,record+'-gameSave'


def record_attachment(raw,game):
    try:record=json.loads(raw)
    except (ValueError,UnicodeError):raise delta.NotReady('Delta metadata is not ready') from None
    if (not isinstance(record,dict) or record.get('type')!='GameSave' or
            record.get('identifier')!=game['delta_identifier']):
        raise delta.NotReady('Delta metadata belongs to another game')
    relationships=record.get('relationships',{})
    if not isinstance(relationships,dict):raise delta.NotReady('Invalid Delta relationships')
    relation=relationships.get('game',{})
    if not isinstance(relation,dict):raise delta.NotReady('Invalid Delta game relationship')
    if relation.get('identifier') not in (None,game['delta_identifier']):
        raise delta.NotReady('Delta game relationship differs')
    files=record.get('files',[])
    if not isinstance(files,list):raise delta.NotReady('Invalid Delta attachment list')
    attachments=[f for f in files if isinstance(f,dict) and f.get('identifier')=='gameSave']
    if len(attachments)!=1:raise delta.NotReady('No unique Delta save is published')
    attachment=attachments[0]
    expected_path=paths(game)[1]
    if (attachment.get('remoteIdentifier','').casefold()!=expected_path.casefold() or
            not REV.fullmatch(attachment.get('versionIdentifier','')) or
            not SHA1.fullmatch(attachment.get('sha1Hash','')) or
            attachment.get('size') not in game['accepted_save_sizes']):
        raise delta.NotReady('Published Delta attachment identity differs')
    primary=record.get('record',{})
    if not isinstance(primary,dict) or primary.get('sha1') not in (None,attachment['sha1Hash']):
        raise delta.NotReady('Delta primary metadata and attachment differ')
    return record,attachment


def verified_attachment(reader,attachment,game):
    data,metadata=reader.download(attachment['remoteIdentifier'],attachment['versionIdentifier'],512*1024)
    if (metadata.get('path_lower','').casefold()!=paths(game)[1].casefold() or
            len(data)!=attachment['size'] or hashlib.sha1(data).hexdigest()!=attachment['sha1Hash'] or
            metadata.get('rev')!=attachment['versionIdentifier']):
        raise delta.NotReady('The published Delta attachment did not verify')
    return data,metadata


def capture(config,reader):
    game=config['games'][0]
    record_path,save_path=paths(game)
    raw,record_metadata=reader.download(record_path)
    if record_metadata.get('path_lower','').casefold()!=record_path.casefold():
        raise delta.NotReady('Unexpected Delta record path')
    record,attachment=record_attachment(raw,game)
    data,file_metadata=verified_attachment(reader,attachment,game)
    head=reader.metadata(save_path)
    stable=reader.metadata(record_path)
    if stable.get('id')!=record_metadata.get('id') or stable.get('rev')!=record_metadata.get('rev'):
        raise delta.NotReady('Delta changed during capture; retry later')
    key=hashlib.sha256(data).hexdigest()
    directory=Path(config['cache'])/game['rom_sha1']
    save=directory/(key+'.sav')
    if save.exists():
        if save.is_symlink() or save.read_bytes()!=data:raise RuntimeError('Immutable phone copy differs')
    else:delta.atomic(save,data)
    revision=record_metadata['rev']
    if not REV.fullmatch(revision):raise delta.NotReady('Invalid Delta record revision')
    record_file=directory/(key+'.'+revision+'.delta-record.json')
    if record_file.exists():
        if record_file.read_bytes()!=raw:raise RuntimeError('Immutable phone record differs')
    else:delta.atomic(record_file,raw)
    metadata={'title':game['title'],'rom_sha1':game['rom_sha1'],'rom_sha256':game['rom_sha256'],
              'delta_identifier':game['delta_identifier'],'bytes':len(data),'sha256':key,
              'save_file':save.name,'record_file':record_file.name,
              'source':'Delta Dropbox; verified published record-pinned revision',
              'provider_record_rev':revision,'provider_record_id':record_metadata['id'],
              'provider_save_rev':attachment['versionIdentifier'],
              'provider_record_utc':record_metadata['server_modified']}
    prior=delta.read_json(directory/'latest.json',{})
    comparison={k:v for k,v in prior.items() if k!='captured_utc'}
    if comparison==metadata:metadata=prior
    else:
        metadata['captured_utc']=datetime.now(timezone.utc).isoformat()
        delta.atomic(directory/'latest.json',metadata)
    status={'phone_published_verified':True,'phone_pending':head.get('rev')!=attachment['versionIdentifier'],
            'record_metadata':record_metadata,'attachment_metadata':file_metadata,'sha256':key}
    return data,metadata,status


def historical_agreement(reader,game,current_status,known_save):
    """Prove a native import from a prior committed Delta record, never a download."""
    record_path,_=paths(game)
    current=current_status['record_metadata']
    sha1=hashlib.sha1(known_save).hexdigest()
    entries=reader.revisions(record_path,30)
    seen_current=False
    for entry in entries:
        if entry.get('id')!=current.get('id'):continue
        revision=entry.get('rev','')
        if revision==current['rev']:seen_current=True
        if not seen_current or not REV.fullmatch(revision):continue
        raw,metadata=reader.download(record_path,revision)
        if metadata.get('id')!=current['id']:raise delta.NotReady('Delta history identity changed')
        try:record,attachment=record_attachment(raw,game)
        except delta.NotReady:continue
        if attachment['sha1Hash']!=sha1:continue
        data,file_metadata=verified_attachment(reader,attachment,game)
        if data!=known_save:continue
        stable=reader.metadata(record_path)
        if stable.get('id')!=current['id'] or stable.get('rev')!=current['rev']:
            raise delta.NotReady('Delta history changed during verification')
        return {'record_revision':revision,'attachment_revision':file_metadata['rev'],
                'confirmed_utc':metadata['server_modified'],'proof':'Published Delta revision contains exact handheld bytes'}
    return None
