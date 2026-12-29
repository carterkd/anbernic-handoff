import test from 'node:test';
import assert from 'node:assert/strict';
import {hkdfSync} from 'node:crypto';
import {CHECK_BASE,deriveTriggerToken,requestCloudCheck,publicationMatchesCheck} from './on-demand.js';
const key=Uint8Array.from({length:32},(_,i)=>i),id='1234567890abcdef1234567890abcdef';
const started={format:1,check_id:id,run_id:1234,poll_after_seconds:2};
const ready={...started,state:'ready',checked_utc:'2026-12-29T08:00:00Z',decision_version:9,packet_iv:'ABCDEFGHIJKLMNOP'};
test('browser derives a separate request capability using standard HKDF without changing bookmark bytes',async()=>{
 const before=Buffer.from(key),token=await deriveTriggerToken(key);
 const expected=Buffer.from(hkdfSync('sha256',key,new Uint8Array(32),'anbernic-on-demand-check/v1',32)).toString('base64url');
 assert.equal(token,expected);assert.equal(token.length,43);assert.deepEqual(Buffer.from(key),before);
 assert.notEqual(token,Buffer.from(key).toString('base64url'));
});
test('one POST per view, bounded GET polling, no credentials/key in URL or page-origin requests',async()=>{
 let clock=0;const calls=[];
 const result=await requestCloudCheck(key,{now:()=>clock,sleep:async n=>{clock+=n;},fetcher:async(url,options)=>{
  calls.push({url,options});assert.ok(url.startsWith(CHECK_BASE+'/v1/check'));
  assert.equal(options.credentials,'omit');assert.equal(options.redirect,'error');assert.equal(options.referrerPolicy,'no-referrer');
  assert.equal(options.headers['X-Handoff-Progress'],'1');
  assert.ok(!url.includes(Buffer.from(key).toString('base64url')));
  return new Response(JSON.stringify(calls.length===1?started:calls.length===2?{...started,state:'checking'}:ready),{status:calls.length<3?202:200});
 }});
 assert.equal(result.state,'ready');assert.deepEqual(calls.map(c=>c.options.method),['POST','GET','GET']);
 assert.equal(calls[0].options.body,'{}');
});
test('reports actual remote phases, then local verification; rejects invented phases',async()=>{
 let clock=0,count=0;const phases=[];
 const replies=[started,{...started,state:'checking',phase:'preparing'},
  {...started,state:'checking',phase:'comparing'},{...started,state:'checking',phase:'publishing'},ready];
 await requestCloudCheck(key,{now:()=>clock,sleep:async n=>{clock+=n;},onProgress:p=>phases.push(p),
  fetcher:async()=>new Response(JSON.stringify(replies[count++]))});
 assert.deepEqual(phases,['connecting','queued','preparing','comparing','publishing','verifying']);
 count=0;
 await assert.rejects(requestCloudCheck(key,{sleep:async()=>{},fetcher:async()=>new Response(JSON.stringify(
  ++count===1?started:{...started,state:'checking',phase:'untrusted-message'}))}),/progress/);
});
test('a failed initial request is never retried; wrong run/request IDs and failed checks are rejected',async()=>{
 let calls=0;
 await assert.rejects(requestCloudCheck(key,{fetcher:async()=>{calls++;throw new Error('network');},sleep:async()=>{}}));
 assert.equal(calls,1);
 for(const result of [{...ready,run_id:1235},{...ready,check_id:'f'.repeat(32)},{...ready,state:'failed'},{...ready,packet_iv:'bad'}]){
  let count=0;
  await assert.rejects(requestCloudCheck(key,{sleep:async()=>{},fetcher:async()=>new Response(JSON.stringify(++count===1?started:result))}));
  assert.equal(count,2);
 }
});
test('timeout and oversized replies cannot be a successful check',async()=>{
 let clock=0,calls=0;
 await assert.rejects(requestCloudCheck(key,{maxWait:3000,now:()=>clock,sleep:async n=>{clock+=n;},fetcher:async()=>{
  calls++;return new Response(JSON.stringify(calls===1?started:{...started,state:'checking'}));
 }}),/timed out/);
 await assert.rejects(requestCloudCheck(key,{fetcher:async()=>new Response('x'.repeat(4097))}),/Invalid live/);
});
test('an old public snapshot or missing receipt cannot be advertised as a live comparison',()=>{
 assert.equal(publicationMatchesCheck({checked_utc:'2026-12-29T07:59:59Z',decision_version:9},ready),false);
 assert.equal(publicationMatchesCheck({checked_utc:ready.checked_utc,decision_version:8},ready),false);
 assert.equal(publicationMatchesCheck({checked_utc:ready.checked_utc,decision_version:9},null),false);
 assert.equal(publicationMatchesCheck({checked_utc:ready.checked_utc,decision_version:9},ready),true);
});
