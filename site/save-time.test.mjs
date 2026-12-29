import test from 'node:test';
import assert from 'node:assert/strict';
import {describeSaveTime} from './save-packet.js';

test('file timestamp is independent of a later cloud backup',()=>{
 const text=describeSaveTime({saveTimeUtc:'2026-12-28T12:00:00Z',saveTimeKind:'file_updated',backedUpUtc:'2026-12-29T12:00:00Z'},Date.parse('2026-12-29T12:00:00Z'));
 assert.match(text,/^Save file updated:/);assert.match(text,/yesterday|1 day ago/);
});
test('phone timestamp is labeled as Delta upload',()=>{
 assert.match(describeSaveTime({saveTimeUtc:'2026-12-28T12:00:00Z',saveTimeKind:'delta_upload'}),/^Delta upload:/);
});
test('older manifests honestly fall back to backup time',()=>{
 assert.match(describeSaveTime({backedUpUtc:'2026-12-28T12:00:00Z'}),/^Save backup captured:/);
 assert.equal(describeSaveTime({}),'Recorded save time unavailable');
});
