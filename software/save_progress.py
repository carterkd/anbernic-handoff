"""Read ordinary Unbound 2.1.1.1 save metadata without changing any saved bytes.

Only trainer/clock/map identifiers and file-format checksums are read. Creature
records and protected ROM tables are not decoded. Location labels below come
from normal in-game screen observations; unknown locations stay unavailable.
"""
import struct
from datetime import datetime
from zoneinfo import ZoneInfo

MAGIC=0x01121999
LOCATIONS={(3,78):'Blizzard City',(3,84):'Fallshore City'}

def checksum(data,length):
    total=sum(struct.unpack_from('<'+str(length//4)+'I',data))&0xffffffff
    return ((total&0xffff)+(total>>16))&0xffff

def trainer_name(data):
    chars=[]
    for value in data[:8]:
        if value==255:break
        if 0xbb<=value<=0xd4:chars.append(chr(65+value-0xbb))
        elif 0xd5<=value<=0xee:chars.append(chr(97+value-0xd5))
        elif 0xa1<=value<=0xaa:chars.append(chr(48+value-0xa1))
        elif value==0:chars.append(' ')
        else:return None
    return ''.join(chars).strip() or None

def read_progress(raw):
    if len(raw)!=131072:return None
    candidates=[]
    for bank in [0,14*4096]:
        sectors={};counts=set();valid=True
        for index in range(14):
            sector=raw[bank+index*4096:bank+(index+1)*4096]
            identity,stored,magic,count=struct.unpack_from('<HHII',sector,4084)
            if magic!=MAGIC or identity>=14 or identity in sectors:
                valid=False;break
            sectors[identity]=(sector,stored);counts.add(count)
        if not valid or len(counts)!=1 or len(sectors)!=14:continue
        player,player_checksum=sectors[0];position,position_checksum=sectors[1]
        if checksum(player,0xf24)!=player_checksum or checksum(position,0xff4)!=position_checksum:continue
        name=trainer_name(player);hours=struct.unpack_from('<H',player,14)[0];minutes=player[16]
        if not name or hours>9999 or minutes>=60 or player[17]>=60:continue
        group,number=position[4:6]
        result={'trainer':name,'hours':hours,'minutes':minutes,
                'play_time':str(hours)+':'+str(minutes).zfill(2),
                'map_group':group,'map_number':number,
                'location':LOCATIONS.get((group,number))}
        candidates.append((next(iter(counts)),result))
    if not candidates:return None
    selected=candidates[0]
    for candidate in candidates[1:]:
        difference=(candidate[0]-selected[0])&0xffffffff
        if 0<difference<0x80000000:selected=candidate
    return selected[1]

def public_summary(entry,progress):
    parts=[]
    if progress:
        parts.append((progress.get('location') or 'Location not yet recorded')+' · '+progress['play_time']+' played')
    stamp=entry.get('save_time_utc') or entry.get('backed_up_utc')
    if stamp:
        try:
            value=datetime.fromisoformat(stamp.replace('Z','+00:00'))
            if value.tzinfo:
                text=value.astimezone(ZoneInfo('America/New_York')).strftime('%b %d, %Y at %I:%M %p %Z')
                label={'delta_upload':'Last save uploaded from Delta','file_updated':'Last save file update'}.get(entry.get('save_time_kind'),'Save backed up')
                parts.append(label+': '+text)
        except (ValueError,TypeError,OverflowError):pass
    return '. '.join(parts)+('.' if parts else '')
