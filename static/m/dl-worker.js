/* CineVault mobile: downloads one video (plus its subtitles and poster) into the page's private storage (OPFS).
   The file is fetched in Range chunks and written where the last one ended, so a download resumes after a
   lost connection, a closed page or Pause. Messages in: {cmd: "start", file, url, size, extras: [{file, url}]},
   {cmd: "stop"}. Messages out: progress {done, total}, then one of done, stopped, error {message}, sent after the file is closed. */
"use strict";

const CHUNK = 16 * 1024 * 1024;
let stopping = false;

async function folder() {
  const root = await navigator.storage.getDirectory();
  return root.getDirectoryHandle("downloads", { create: true });
}

async function saveSmall(dir, file, url) {
  const r = await fetch(url, { cache: "no-store" });
  if (!r.ok) throw new Error(`${r.status}`);
  const data = new Uint8Array(await r.arrayBuffer());
  const h = await (await dir.getFileHandle(file, { create: true })).createSyncAccessHandle();
  try { h.truncate(0); h.write(data, { at: 0 }); h.flush(); } finally { h.close(); }
}

const wait = ms => new Promise(r => setTimeout(r, ms));

async function download(m) {
  const dir = await folder();
  for (const x of m.extras || []) {
    try { await saveSmall(dir, x.file, x.url); } catch { /* a poster or subtitle is not worth stopping for */ }
  }
  const h = await (await dir.getFileHandle(m.file, { create: true })).createSyncAccessHandle();
  try {
    let pos = h.getSize(), total = m.size || 0, fails = 0, lastPost = 0;
    if (total && pos > total) { h.truncate(0); pos = 0; }
    while (!total || pos < total) {
      if (stopping) { return { type: "stopped", done: pos, total }; }
      let r;
      try {
        r = await fetch(m.url, { headers: { Range: `bytes=${pos}-${pos + CHUNK - 1}` }, cache: "no-store" });
      } catch {
        fails++;
        if (fails > 6) { return { type: "error", message: "Cannot reach the server", retry: true, done: pos, total }; }
        postMessage({ type: "progress", done: pos, total, note: "Connection lost, trying again…" });
        await wait(Math.min(30000, 1000 * 2 ** fails));
        continue;
      }
      if (r.status === 416 && total && pos >= total) break;
      if (r.status === 404) { return { type: "error", message: "The drive is not connected to the server now", retry: true, done: pos, total }; }
      if (r.status !== 206 && !(r.status === 200 && pos === 0)) {
        return { type: "error", message: `The server answered ${r.status}`, retry: true, done: pos, total };
      }
      const range = /\/(\d+)\s*$/.exec(r.headers.get("Content-Range") || "");
      const size = range ? Number(range[1]) : Number(r.headers.get("Content-Length")) || 0;
      if (size && total && size !== total) {
        // the file on the drive changed since the download began: start again
        h.truncate(0); pos = 0; total = size;
        postMessage({ type: "progress", done: 0, total, note: "The file changed on the drive, starting again" });
        continue;
      }
      if (size && !total) total = size;
      const reader = r.body.getReader();
      try {
        for (;;) {
          if (stopping) { await reader.cancel(); break; }
          const { done, value } = await reader.read();
          if (done) break;
          h.write(value, { at: pos });
          pos += value.byteLength;
          const now = Date.now();
          if (now - lastPost > 700) { lastPost = now; postMessage({ type: "progress", done: pos, total }); }
        }
        fails = 0;
      } catch {
        fails++;   // the connection dropped mid-chunk: carry on from what arrived
        if (fails > 6) { return { type: "error", message: "The connection keeps dropping", retry: true, done: pos, total }; }
        await wait(Math.min(30000, 1000 * 2 ** fails));
      }
      if (!total) break;   // a server without sizes sent the whole file at once
    }
    return stopping ? { type: "stopped", done: pos, total } : { type: "done", done: pos, total: total || pos };
  } finally {
    h.flush();
    h.close();
  }
}

onmessage = e => {
  const m = e.data;
  if (m.cmd === "stop") { stopping = true; return; }
  if (m.cmd === "start") {
    stopping = false;
    download(m).then(r => postMessage(r)).catch(err => postMessage({ type: "error", message: err && err.message || String(err), retry: false }));
  }
};
