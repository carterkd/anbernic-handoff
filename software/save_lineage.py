"""Prove one-step continuation by exact equality of complete stored save banks.

Bank contents remain opaque. This reads ordinary file headers/checksums and
compares every stored byte, without decoding protected game records.
"""
import hashlib
import struct
from save_progress import checksum

SECTOR=4096
BANK=14*SECTOR


def banks(raw):
    if len(raw)!=131072:return None
    found=[]
    for start in [0,BANK]:
        sectors={};counters=set()
        for index in range(14):
            sector=raw[start+index*SECTOR:start+(index+1)*SECTOR]
            identity,stored,magic,counter=struct.unpack_from('<HHII',sector,4084)
            if identity>=14 or identity in sectors or magic!=0x01121999:return None
            sectors[identity]=sector;counters.add(counter)
        if len(counters)!=1:return None
        for identity,length in [(0,0xf24),(1,0xff4)]:
            sector=sectors[identity]
            if checksum(sector,length)!=struct.unpack_from('<H',sector,4086)[0]:return None
        found.append({'counter':next(iter(counters)),
                      'sha256':hashlib.sha256(b''.join(sectors[i] for i in range(14))).hexdigest()})
    difference=(found[0]['counter']-found[1]['counter'])&0xffffffff
    if difference==1:return found[0],found[1]
    if difference==0xffffffff:return found[1],found[0]
    return None


def continuation(ancestor,descendant):
    """Return evidence only when the descendant retains the exact current parent."""
    before=banks(ancestor);after=banks(descendant)
    if not before or not after or ancestor[2*BANK:]!=descendant[2*BANK:]:return None
    current,_=before;newest,previous=after
    if current!=previous or ((newest['counter']-current['counter'])&0xffffffff)!=1:return None
    return {'format':1,'proof':'exact_previous_complete_save_bank',
            'ancestor_sha256':hashlib.sha256(ancestor).hexdigest(),
            'descendant_sha256':hashlib.sha256(descendant).hexdigest(),
            'ancestor_save_counter':current['counter'],'descendant_save_counter':newest['counter'],
            'shared_bank_sha256':current['sha256'],'auxiliary_region_unchanged':True}
