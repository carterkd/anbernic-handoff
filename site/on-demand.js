export const CHECK_BASE = 'https://anbernic-free-app-timer.carterkentdavis.workers.dev';
const encoder=new TextEncoder();
const PHASES=new Set(['queued','preparing','comparing','publishing']);

export async function deriveTriggerToken(key) {
  if(!(key instanceof Uint8Array)||key.byteLength!==32)throw new Error('Invalid bookmark key');
  const material=await crypto.subtle.importKey('raw',key,'HKDF',false,['deriveBits']);
  const bytes=new Uint8Array(await crypto.subtle.deriveBits({name:'HKDF',hash:'SHA-256',
    salt:new Uint8Array(32),info:encoder.encode('anbernic-on-demand-check/v1')},material,256));
  try{return btoa(String.fromCharCode(...bytes)).replaceAll('+','-').replaceAll('/','_').replace(/=+$/,'');}
  finally{bytes.fill(0);}
}

async function readReply(response){
  if(!response.ok)throw new Error('Live cloud check unavailable');
  const reader=response.body?.getReader();if(!reader)throw new Error('Live cloud check unavailable');
  let size=0;const chunks=[];
  try{for(;;){const {done,value}=await reader.read();if(done)break;size+=value.byteLength;
    if(size>4096){await reader.cancel();throw new Error('Invalid live check response');}chunks.push(value);}}
  finally{reader.releaseLock();}
  const bytes=new Uint8Array(size);let offset=0;for(const part of chunks){bytes.set(part,offset);offset+=part.byteLength;}
  return JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(bytes));
}

export async function requestCloudCheck(key,{signal,fetcher=globalThis.fetch,now=()=>Date.now(),
  sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms)),maxWait=150000,onProgress=()=>{}}={}){
  const token=await deriveTriggerToken(key),started=now();
  const options={cache:'no-store',credentials:'omit',referrerPolicy:'no-referrer',redirect:'error',mode:'cors',
    signal,headers:{Authorization:'Bearer '+token,'Content-Type':'application/json','X-Handoff-Progress':'1'}};
  onProgress('connecting');
  // A lost acknowledgement is never retried automatically: the check may already exist.
  const accepted=await readReply(await fetcher(CHECK_BASE+'/v1/check',{...options,method:'POST',body:'{}'}));
  if(accepted.format!==1||!/^[0-9a-f]{32}$/.test(accepted.check_id??'')
    ||!Number.isSafeInteger(accepted.run_id)||accepted.run_id<=0)throw new Error('Invalid live check response');
  onProgress('queued');
  const url=CHECK_BASE+'/v1/check/'+accepted.run_id+'/'+accepted.check_id;
  while(now()-started<Math.max(1,Math.min(150000,maxWait))){
    if(signal?.aborted)throw new Error('Live cloud check interrupted');
    await sleep(2000);
    if(signal?.aborted)throw new Error('Live cloud check interrupted');
    const result=await readReply(await fetcher(url,{...options,method:'GET'}));
    if(result.format!==1||result.run_id!==accepted.run_id||result.check_id!==accepted.check_id)throw new Error('Invalid live check identity');
    if(result.state==='ready'){
      if(!Number.isFinite(Date.parse(result.checked_utc))||!Number.isSafeInteger(result.decision_version)
        ||result.decision_version<1||!/^[A-Za-z0-9+/]{16}$/.test(result.packet_iv??''))throw new Error('Invalid live check result');
      onProgress('verifying');return result;
    }
    if(result.state!=='checking')throw new Error('Live cloud check did not complete');
    if(result.phase!==undefined&&!PHASES.has(result.phase))throw new Error('Invalid live check progress');
    onProgress(result.phase??'preparing');
  }
  throw new Error('Live cloud check timed out');
}

export function publicationMatchesCheck(status,receipt){
  return Boolean(receipt&&status&&Number.isFinite(Date.parse(status.checked_utc))
    &&Date.parse(status.checked_utc)>=Date.parse(receipt.checked_utc)
    &&Number.isSafeInteger(status.decision_version)&&status.decision_version>=receipt.decision_version);
}
