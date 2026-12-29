import { DOWNLOAD_NAME, decryptSave, parseBookmarkKey, readPacket, readStatus, checkFreshness, describeSaveTime } from './save-packet.js?v=8';
import { requestCloudCheck, publicationMatchesCheck } from './on-demand.js?v=8';

const download = document.querySelector('#download');
const refresh = document.querySelector('#refresh');
const status = document.querySelector('#status');
const progress = document.querySelector('#progress');
const source = document.querySelector('#source');
const stamp = document.querySelector('#backup-time');
// Keep older cached page shells usable while their script assets update.
const saveTime = document.querySelector('#save-time') || Object.assign(document.createElement('p'),{id:'save-time',className:'save-time'});
const saveDetails = document.querySelector('#save-details') || Object.assign(document.createElement('div'),{id:'save-details',className:'save-details',hidden:true});
const playTime = document.querySelector('#play-time') || Object.assign(document.createElement('p'),{id:'play-time',className:'play-time'});
if(!saveDetails.isConnected){
  status.after(saveDetails);
  for(const element of [progress,playTime,saveTime,source,stamp])if(element)saveDetails.append(element);
}
const notice = document.querySelector('#notice');
const freshnessNotice = document.querySelector('#freshness');
const choices = document.querySelector('#choices');
const downloaded = document.querySelector('#downloaded');
const syncPanel=document.querySelector('#sync-progress');
const syncLabel=document.querySelector('#sync-step-label');
const syncElapsed=document.querySelector('#sync-elapsed');
const syncSteps=[...document.querySelectorAll('.sync-steps li')];
const PHASE_LABELS={connecting:'Connecting to the cloud…',queued:'Waiting for your check to start…',
  preparing:'Getting the check ready…',comparing:'Comparing phone and handheld saves…',
  publishing:'Preparing the latest verified save…',verifying:'Verifying your download…'};
const PHASE_INDEX={connecting:0,queued:0,preparing:0,comparing:1,publishing:2,verifying:3};
let syncClock=null,syncStarted=0,syncIndex=0,syncPhase=null;
let verified = null;
let checking = false;
let pendingController = null;
let rerun = false;
let lastVerifiedStamp = '';
let lastFinishedAt = 0;
const objectUrls = new Map();

function beginSyncProgress(){
  clearInterval(syncClock);syncStarted=Date.now();syncIndex=0;syncPhase=null;
  syncPanel.hidden=false;syncPanel.className='sync-progress';syncPanel.setAttribute('aria-busy','true');
  const tick=()=>{const seconds=Math.floor((Date.now()-syncStarted)/1000);
    syncElapsed.textContent=(seconds>=60?'Still working · ':'')+seconds+' seconds elapsed';};
  tick();syncClock=setInterval(tick,1000);setSyncPhase('connecting');
}
function setSyncPhase(phase){
  const index=PHASE_INDEX[phase];if(index===undefined||index<syncIndex||phase===syncPhase)return;
  syncPhase=phase;
  syncIndex=index;syncLabel.textContent=PHASE_LABELS[phase];
  syncSteps.forEach((step,i)=>{step.className=i<index?'complete':i===index?'active':'';
    i===index?step.setAttribute('aria-current','step'):step.removeAttribute('aria-current');});
}
function finishSyncProgress(ok){
  clearInterval(syncClock);syncClock=null;syncPanel.setAttribute('aria-busy','false');
  syncPanel.classList.add(ok?'finished':'failed');
  syncLabel.textContent=ok?'Save checked and verified.':'Live check unavailable — preserved backup shown when possible.';
  syncSteps.forEach(step=>{step.removeAttribute('aria-current');if(ok)step.className='complete';});
  if(ok)syncPanel.hidden=true;
}

function retireDownloads() {
  for (const old of objectUrls.values()) setTimeout(() => URL.revokeObjectURL(old), 60000);
  objectUrls.clear();
  verified = null;
  download.disabled = true;
  download.hidden = false;
  choices.replaceChildren();
  choices.hidden = true;
}

function backupTime(value) {
  return new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(value));
}

function sourceName(entry) {
  return entry.source === 'Both' ? 'Delta and Anbernic' : entry.source;
}

function entryTimes(entry) {
  return entry.confirmations.map(item =>
    (entry.confirmations.length > 1 ? item.source + ': ' : '') + backupTime(item.backedUpUtc)).join(' · ');
}

function downloadEntry(entry) {
  if (!verified || checking || !verified.saves.includes(entry)) return;
  let url = objectUrls.get(entry.sha256);
  if (!url) {
    url = URL.createObjectURL(new Blob([entry.save], { type: 'application/octet-stream' }));
    objectUrls.set(entry.sha256, url);
  }
  const link = document.createElement('a');
  link.href = url;
  link.download = DOWNLOAD_NAME;
  link.rel = 'noreferrer';
  document.body.append(link);
  link.click();
  link.remove();
  downloaded.hidden = false;
  downloaded.textContent = sourceName(entry) + ' save download started. Import the newest Unbound - Latest save in Delta. A download does not confirm an import.';
}

function showConflict(payload) {
  progress.textContent = 'Choose which progress to keep';
  source.textContent = 'Delta and Anbernic have different saves.';
  stamp.textContent = '';
  status.className = 'status pending';
  status.textContent = 'Both versions are preserved. Neither has been chosen automatically.';
  download.hidden = true;
  choices.hidden = false;
  for (const entry of payload.saves) {
    const card = document.createElement('div');
    card.className = 'choice';
    const title = document.createElement('p');
    title.className = 'progress';
    title.textContent = entry.source + ' save';
    const description = document.createElement('p');
    description.className = 'small';
    description.textContent = entry.description;
    const recorded = document.createElement('p');
    recorded.className = 'save-time';
    recorded.textContent = describeSaveTime(entry);
    const time = document.createElement('p');
    time.className = 'small';
    time.textContent = 'Backup: ' + entryTimes(entry);
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'primary';
    button.dataset.source = entry.source;
    button.textContent = 'Download ' + entry.source + ' save · 128 KB';
    button.addEventListener('click', () => downloadEntry(entry));
    card.append(title, description, recorded, time, button);
    choices.append(card);
  }
  lastVerifiedStamp = 'two separate saves from Delta and Anbernic';
}

function showSelected(payload, fresh) {
  const entry = payload.selected;
  const game=entry.gameProgress;
  progress.textContent = game?.location || (game ? 'Location not recorded' : 'Saved-game details unavailable');
  playTime.textContent = game ? game.hours+' hr '+game.minutes+' min played'+
    ' · '+game.trainer+(game.badges!==undefined?' · '+game.badges+' badges':'') : 'The save is verified, but its gameplay details could not be read.';
  saveDetails.hidden=false;
  source.textContent = 'Source: ' + sourceName(entry);
  saveTime.textContent = describeSaveTime(entry);
  saveTime.hidden = false;
  lastVerifiedStamp = entryTimes(entry);
  stamp.textContent = 'Cloud backup captured: ' + lastVerifiedStamp;
  if (payload.state === 'waiting-phone') {
    status.className = 'status pending';
    status.textContent = 'Delta sync is pending. This is the last confirmed save.';
  } else {
    status.className = 'status ready';
    status.textContent = fresh ? (game?.location ? 'Ready to continue in '+game.location+'.' : 'Verified save ready to continue.') : 'Last verified save shown.';
  }
  download.disabled = false;
}

async function checkBackup() {
  if (checking) { rerun = true; pendingController?.abort(); return; }
  checking = true;
  refresh.disabled = true;
  refresh.textContent = 'Checking…';
  downloaded.hidden = true;
  retireDownloads();
  status.className = 'status';
  status.textContent = 'Checking your cloud backup…';
  beginSyncProgress();
  progress.textContent = 'Your verified progress';
  source.textContent = '';
  saveTime.hidden = true;
  saveDetails.hidden = true;
  playTime.textContent = '';
  notice.hidden = true;
  notice.textContent = '';
  freshnessNotice.hidden = true;
  freshnessNotice.textContent = '';
  stamp.textContent = lastVerifiedStamp ? 'Previously verified — ' + lastVerifiedStamp : '';
  const fragment = location.hash;
  let key, timeout,liveVerified=false;
  try {
    if (!globalThis.isSecureContext || !globalThis.crypto?.subtle) throw new Error('Open this page through its secure private bookmark in Safari.');
    key = parseBookmarkKey(fragment);
    pendingController = new AbortController();
    timeout = setTimeout(() => pendingController?.abort(), 170000);
    let receipt=null;
    try {
      receipt=await requestCloudCheck(key,{signal:pendingController.signal,
        onProgress:setSyncPhase});
    } catch {
      status.textContent='Live check unavailable. Verifying your preserved backup…';
    }
    clearTimeout(timeout);
    timeout=setTimeout(()=>pendingController?.abort(),20000);
    if(receipt)setSyncPhase('verifying');
    else syncLabel.textContent='Verifying your preserved backup…';
    const packetUrl = new URL('./packet.json', location.href);
    packetUrl.hash = '';
    packetUrl.search = '?check=' + Date.now();
    const options = {
      cache: 'no-store', credentials: 'omit', referrerPolicy: 'no-referrer', redirect: 'error', mode: 'same-origin',
      signal: pendingController.signal
    };
    const statusUrl = new URL('./status.json', location.href);
    statusUrl.hash = '';
    statusUrl.search = '?check=' + Date.now();
    const [packetResult, statusResult] = await Promise.allSettled([
      fetch(packetUrl, options).then(readPacket),
      fetch(statusUrl, options).then(async response => {
        const httpDate = Date.parse(response.headers.get('date'));
        return { data: await readStatus(response), now: Number.isFinite(httpDate) ? httpDate : Date.now() };
      })
    ]);
    if (packetResult.status !== 'fulfilled') throw packetResult.reason;
    const packet = packetResult.value;
    const payload = await decryptSave(packet, key);
    if (fragment !== location.hash) throw new Error('Bookmark changed during verification.');
    verified = payload;
    const health = statusResult.status === 'fulfilled'
      ? checkFreshness(statusResult.value.data, packet, statusResult.value.now) : { fresh: false };
    health.fresh=Boolean(health.fresh&&statusResult.status==='fulfilled'
      &&publicationMatchesCheck(statusResult.value.data,receipt));
    liveVerified=health.fresh;
    download.textContent = health.fresh ? 'Download latest save · 128 KB' : 'Download last verified save · 128 KB';
    freshnessNotice.hidden = false;
    freshnessNotice.className = health.fresh ? 'small' : 'status pending';
    freshnessNotice.textContent = health.fresh ? 'Cloud checked: ' + backupTime(health.checkedUtc)
      : 'Could not complete a live check; showing the last verified backup.';
    notice.textContent = health.fresh ? payload.notice : payload.notice.replace(/\blatest\b/gi, 'last');
    notice.hidden = !payload.notice;
    payload.state === 'conflict' ? showConflict(payload) : showSelected(payload, health.fresh);
  } catch (error) {
    retireDownloads();
    source.textContent = '';
    status.className = 'status error';
    const safe = [
      'Open your complete private bookmark to unlock the backup.',
      'Open this page through its secure private bookmark in Safari.',
      'No cloud backup is published yet. Try again after the next handheld backup.',
      'The cloud backup is unavailable. Please refresh in a moment.',
      'This backup could not be unlocked and verified. Open your complete private bookmark and refresh.'
    ];
    status.textContent = safe.includes(error.message) ? error.message : 'This backup could not be verified. Refresh to try again; your existing game remains in Delta.';
  } finally {
    key?.fill(0);
    clearTimeout(timeout);
    pendingController = null;
    checking = false;
    finishSyncProgress(liveVerified);
    lastFinishedAt=Date.now();
    refresh.disabled = false;
    refresh.textContent = 'Refresh backup';
    if (rerun) { rerun = false; queueMicrotask(checkBackup); }
  }
}

download.addEventListener('click', () => {
  if (verified?.selected) downloadEntry(verified.selected);
});
refresh.addEventListener('click', checkBackup);
window.addEventListener('hashchange', checkBackup);
window.addEventListener('pageshow',event=>{if(event.persisted&&!checking)checkBackup();});
document.addEventListener('visibilitychange',()=>{
  if(document.visibilityState==='visible'&&!checking&&Date.now()-lastFinishedAt>30000)checkBackup();
});
checkBackup();
