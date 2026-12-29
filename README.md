# Delta save handoff

A small permanent GitHub Pages interface for ordinary saved-game imports.
GitHub Actions verifies private handheld backups and reads the owner's Delta
Dropbox sync, preserving coherent saved-game versions in the private backup
repository. No ROMs, private keys, cloud credentials or unencrypted saves are
published here.

The browser bookmark includes a random private AES-GCM key in its fragment.
Standard Node crypto seals each publication with a fresh random nonce; native
WebCrypto opens it locally and verifies the save identity, size and SHA256.
The fragment is not sent in HTTP requests. Keep the complete bookmark private.

This page and its scheduled cloud processing do not require a home computer.
Opening the page, pressing Refresh, or launching Unbound on the handheld requests
a fresh comparison of both providers. An authenticated Cloudflare Workers Free
endpoint dispatches this workflow through a dedicated private GitHub App
installed only on this public repository. There is no periodic schedule or idle
polling. The endpoint holds its dedicated App key and separate check capabilities;
it has no save data, Dropbox credential, private backup key or bookmark key.
The browser derives its check capability with standard HKDF without sending the
bookmark's save-decryption key. The page and handheld wait for the exact request's
successful workflow and matching publication before treating the check as live.
Version history, provider validation and conflict preservation remain in place.
Anbernic must have Wi-Fi to upload new backups. Delta's ordinary save import
remains manual. Save inside the game and return to the app's library when
switching devices. Do not resume an old emulator save-state over imported progress.

Only trusted main-branch push and workflow-dispatch events run cloud
secrets. Third-party actions are pinned to exact commits. Uploaded Pages artifacts
contain only the static site and authenticated ciphertext. The private save
repository branches are not made public or rebased.
