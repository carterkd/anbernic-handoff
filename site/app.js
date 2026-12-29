import { DOWNLOAD_NAME, decryptSave, parseBookmarkKey, readPacket } from './save-packet.js';

const download = document.querySelector('#download');
const refresh = document.querySelector('#refresh');
const status = document.querySelector('#status');
const progress = document.querySelector('#progress');
const stamp = document.querySelector('#backup-time');
const downloaded = document.querySelector('#downloaded');
let verified = null;
let objectUrl = null;
let checking = false;

function retireDownload() {
  if (objectUrl) {
    // Give Safari an already-started download time to finish before retiring it.
    const old = objectUrl;
    setTimeout(() => URL.revokeObjectURL(old), 60000);
    objectUrl = null;
  }
  verified = null;
  download.disabled = true;
}

function backupTime(value) {
  return new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(value));
}

async function checkBackup() {
  if (checking) return;
  checking = true;
  refresh.disabled = true;
  refresh.textContent = 'Checking…';
  downloaded.hidden = true;
  const previousTime = verified?.backedUpUtc;
  retireDownload();
  status.className = 'status';
  status.textContent = 'Checking your cloud backup…';
  progress.textContent = 'Your Anbernic progress';
  stamp.textContent = previousTime ? 'Previously verified backup: ' + backupTime(previousTime) : '';
  let key;
  try {
    if (!globalThis.isSecureContext || !globalThis.crypto?.subtle) throw new Error('Open this page through its secure private bookmark in Safari.');
    key = parseBookmarkKey(location.hash);
    const packetUrl = new URL('./packet.json', location.href);
    packetUrl.hash = '';
    packetUrl.search = '?check=' + Date.now();
    const response = await fetch(packetUrl, {
      cache: 'no-store', credentials: 'omit', referrerPolicy: 'no-referrer', redirect: 'error', mode: 'same-origin'
    });
    const packet = await readPacket(response);
    verified = await decryptSave(packet, key);
    objectUrl = URL.createObjectURL(new Blob([verified.save], { type: 'application/octet-stream' }));
    progress.textContent = verified.description;
    stamp.textContent = 'Cloud backup: ' + backupTime(verified.backedUpUtc);
    status.className = 'status ready';
    status.textContent = 'Verified and ready for Delta.';
    download.disabled = false;
  } catch (error) {
    retireDownload();
    status.className = 'status error';
    // Never render exception text that could include a URL, key or server body.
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
    checking = false;
    refresh.disabled = false;
    refresh.textContent = 'Refresh backup';
  }
}

download.addEventListener('click', () => {
  if (!verified || !objectUrl || checking) return;
  const link = document.createElement('a');
  link.href = objectUrl;
  link.download = DOWNLOAD_NAME;
  link.rel = 'noreferrer';
  document.body.append(link);
  link.click();
  link.remove();
  downloaded.hidden = false;
  downloaded.textContent = 'Download started. Import the newest Unbound - Anbernic save in Delta. A download does not confirm an import.';
});
refresh.addEventListener('click', checkBackup);
window.addEventListener('hashchange', checkBackup);
checkBackup();
