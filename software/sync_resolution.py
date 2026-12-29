"""Persist a verified common save decision for the site and handheld reader."""
from pathlib import Path
from datetime import datetime, timezone
import hashlib
import json
import re
import time
import delta_readonly_sync as delta
import dropbox_revisions as revisions
import latest_save
import handheld_phone_export as exporter
import save_progress
import save_lineage


def cached_phone(cache):
    root=Path(cache)/exporter.ROM_SHA1
    metadata=delta.read_json(root/'latest.json',{})
    key=metadata.get('sha256','')
    if (not re.fullmatch(r'[0-9a-f]{64}',key) or metadata.get('bytes')!=131072 or
            metadata.get('rom_sha1')!=exporter.ROM_SHA1 or metadata.get('rom_sha256')!=exporter.ROM_SHA256 or
            metadata.get('delta_identifier')!=exporter.DELTA_ID or metadata.get('save_file')!=key+'.sav'):
        raise ValueError('Cached phone identity did not verify')
    path=root/(key+'.sav')
    if path.is_symlink():raise ValueError('Cached phone save must be a regular file')
    raw=path.read_bytes()
    if len(raw)!=131072 or hashlib.sha256(raw).hexdigest()!=key:
        raise ValueError('Cached phone bytes did not verify')
    return raw,metadata


def descriptor(source,key,stamp,commit=None,save_time=None,time_kind=None):
    result={'source':source,'rom_sha256':exporter.ROM_SHA256,'save_sha256':key,
            'bytes':131072,'backed_up_utc':stamp}
    if commit:result['source_commit']=commit
    if save_time and time_kind:
        result.update(save_time_utc=save_time,save_time_kind=time_kind)
    if key==exporter.KNOWN_ROUTE8:result['description']='Carter · 18:00 played · Route 8 · 3 badges'
    return result


def build(cache,device_raw,device_metadata,phone_raw,phone_metadata,phone_status,
          reader=None,game=None,device_ack=None):
    root=Path(cache)/'handoff-state'/exporter.ROM_SHA1
    previous=delta.read_json(root/'latest.json',{})
    device_key=hashlib.sha256(device_raw).hexdigest()
    phone_key=hashlib.sha256(phone_raw).hexdigest() if phone_raw is not None else None
    acknowledged=None
    # Device acknowledgments describe exact previously verified phone bytes,
    # not a successful download or an unchanged handheld-origin selection.
    if device_ack:
        key=device_ack.get('sha256','')
        if re.fullmatch(r'[0-9a-f]{64}',key):
            path=Path(cache)/exporter.ROM_SHA1/(key+'.sav')
            if path.is_file() and not path.is_symlink() and hashlib.sha256(path.read_bytes()).hexdigest()==key:
                acknowledged=key
    pending=not phone_status.get('phone_published_verified') or phone_status.get('phone_pending',False)
    result=latest_save.resolve(previous,device_key,phone_key,acknowledged,pending)
    # Exact stored-bank ancestry can prove continuation even when both whole
    # files changed since the last byte-identical agreement. It never fabricates
    # a phone import receipt or infers progress from clocks, levels or location.
    if result['action']=='conflict' and phone_raw is not None and not pending:
        proof=save_lineage.continuation(device_raw,phone_raw) or save_lineage.continuation(phone_raw,device_raw)
        if proof:
            result=latest_save.resolve(previous,device_key,phone_key,acknowledged,pending,
                                       verified_parent=proof['ancestor_sha256'])
            result['continuation_proof']=proof
            delta.atomic(root/'continuations'/(proof['descendant_sha256']+'.json'),proof)
    checked_for=previous.get('history_checked_for')
    status_revision=phone_status.get('record_metadata',{}).get('rev')
    history_pair=[device_key,status_revision]
    if (result['action']=='conflict' and reader is not None and status_revision and
            checked_for!=history_pair):
        proof=revisions.historical_agreement(reader,game,phone_status,device_raw)
        checked_for=history_pair
        if proof:
            acknowledged=device_key
            receipt={'format':1,'rom_sha1':exporter.ROM_SHA1,'rom_sha256':exporter.ROM_SHA256,
                     'delta_identifier':exporter.DELTA_ID,'sha256':device_key,
                     'source_commit':device_metadata['source_commit'],**proof}
            delta.atomic(Path(cache)/'handoff-agreements'/exporter.ROM_SHA1/(device_key+'.json'),receipt)
            result=latest_save.resolve(previous,device_key,phone_key,acknowledged,pending)
    if checked_for:result['history_checked_for']=checked_for
    if phone_key==device_key and phone_status.get('phone_published_verified'):
        exporter.agreement_receipt({'phone_cache':str(Path(cache)/exporter.ROM_SHA1)},device_metadata,phone_metadata,time.time())
    entries={device_key:descriptor('Anbernic',device_key,device_metadata['captured_at'],device_metadata['source_commit'],
                                  device_metadata.get('save_modified_utc'),'file_updated')}
    if phone_key:
        stamp=phone_metadata.get('provider_record_utc',phone_metadata['captured_utc'])
        if phone_key==device_key:
            entries[device_key]['source']='Both'
            entries[device_key]['backed_up_utc']=stamp
            entries[device_key].update(save_time_utc=stamp,save_time_kind='delta_upload')
        else:entries[phone_key]=descriptor('Delta',phone_key,stamp,save_time=stamp,time_kind='delta_upload')
    for raw in [device_raw,phone_raw]:
        if raw is None:continue
        key=hashlib.sha256(raw).hexdigest();path=root/'versions'/(key+'.sav')
        if path.exists():
            if path.is_symlink() or path.read_bytes()!=raw:raise RuntimeError('Canonical saved copy differs')
        else:delta.atomic(path,raw)
    selected=result['selected_sha256']
    if selected and selected not in entries:
        old=[item for item in previous.get('saves',[]) if item.get('save_sha256')==selected]
        if len(old)!=1:raise ValueError('Previous verified selection is unavailable')
        entries={selected:old[0]}
    result['saves']=list(entries.values())
    result['delta_identifier']=exporter.DELTA_ID
    result['rom_sha1']=exporter.ROM_SHA1
    result['device_commit']=device_metadata['source_commit']
    core={k:v for k,v in previous.items() if k not in ['updated_utc','decision_version']}
    if result!=core:
        result['updated_utc']=datetime.now(timezone.utc).isoformat()
        result['decision_version']=previous.get('decision_version',0)+1
        delta.atomic(root/'latest.json',result)
    else:result=previous
    return result


def payload(cache,resolution,native_commit):
    import base64
    root=Path(cache)/'handoff-state'/exporter.ROM_SHA1
    result={k:resolution[k] for k in ['rom_sha256','state','selected_sha256']}
    result['format']=2
    result['saves']=[]
    summary=''
    for entry in resolution['saves']:
        key=entry['save_sha256'];raw=(root/'versions'/(key+'.sav')).read_bytes()
        if len(raw)!=131072 or hashlib.sha256(raw).hexdigest()!=key:raise ValueError('Selected archive did not verify')
        item=dict(entry,save_base64=base64.b64encode(raw).decode())
        progress=save_progress.read_progress(raw)
        if progress:item['game_progress']=progress
        if key==resolution['selected_sha256']:summary=save_progress.public_summary(entry,progress)
        item.setdefault('source_commit',native_commit)
        result['saves'].append(item)
    warnings=resolution.get('notice','')
    if len(summary)+(len(warnings)+2 if warnings else 0)>1000:summary=''
    if summary:
        # Existing bookmarked pages already display notice. They receive useful
        # save details immediately, even before their cached UI code reloads.
        result['save_summary_text']=summary
        result['notice']='\n\n'.join(part for part in [warnings,summary] if part)
    elif warnings:result['notice']=warnings
    return result
