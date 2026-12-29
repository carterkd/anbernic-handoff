// Native WebCrypto only. This module never sends or stores the bookmark key.
export const ROM_SHA256 = '7aa25bbf568f7cfcf6ee1cf2e9e6ff637350b3d0705c2375cabb6baa7d9739f7';
export const ROUTE8_SHA256 = '42931df017cc08d3369441b195ad55e2227d87e995f164d67d7d3cdf170ce77f';
export const SAVE_BYTES = 131072;
export const MAX_PACKET_BYTES = 384 * 1024;
export const DOWNLOAD_NAME = 'Unbound - Anbernic.sav';
const HEX256 = /^[a-f0-9]{64}$/;
const COMMIT = /^[a-f0-9]{40}$/;
const BASE64 = /^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/;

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
  const ciphertext = base64Bytes(packet.ciphertext, 256 * 1024 + 16);
  if (iv.length !== 12 || ciphertext.length < 17) reject('Invalid backup packet.');
  return { iv, ciphertext };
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
  if (plaintext.byteLength > 256 * 1024) reject('Unexpected backup size.');
  let record;
  try { record = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(plaintext)); }
  catch { reject('Invalid backup contents.'); }
  if (!object(record) || record.format !== 1 || record.rom_sha256 !== ROM_SHA256 ||
      record.bytes !== SAVE_BYTES || !HEX256.test(record.save_sha256 || '') ||
      !COMMIT.test(record.source_commit || '') || typeof record.backed_up_utc !== 'string' ||
      !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+]00:00)$/.test(record.backed_up_utc) ||
      !Number.isFinite(Date.parse(record.backed_up_utc))) reject('This is not a verified Unbound backup.');
  if (record.description !== undefined && (typeof record.description !== 'string' || record.description.length > 240)) {
    reject('Invalid backup description.');
  }
  const save = base64Bytes(record.save_base64, SAVE_BYTES);
  if (save.byteLength !== SAVE_BYTES) reject('Unexpected save size.');
  const actual = Array.from(new Uint8Array(await cryptoProvider.subtle.digest('SHA-256', save)), b => b.toString(16).padStart(2, '0')).join('');
  if (actual !== record.save_sha256) reject('The save contents did not verify.');
  return {
    save,
    sha256: actual,
    sourceCommit: record.source_commit,
    backedUpUtc: record.backed_up_utc,
    description: actual === ROUTE8_SHA256 ? 'Carter · 18:00 played · Route 8 · 3 badges' : 'Latest verified Anbernic save'
  };
}

export async function readPacket(response) {
  if (!response.ok) throw new Error(response.status === 404 ? 'No cloud backup is published yet. Try again after the next handheld backup.' : 'The cloud backup is unavailable. Please refresh in a moment.');
  const stated = response.headers.get('content-length');
  if (stated !== null && (!/^\d+$/.test(stated) || Number(stated) > MAX_PACKET_BYTES)) reject('Unexpected backup packet size.');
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
        if (length > MAX_PACKET_BYTES) { await reader.cancel(); reject('Unexpected backup packet size.'); }
        chunks.push(value);
      }
    } finally { reader.releaseLock(); }
    data = new Uint8Array(length);
    let offset = 0;
    for (const part of chunks) { data.set(part, offset); offset += part.byteLength; }
  } else {
    data = new Uint8Array(await response.arrayBuffer());
    if (data.byteLength > MAX_PACKET_BYTES) reject('Unexpected backup packet size.');
  }
  try { return JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(data)); }
  catch { reject('Invalid cloud backup packet.'); }
}
