"""Conservative cross-device continuation decisions, independent of clocks."""
import re

HEX=re.compile(r'^[0-9a-f]{64}$')
INITIAL='e9a32184590ecead3c3e3541ebe09d0a3589a095bb331a8a1334ba2687e21871'
ROM='7aa25bbf568f7cfcf6ee1cf2e9e6ff637350b3d0705c2375cabb6baa7d9739f7'


def resolve(previous,handheld,phone=None,acknowledged=None,phone_pending=False,*,verified_parent=None):
    """Only choose one side automatically when the other is a known ancestor."""
    for key in [handheld,phone,acknowledged,verified_parent]:
        if key is not None and not HEX.fullmatch(key):raise ValueError('Invalid save identity')
    if verified_parent is not None and (phone is None or verified_parent not in {handheld,phone}):
        raise ValueError('The verified parent must be one of the two saved versions')
    if previous and (previous.get('format')!=1 or previous.get('rom_sha256')!=ROM):
        raise ValueError('The saved handoff state belongs to another game')
    base=previous.get('base_sha256',INITIAL)
    history=list(previous.get('agreed_history',[INITIAL]))
    if not HEX.fullmatch(base) or len(history)>4096 or any(not HEX.fullmatch(x) for x in history):
        raise ValueError('Invalid handoff agreement history')
    for key in [INITIAL,base]:
        if key not in history:history.append(key)
    if acknowledged and (acknowledged==base or acknowledged not in history):
        base=acknowledged
        if base not in history:history.append(base)
    retired=set(history)-{base}
    selected=None
    selected_source=None
    notice=None
    if handheld==phone and handheld in retired:
        # A delayed sync must not undo a later agreement on BOTH devices.
        selected=previous.get('selected_sha256',base)
        selected_source=previous.get('selected_source','Both')
        action='replay-blocked'
        notice='An older copy resurfaced. Showing the last confirmed progress.'
    elif handheld==phone:
        action='agreed';selected=handheld;selected_source='Both';base=handheld
        if base not in history:history.append(base)
    elif phone is None:
        if handheld in retired and previous.get('selected_sha256'):
            action='replay-blocked';selected=previous['selected_sha256'];selected_source=previous.get('selected_source','Both')
        else:
            action='handheld-ahead';selected=handheld;selected_source='Anbernic'
        notice='Delta’s latest published save is temporarily unavailable. Showing confirmed Anbernic progress.'
    elif phone==base or phone in retired:
        action='handheld-ahead';selected=handheld;selected_source='Anbernic'
    elif handheld==base or handheld in retired:
        action='phone-ahead';selected=phone;selected_source='Delta'
    elif verified_parent==handheld:
        action='phone-ahead';selected=phone;selected_source='Delta'
    elif verified_parent==phone:
        action='handheld-ahead';selected=handheld;selected_source='Anbernic'
    else:
        action='conflict'
        notice='Both devices have separate progress. Both saves are preserved; choose which to download.'
    state='waiting-phone' if (phone_pending or phone is None or action=='replay-blocked') and action!='conflict' else action
    if phone_pending and action!='conflict':
        notice='Delta has an unfinished upload. Showing the latest fully verified progress.'
    allowed=sorted(set(history+[handheld])) if selected and action!='conflict' else []
    result={'format':1,'rom_sha256':ROM,'base_sha256':base,'agreed_history':history,
            'handheld_sha256':handheld,'phone_sha256':phone,'selected_sha256':selected,
            'selected_source':selected_source,'action':action,'state':state,
            'phone_pending':phone_pending,'allowed_local_sha256':allowed}
    if notice:result['notice']=notice
    return result
