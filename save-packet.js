// Native WebCrypto only. This module never sends or stores the bookmark key.
export const ROM_SHA256 = '7aa25bbf568f7cfcf6ee1cf2e9e6ff637350b3d0705c2375cabb6baa7d9739f7';
export const ROUTE8_SHA256 = '42931df017cc08d3369441b195ad55e2227d87e995f164d67d7d3cdf170ce77f';
export const SAVE_BYTES = 131072;
export const MAX_PACKET_BYTES = 768 * 1024;
export const MAX_PLAINTEXT_BYTES = 512 * 1024;
export const MAX_STATUS_BYTES = 4096;
export const DOWNLOAD_NAME = 'Unbound - Latest.sav';
const HEX256 = /^[a-f0-9]{64}$/;
const COMMIT = /^[a-f0-9]{40}$/;
const BASE64 = /^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/;
const SOURCES = new Set(['Delta', 'Anbernic', 'Both']);
const STATES = new Set(['agreed', 'phone-ahead', 'handheld-ahead', 'conflict', 'waiting-phone']);

export class SaveVerificationError extends Error {}

function reject(message) {
  throw new SaveVerificationError(message);
}

function object(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function base64Bytes(value, limit) {
  if (typeof value !== 'string' || !value || value.length > Math.ceil(limit / 3) * 4 || !BASE64.test(value)) {
    reject('Invalid encoded file.');
  }
  let binary;
  try { binary = atob(value); } catch { reject('Invalid encoded file.'); }
  if (binary.length > limit || btoa(binary) !== value) reject('Invalid encoded file.');
  return Uint8Array.from(binary, c => c.charCodeAt(0));
}

export function parseBookmarkKey(fragment) {
  const raw = String(fragment).replace(/^#/, '');
  // A single, named fragment keeps accidental query-string or extra data out.
  const match = /^key=([A-Za-z0-9_-]{43})$/.exec(raw);
  if (!match) reject('Open your complete private bookmark to unlock the backup.');
  const normalized = match[1].replace(/-/g, '+').replace(/_/g, '/') + '=';
  const key = base64Bytes(normalized, 32);
  if (key.length !== 32) reject('Open your complete private bookmark to unlock the backup.');
  return key;
}

export function validatePacket(packet) {
  if (!object(packet) || packet.format !== 1 || packet.cipher !== 'AES-256-GCM') reject('Unsupported backup packet.');
  const iv = base64Bytes(packet.iv, 12);
  const ciphertext = base64Bytes(packet.ciphertext, MAX_PLAINTEXT_BYTES + 16);
  if (iv.length !== 12 || ciphertext.length < 17) reject('Invalid backup packet.');
  return { iv, ciphertext };
}

function validUtc(value) {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+]00:00)$/.test(value)) return false;
  const date = new Date(value);
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 19) === value.slice(0, 19);
}

export function readGameProgress(save, sha256='') {
  if (!(save instanceof Uint8Array) || save.length!==SAVE_BYTES) return null;
  const view=new DataView(save.buffer,save.byteOffset,save.byteLength),candidates=[];
  const locations={'3:78':'Blizzard City','3:84':'Fallshore City'};
  const sum=(offset,length)=>{let total=0;for(let i=0;i<length;i+=4)total=(total+view.getUint32(offset+i,true))>>>0;
    return ((total&65535)+(total>>>16))&65535;};
  for(const bank of [0,14*4096]){
    const sectors=new Map(),counts=new Set();let valid=true;
    for(let i=0;i<14;i++){
      const at=bank+i*4096,id=view.getUint16(at+4084,true),magic=view.getUint32(at+4088,true);
      if(magic!==0x01121999||id>=14||sectors.has(id)){valid=false;break;}
      sectors.set(id,at);counts.add(view.getUint32(at+4092,true));
    }
    if(!valid||counts.size!==1||sectors.size!==14)continue;
    const player=sectors.get(0),position=sectors.get(1);
    if(sum(player,0xf24)!==view.getUint16(player+4086,true)||sum(position,0xff4)!==view.getUint16(position+4086,true))continue;
    let trainer='',nameValid=true;
    for(const c of save.subarray(player,player+8)){
      if(c===255)break;
      if(c>=0xbb&&c<=0xd4)trainer+=String.fromCharCode(65+c-0xbb);
      else if(c>=0xd5&&c<=0xee)trainer+=String.fromCharCode(97+c-0xd5);
      else if(c>=0xa1&&c<=0xaa)trainer+=String.fromCharCode(48+c-0xa1);
      else if(c===0)trainer+=' ';else{nameValid=false;break;}
    }
    trainer=trainer.trim();
    const hours=view.getUint16(player+14,true),minutes=save[player+16];
    if(!nameValid||!trainer||hours>9999||minutes>=60||save[player+17]>=60)continue;
    const mapGroup=save[position+4],mapNumber=save[position+5];
    const result={trainer,hours,minutes,playTime:hours+':'+String(minutes).padStart(2,'0'),
      mapGroup,mapNumber,location:locations[mapGroup+':'+mapNumber]||null};
    if(sha256===ROUTE8_SHA256){result.location='Route 8';result.badges=3;}
    candidates.push({counter:[...counts][0],result});
  }
  if(!candidates.length)return null;
  let selected=candidates[0];
  for(const candidate of candidates.slice(1)){
    const difference=(candidate.counter-selected.counter)>>>0;
    if(difference>0&&difference<0x80000000)selected=candidate;
  }
  return selected.result;
}

async function verifyEntry(record, cryptoProvider) {
  if (!object(record) || !SOURCES.has(record.source) || record.rom_sha256 !== ROM_SHA256 ||
      record.bytes !== SAVE_BYTES || typeof record.save_sha256 !== 'string' || !HEX256.test(record.save_sha256) ||
      typeof record.source_commit !== 'string' || !COMMIT.test(record.source_commit) || !validUtc(record.backed_up_utc)) {
    reject('This is not a verified Unbound backup.');
  }
  if (record.description !== undefined && (typeof record.description !== 'string' || record.description.length > 240)) {
    reject('Invalid backup description.');
  }
  if ((record.save_time_utc !== undefined || record.save_time_kind !== undefined) &&
      (!validUtc(record.save_time_utc) || !['file_updated','delta_upload'].includes(record.save_time_kind))) {
    reject('Invalid recorded save time.');
  }
  const save = base64Bytes(record.save_base64, SAVE_BYTES);
  if (save.byteLength !== SAVE_BYTES) reject('Unexpected save size.');
  const actual = Array.from(new Uint8Array(await cryptoProvider.subtle.digest('SHA-256', save)), b => b.toString(16).padStart(2, '0')).join('');
  if (actual !== record.save_sha256) reject('The save contents did not verify.');
  const gameProgress=readGameProgress(save,actual);
  return {
    save, sha256: actual, source: record.source, sourceCommit: record.source_commit,
    backedUpUtc: record.backed_up_utc,
    saveTimeUtc: record.save_time_utc || null, saveTimeKind: record.save_time_kind || null,
    confirmations: [{ source: record.source, backedUpUtc: record.backed_up_utc }],
    gameProgress,
    description: gameProgress ? (gameProgress.location||'Location not recorded')+' · '+gameProgress.playTime+' played' :
      actual === ROUTE8_SHA256 ? 'Carter · 18:00 played · Route 8 · 3 badges' : 'Verified Unbound save'
  };
}

export function describeSaveTime(entry, now = Date.now()) {
  const value = entry.saveTimeUtc || entry.backedUpUtc;
  const label = entry.saveTimeKind === 'file_updated' ? 'Last save file update' :
    entry.saveTimeKind === 'delta_upload' ? 'Last save uploaded from Delta' : 'Save backed up';
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return 'Recorded save time unavailable';
  const formatted = new Intl.DateTimeFormat(undefined, {year:'numeric',month:'short',day:'numeric',
    hour:'numeric',minute:'2-digit',timeZoneName:'short'}).format(date);
  const seconds = Math.max(0, Math.round((now - date.getTime()) / 1000));
  const [amount, unit] = seconds >= 86400 ? [Math.floor(seconds/86400),'day'] :
    seconds >= 3600 ? [Math.floor(seconds/3600),'hour'] : [Math.floor(seconds/60),'minute'];
  const age = seconds < 60 ? 'just now' : new Intl.RelativeTimeFormat(undefined,{numeric:'auto'}).format(-amount,unit);
  return label + ': ' + formatted + ' · ' + age;
}

async function verifyPayload(record, cryptoProvider) {
  if (!object(record) || record.rom_sha256 !== ROM_SHA256) reject('This is not a verified Unbound backup.');
  if (record.format === 1) {
    const selected = await verifyEntry({ ...record, source: 'Anbernic' }, cryptoProvider);
    if (!selected.gameProgress && selected.sha256 !== ROUTE8_SHA256) selected.description = 'Latest verified Anbernic save';
    return { ...selected, format: 1, state: 'handheld-ahead', selectedSha256: selected.sha256,
      selected, saves: [selected], notice: '' };
  }
  if (record.format !== 2 || !STATES.has(record.state) || !Array.isArray(record.saves) ||
      record.saves.length < 1 || record.saves.length > 2 ||
      (record.notice !== undefined && (typeof record.notice !== 'string' || record.notice.length > 1000))) {
    reject('Invalid save selection.');
  }
  const unique = new Map();
  for (const item of record.saves) {
    const entry = await verifyEntry(item, cryptoProvider);
    const previous = unique.get(entry.sha256);
    if (previous) {
      if (previous.source !== entry.source) previous.source = 'Both';
      previous.confirmations.push(...entry.confirmations);
    } else unique.set(entry.sha256, entry);
  }
  const saves = [...unique.values()];
  let selected = null;
  if (record.state === 'conflict') {
    if (record.selected_sha256 !== null || saves.length !== 2 ||
        new Set(saves.map(s => s.source)).size !== 2 || saves.some(s => s.source === 'Both')) {
      reject('Conflicting saves require two explicit choices.');
    }
  } else {
    if (typeof record.selected_sha256 !== 'string' || !HEX256.test(record.selected_sha256) ||
        !(selected = unique.get(record.selected_sha256))) reject('Invalid save selection.');
    if ((record.state === 'agreed' && (saves.length !== 1 || selected.source !== 'Both')) ||
        (record.state === 'phone-ahead' && selected.source !== 'Delta') ||
        (record.state === 'handheld-ahead' && selected.source !== 'Anbernic')) reject('Save source and selection state differ.');
  }
  let warning=record.notice||'';
  const summary=record.save_summary_text;
  if(typeof summary==='string'&&summary.length<=600){
    if(warning===summary)warning='';
    else if(warning.endsWith('\n\n'+summary))warning=warning.slice(0,-summary.length-2);
  }
  return { ...(selected || {}), format: 2, state: record.state, selectedSha256: record.selected_sha256,
    selected, saves, notice: warning };
}

export async function decryptSave(packet, key, cryptoProvider = globalThis.crypto) {
  if (!cryptoProvider?.subtle || !(key instanceof Uint8Array) || key.length !== 32) reject('Secure browser decryption is unavailable.');
  const { iv, ciphertext } = validatePacket(packet);
  const rawKey = new Uint8Array(key);
  let cryptoKey;
  try {
    cryptoKey = await cryptoProvider.subtle.importKey('raw', rawKey, 'AES-GCM', false, ['decrypt']);
  } finally {
    rawKey.fill(0);
  }
  let plaintext;
  try {
    plaintext = await cryptoProvider.subtle.decrypt({ name: 'AES-GCM', iv, tagLength: 128 }, cryptoKey, ciphertext);
  } catch {
    reject('This backup could not be unlocked and verified. Open your complete private bookmark and refresh.');
  }
  if (plaintext.byteLength > MAX_PLAINTEXT_BYTES) reject('Unexpected backup size.');
  let record;
  try { record = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(plaintext)); }
  catch { reject('Invalid backup contents.'); }
  return verifyPayload(record, cryptoProvider);
}

export function checkFreshness(status, packet, now = Date.now()) {
  if (!object(status) || status.format !== 1 || !validUtc(status.checked_utc) ||
      !Number.isSafeInteger(status.decision_version) || status.decision_version < 0 ||
      typeof status.packet_iv !== 'string' || !/^[A-Za-z0-9+/]{16}$/.test(status.packet_iv) ||
      status.packet_iv !== packet?.iv || !Number.isFinite(now)) return { fresh: false };
  const age = now - Date.parse(status.checked_utc);
  return { fresh: age >= -2 * 60 * 1000 && age <= 20 * 60 * 1000, checkedUtc: status.checked_utc };
}

export function readStatus(response) {
  return readPacket(response, MAX_STATUS_BYTES);
}

export async function readPacket(response, maxBytes = MAX_PACKET_BYTES) {
  if (!response.ok) throw new Error(response.status === 404 ? 'No cloud backup is published yet. Try again after the next handheld backup.' : 'The cloud backup is unavailable. Please refresh in a moment.');
  const stated = response.headers.get('content-length');
  if (stated !== null && (!/^\d+$/.test(stated) || Number(stated) > maxBytes)) reject('Unexpected backup packet size.');
  const reader = response.body?.getReader();
  let data;
  if (reader) {
    const chunks = [];
    let length = 0;
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        length += value.byteLength;
        if (length > maxBytes) { await reader.cancel(); reject('Unexpected backup packet size.'); }
        chunks.push(value);
      }
    } finally { reader.releaseLock(); }
    data = new Uint8Array(length);
    let offset = 0;
    for (const part of chunks) { data.set(part, offset); offset += part.byteLength; }
  } else {
    data = new Uint8Array(await response.arrayBuffer());
    if (data.byteLength > maxBytes) reject('Unexpected backup packet size.');
  }
  try { return JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(data)); }
  catch { reject('Invalid cloud backup packet.'); }
}
