import test from 'node:test';
import assert from 'node:assert/strict';
import {readGameProgress} from './save-packet.js';

function fixture({hours=3,number=84,counter=12,other=11}={}){
 const raw=new Uint8Array(131072),v=new DataView(raw.buffer);
 for(const [bank,n,h] of [[0,counter,hours],[14,other,1]]){
  for(let id=0;id<14;id++){
   const at=(bank+(id+n)%14)*4096;
   if(id===0){raw.set([0xce,0xbf,0xcd,0xce,255,255,255,255],at);v.setUint16(at+14,h,true);raw[at+16]=27;raw[at+17]=10;}
   if(id===1){raw[at+4]=3;raw[at+5]=number;}
   const len=id===0?0xf24:0xff4;let sum=0;
   for(let i=0;i<len;i+=4)sum=(sum+v.getUint32(at+i,true))>>>0;
   v.setUint16(at+4084,id,true);v.setUint16(at+4086,((sum&65535)+(sum>>>16))&65535,true);
   v.setUint32(at+4088,0x01121999,true);v.setUint32(at+4092,n,true);
  }
 }
 return raw;
}
test('reads validated metadata from the newest bank without editing the save',()=>{
 const raw=fixture(),before=new Uint8Array(raw),p=readGameProgress(raw);
 assert.equal(p.location,'Fallshore City');assert.equal(p.playTime,'3:27');assert.equal(p.trainer,'TEST');
 assert.deepEqual(raw,before);
});
test('corrupt metadata falls back and unknown formats never claim a location',()=>{
 const raw=fixture();raw[(12%14)*4096+14]=7;
 assert.equal(readGameProgress(raw).hours,1);
 assert.equal(readGameProgress(new Uint8Array(131072)),null);
 assert.equal(readGameProgress(fixture({number:250})).location,null);
});
test('supports rollover and invalidates an interrupted bank',()=>{
 assert.equal(readGameProgress(fixture({counter:0,other:0xffffffff})).hours,3);
 const raw=fixture();raw[4092]^=1;raw[14*4096+4092]^=1;
 assert.equal(readGameProgress(raw),null);
});
