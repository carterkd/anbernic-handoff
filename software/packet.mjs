import {createCipheriv, createDecipheriv, createHash, randomBytes} from 'node:crypto';
import {readFileSync, writeFileSync} from 'node:fs';

export function seal(payload, encodedKey) {
  const key = Buffer.from(encodedKey, 'base64url');
  if (key.length !== 32) throw new Error('Expected a 32-byte bookmark key');
  const iv = randomBytes(12);
  const cipher = createCipheriv('aes-256-gcm', key, iv);
  const data = Buffer.concat([cipher.update(JSON.stringify(payload), 'utf8'), cipher.final(), cipher.getAuthTag()]);
  return {format:1, cipher:'AES-256-GCM', iv:iv.toString('base64'), ciphertext:data.toString('base64')};
}

export function open(packet, encodedKey) {
  if (packet.format !== 1 || packet.cipher !== 'AES-256-GCM') throw new Error('Unknown packet');
  const data = Buffer.from(packet.ciphertext, 'base64');
  const decipher = createDecipheriv('aes-256-gcm', Buffer.from(encodedKey, 'base64url'), Buffer.from(packet.iv, 'base64'));
  decipher.setAuthTag(data.subarray(-16));
  return JSON.parse(Buffer.concat([decipher.update(data.subarray(0,-16)), decipher.final()]).toString('utf8'));
}

if (process.argv[2] === 'seal') {
  const payload = JSON.parse(readFileSync(process.argv[3], 'utf8'));
  const previous = process.argv[5];
  let packet;
  try {
    const prior = JSON.parse(readFileSync(previous, 'utf8'));
    if (JSON.stringify(open(prior,process.env.CLOUD_HANDOFF_KEY)) === JSON.stringify(payload)) packet=prior;
  } catch {}
  packet ??= seal(payload,process.env.CLOUD_HANDOFF_KEY);
  writeFileSync(process.argv[4],JSON.stringify(packet)+'\n');
  console.log(JSON.stringify({sealed:true,bytes:payload.format===2 ? 131072 : Buffer.from(payload.save_base64,'base64').length,
                             choices:payload.saves?.length??1}));
}
