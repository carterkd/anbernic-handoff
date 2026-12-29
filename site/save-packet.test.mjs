import test from 'node:test';
import assert from 'node:assert/strict';
import { createCipheriv, createHash, randomBytes, webcrypto } from 'node:crypto';
import {
  ROM_SHA256, SAVE_BYTES, MAX_PACKET_BYTES, decryptSave, parseBookmarkKey, readPacket, readStatus, checkFreshness
} from './save-packet.js';

export function fixture(overrides = {}, save = Buffer.alloc(SAVE_BYTES, 0x50)) {
  const key = randomBytes(32);
  const record = {
    format: 1, rom_sha256: ROM_SHA256,
    save_sha256: createHash('sha256').update(save).digest('hex'),
    save_base64: save.toString('base64'), bytes: save.length,
    source_commit: 'a'.repeat(40), backed_up_utc: '2026-12-29T02:00:00.000Z', ...overrides
  };
  const iv = randomBytes(12);
  const cipher = createCipheriv('aes-256-gcm', key, iv);
  const ciphertext = Buffer.concat([cipher.update(JSON.stringify(record), 'utf8'), cipher.final(), cipher.getAuthTag()]);
  return {
    key, save, record,
    packet: { format: 1, cipher: 'AES-256-GCM', iv: iv.toString('base64'), ciphertext: ciphertext.toString('base64') }
  };
}

function entry(source, fill, stamp = '2026-12-29T02:00:00Z') {
  const data = Buffer.alloc(SAVE_BYTES, fill);
  return { source, rom_sha256: ROM_SHA256, save_sha256: createHash('sha256').update(data).digest('hex'),
    save_base64: data.toString('base64'), bytes: SAVE_BYTES, source_commit: 'b'.repeat(40), backed_up_utc: stamp };
}

function encrypted(record) {
  const key = randomBytes(32), iv = randomBytes(12);
  const cipher = createCipheriv('aes-256-gcm', key, iv);
  return { key, packet: { format: 1, cipher: 'AES-256-GCM', iv: iv.toString('base64'),
    ciphertext: Buffer.concat([cipher.update(JSON.stringify(record)), cipher.final(), cipher.getAuthTag()]).toString('base64') } };
}

function selection(state, saves, selected = saves[0].save_sha256) {
  return { format: 2, rom_sha256: ROM_SHA256, state, selected_sha256: selected, saves };
}

test('standard Node AES-256-GCM packet decrypts byte-exactly with native WebCrypto', async () => {
  const f = fixture();
  const key = parseBookmarkKey('#key=' + f.key.toString('base64url'));
  const result = await decryptSave(f.packet, key, webcrypto);
  assert.ok(Buffer.from(result.save).equals(f.save));
  assert.equal(result.sha256, f.record.save_sha256);
  assert.equal(result.sourceCommit, f.record.source_commit);
  assert.equal(result.description, 'Latest verified Anbernic save');
  assert.ok(key.every((x, i) => x === f.key[i]), 'API leaves caller-owned key untouched');
});

test('bookmark accepts only a canonical32byte base64url fragment', () => {
  const f = fixture();
  assert.equal(parseBookmarkKey('#key=' + f.key.toString('base64url')).length, 32);
  for (const fragment of ['', '?key=private', '#key=short', '#key=' + 'A'.repeat(44), '#key=' + 'A'.repeat(42) + 'B',
    '#key=' + f.key.toString('base64url') + '&extra=1']) {
    assert.throws(() => parseBookmarkKey(fragment));
  }
});

test('wrong key and modified authenticated packet fail closed', async () => {
  const f = fixture();
  await assert.rejects(decryptSave(f.packet, randomBytes(32), webcrypto));
  const changed = Buffer.from(f.packet.ciphertext, 'base64');
  changed[changed.length - 1] ^= 1;
  await assert.rejects(decryptSave({ ...f.packet, ciphertext: changed.toString('base64') }, f.key, webcrypto));
});

test('wrong ROM, byte count, checksum, commit and timestamp are rejected', async () => {
  for (const override of [
    { format: 2 }, { rom_sha256: 'b'.repeat(64) }, { bytes: SAVE_BYTES + 1 },
    { save_sha256: 'b'.repeat(64) }, { source_commit: '../other' }, { backed_up_utc: 'yesterday' },
    { description: {} }
  ]) {
    const f = fixture(override);
    await assert.rejects(decryptSave(f.packet, f.key, webcrypto));
  }
});

test('truncated, oversized and noncanonical encoded saves are rejected', async () => {
  for (const save of [Buffer.alloc(SAVE_BYTES - 1), Buffer.alloc(SAVE_BYTES + 1)]) {
    const f = fixture({ bytes: SAVE_BYTES }, save);
    await assert.rejects(decryptSave(f.packet, f.key, webcrypto));
  }
  const f = fixture({ save_base64: 'not base64' });
  await assert.rejects(decryptSave(f.packet, f.key, webcrypto));
});

test('unsupported packet format, IV size and cipher are rejected', async () => {
  const f = fixture();
  for (const packet of [{ ...f.packet, format: 2 }, { ...f.packet, cipher: 'AES-128-GCM' },
    { ...f.packet, iv: Buffer.alloc(11).toString('base64') }, { ...f.packet, ciphertext: 'bad data' }]) {
    await assert.rejects(decryptSave(packet, f.key, webcrypto));
  }
});

test('unrecognized progress never receives Route8 description from untrusted metadata', async () => {
  const f = fixture({ description: '<img src="outside" onerror="run()">Carter18:00Route8' });
  const result = await decryptSave(f.packet, f.key, webcrypto);
  assert.equal(result.description, 'Latest verified Anbernic save');
});

test('HTTP reader parses normal packets and rejects missing, malformed and oversized packets', async () => {
  const f = fixture();
  assert.deepEqual(await readPacket(new Response(JSON.stringify(f.packet))), f.packet);
  await assert.rejects(readPacket(new Response('', { status: 404 })));
  await assert.rejects(readPacket(new Response('not json')));
  await assert.rejects(readPacket(new Response('{}', { headers: { 'content-length': String(MAX_PACKET_BYTES + 1) } })));
  await assert.rejects(readPacket(new Response('x'.repeat(MAX_PACKET_BYTES + 1))));
});

test('format2 phone-ahead and handheld-ahead follow the authenticated selection, not timestamps', async () => {
  const phone = entry('Delta', 0x44, '2020-01-01T00:00:00Z');
  const handheld = entry('Anbernic', 0x41, '2030-01-01T00:00:00Z');
  for (const [state, chosen] of [['phone-ahead', phone], ['handheld-ahead', handheld]]) {
    const f = encrypted(selection(state, [phone, handheld], chosen.save_sha256));
    const result = await decryptSave(f.packet, f.key, webcrypto);
    assert.equal(result.selected.source, chosen.source);
    assert.ok(Buffer.from(result.save).equals(Buffer.from(chosen.save_base64, 'base64')));
    assert.equal(result.saves.length, 2);
  }
});

test('format2 agreed deduplicates identical Delta and Anbernic into Both', async () => {
  for (const saves of [[entry('Both', 0x43)], [entry('Delta', 0x43), entry('Anbernic', 0x43)]]) {
    const f = encrypted(selection('agreed', saves));
    const result = await decryptSave(f.packet, f.key, webcrypto);
    assert.equal(result.saves.length, 1);
    assert.equal(result.selected.source, 'Both');
    assert.equal(result.state, 'agreed');
  }
});

test('format2 conflict has two preserved choices and no selected/default save', async () => {
  const f = encrypted(selection('conflict', [entry('Delta', 0x44), entry('Anbernic', 0x41)], null));
  const result = await decryptSave(f.packet, f.key, webcrypto);
  assert.equal(result.selected, null);
  assert.equal(result.selectedSha256, null);
  assert.equal(result.save, undefined);
  assert.deepEqual(result.saves.map(s => s.source), ['Delta', 'Anbernic']);
});

test('format2 waiting-phone keeps the last confirmed selection and plain-text notice', async () => {
  const payload = selection('waiting-phone', [entry('Anbernic', 0x41)]);
  payload.notice = '<img src="outside">Delta has an unpublished attachment.';
  const f = encrypted(payload);
  const result = await decryptSave(f.packet, f.key, webcrypto);
  assert.equal(result.selected.source, 'Anbernic');
  assert.equal(result.notice, payload.notice);
});

test('format2 rejects missing/malformed selections, incompatible sources and invalid conflicts', async () => {
  const phone = entry('Delta', 0x44), handheld = entry('Anbernic', 0x41);
  for (const payload of [
    selection('phone-ahead', [phone], null), selection('phone-ahead', [phone], 'f'.repeat(64)),
    selection('phone-ahead', [phone, handheld], handheld.save_sha256),
    selection('handheld-ahead', [phone, handheld], phone.save_sha256),
    selection('agreed', [phone]), selection('conflict', [phone, handheld], phone.save_sha256),
    selection('conflict', [phone], null), selection('conflict', [phone, { ...phone, source: 'Anbernic' }], null),
    selection('phone-ahead', [phone, handheld, entry('Both', 0x42)]),
    { ...selection('phone-ahead', [phone]), notice: {} },
    { ...selection('phone-ahead', [phone]), notice: 'x'.repeat(1001) },
    { ...selection('phone-ahead', [phone]), state: 'newest-by-time' }
  ]) {
    const f = encrypted(payload);
    await assert.rejects(decryptSave(f.packet, f.key, webcrypto));
  }
});

test('format2 validates every entry including an unselected wrong ROM/hash/date/size/source', async () => {
  const phone = entry('Delta', 0x44), handheld = entry('Anbernic', 0x41);
  for (const bad of [
    { ...handheld, rom_sha256: 'f'.repeat(64) }, { ...handheld, save_sha256: 'f'.repeat(64) },
    { ...handheld, backed_up_utc: '2026-02-31T00:00:00Z' }, { ...handheld, bytes: SAVE_BYTES + 1 },
    { ...handheld, source: 'Other' }, { ...handheld, save_base64: Buffer.alloc(SAVE_BYTES - 1).toString('base64') }
  ]) {
    const f = encrypted(selection('phone-ahead', [phone, bad]));
    await assert.rejects(decryptSave(f.packet, f.key, webcrypto));
  }
});

test('format2 still rejects wrong keys and oversized plaintext', async () => {
  const f = encrypted(selection('phone-ahead', [entry('Delta', 0x44)]));
  await assert.rejects(decryptSave(f.packet, randomBytes(32), webcrypto));
  const huge = encrypted({ ...selection('phone-ahead', [entry('Delta', 0x44)]), padding: 'x'.repeat(512 * 1024) });
  await assert.rejects(decryptSave(huge.packet, huge.key, webcrypto));
});

const healthNow = Date.parse('2026-12-29T04:00:00Z');
const healthPacket = { iv: Buffer.alloc(12, 1).toString('base64') };
function health(age = 0) {
  return { format: 1, checked_utc: new Date(healthNow - age).toISOString(), packet_iv: healthPacket.iv, decision_version: 4 };
}
test('freshness accepts a matching check up to20minutes old or2minutes future', () => {
  for (const age of [0, 20 * 60 * 1000, -2 * 60 * 1000]) {
    assert.equal(checkFreshness(health(age), healthPacket, healthNow).fresh, true);
  }
});
test('freshness rejects overdue and excessive future checks', () => {
  for (const age of [20 * 60 * 1000 + 1, -2 * 60 * 1000 - 1]) {
    assert.equal(checkFreshness(health(age), healthPacket, healthNow).fresh, false);
  }
});
test('freshness treats missing or malformed generic metadata as unavailable', () => {
  for (const data of [null, {}, { ...health(), format: 2 }, { ...health(), checked_utc: 'bad' },
    { ...health(), decision_version: -1 }, { ...health(), decision_version: '4' }]) {
    assert.equal(checkFreshness(data, healthPacket, healthNow).fresh, false);
  }
});
test('freshness rejects a status for a different encrypted packet', () => {
  assert.equal(checkFreshness({ ...health(), packet_iv: Buffer.alloc(12, 2).toString('base64') }, healthPacket, healthNow).fresh, false);
});
test('generic status JSON reads are bounded to4KiB', async () => {
  assert.deepEqual(await readStatus(new Response(JSON.stringify(health()))), health());
  await assert.rejects(readStatus(new Response('x'.repeat(4097))));
  await assert.rejects(readStatus(new Response('', { status: 404 })));
});
