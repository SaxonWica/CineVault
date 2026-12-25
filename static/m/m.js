/* CineVault mobile: the titles on drives connected now; play them in the phone, in VLC, or on a Chromecast
   (Android) / with AirPlay (iPhone: Safari plays MP4/MOV only, VLC for iOS opens the rest, no Chromecast).
   Downloads into the app (#/downloads) play with no connection.
   Hash routes: #/ (list), #/t/<key>[/<item id>] (title), #/play/<item id>/<video n>, #/downloads. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const app = $("#app");
const ICON = {
  play: `<svg viewBox="0 0 24 24"><path d="M7 4.5v15l13-7.5z"/></svg>`,
  cast: `<svg viewBox="0 0 24 24"><path d="M2 17.5a4.5 4.5 0 0 1 4.5 4.5H5a3 3 0 0 0-3-3zm0-3.5A8 8 0 0 1 10 22H8.5A6.5 6.5 0 0 0 2 15.5zM2 10.5A11.5 11.5 0 0 1 13.5 22H12A10 10 0 0 0 2 12zM20 3H4a2 2 0 0 0-2 2v3.5h1.5V5a.5.5 0 0 1 .5-.5h16a.5.5 0 0 1 .5.5v14a.5.5 0 0 1-.5.5h-4.5V21H20a2 2 0 0 0 2-2V5a2 2 0 0 0-2-2z"/></svg>`,
  vlc: `<svg viewBox="0 0 24 24"><path d="M12 2l3 7.5h-6zm-4 10h8l1.5 4.5h-11zM4 18h16l1 3H3z"/></svg>`,
  back: `<svg viewBox="0 0 24 24"><path d="M15 5l-7 7 7 7"/></svg>`,
  prev: `<svg viewBox="0 0 24 24"><path d="M18 6l-8 6 8 6zM6 6v12"/></svg>`,
  next: `<svg viewBox="0 0 24 24"><path d="M6 6l8 6-8 6zM18 6v12"/></svg>`,
  gear: `<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/></svg>`,
  refresh: `<svg viewBox="0 0 24 24"><path d="M21 12a9 9 0 1 1-2.6-6.4M21 3v6h-6"/></svg>`,
  pause: `<svg viewBox="0 0 24 24"><path d="M6 4h4v16H6zm8 0h4v16h-4z"/></svg>`,
  stop: `<svg viewBox="0 0 24 24"><path d="M6 6h12v12H6z"/></svg>`,
  rew: `<svg viewBox="0 0 24 24"><path d="M11 6v12l-8.5-6zm9 0v12l-8.5-6z"/></svg>`,
  fwd: `<svg viewBox="0 0 24 24"><path d="M13 6v12l8.5-6zM4 6v12l8.5-6z"/></svg>`,
  dl: `<svg viewBox="0 0 24 24"><path d="M11 3h2v10.2l3.6-3.6 1.4 1.4-6 6-6-6 1.4-1.4 3.6 3.6zM4 19h16v2H4z"/></svg>`,
  check: `<svg viewBox="0 0 24 24"><path d="M9 16.2l-4.2-4.2-1.4 1.4L9 19 21 7l-1.4-1.4z"/></svg>`,
  dlTop: `<svg viewBox="0 0 24 24"><path d="M12 4v11M7 10l5 5 5-5M5 20h14"/></svg>`,
};

// iPhone / iPad (iPadOS says "Macintosh" but has a touch screen)
const IOS = /iPhone|iPad|iPod/.test(navigator.userAgent) || (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1);
const STANDALONE = window.navigator.standalone === true || matchMedia("(display-mode: standalone)").matches;

const store = {
  get(k, d) { try { const v = localStorage.getItem("cv." + k); return v == null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { localStorage.setItem("cv." + k, JSON.stringify(v)); },
};
const S = {
  titles: null, drives: [], config: null, filter: store.get("filter", "all"), sort: store.get("sort", "title"), q: "",
  genre: store.get("genre", ""), minRating: store.get("minRating", 0),
  details: {}, castReady: false, castHevc: store.get("castHevc", false),
};

let VAULT = null;            // CineVaultX token (memory only: a reload is back in CineVault)
const posKey = (id, n) => `${VAULT ? "xpos" : "pos"}.${id}.${n}`;

async function api(path, { method = "GET", body } = {}) {
  const headers = { Accept: "application/json" };
  if (VAULT) headers["X-CineVaultX"] = VAULT;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const r = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  let data = null;
  try { data = await r.json(); } catch { /* not JSON */ }
  if (VAULT && data && data.vault_locked) leaveVault("CineVaultX was locked (the server restarted, or it sat unused for 8 hours).");
  if (!r.ok) throw new Error((data && data.error) || `${r.status} ${r.statusText}`);
  return data;
}
function toast(msg, err = false) {
  const d = document.createElement("div");
  d.textContent = msg;
  if (err) d.className = "err";
  $("#toast").appendChild(d);
  setTimeout(() => d.remove(), 3500);
}
const clock = s => {
  s = Math.max(0, Math.round(s || 0));
  const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, x = s % 60;
  return (h ? `${h}:${String(m).padStart(2, "0")}` : `${m}`) + `:${String(x).padStart(2, "0")}`;
};
const fmtSize = b => !b ? "" : b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${Math.round(b / 1e6)} MB`;
const absUrl = p => new URL(p, location.origin).href;

/* ------------------------------------------------------------------ what plays where */

const CODEC = { h264: "avc1.640028", hevc: "hvc1.1.6.L120.90", vp9: "vp09.00.40.08", vp8: "vp8", av1: "av01.0.08M.08",
  aac: "mp4a.40.2", mp3: "mp4a.69", ac3: "ac-3", eac3: "ec-3", opus: "opus", flac: "flac", vorbis: "vorbis",
  dts: "dtsc", truehd: "mlpa" };
const supported = (kind, codec) => {
  const c = CODEC[codec];
  if (!c) return false;
  const types = kind === "video" ? [`video/mp4; codecs="${c}"`, `video/webm; codecs="${c}"`]
    : [`audio/mp4; codecs="${c}"`, `audio/webm; codecs="${c}"`];
  return types.some(t => (window.MediaSource && MediaSource.isTypeSupported(t)) || document.createElement("video").canPlayType(t) === "probably");
};
// (yes | maybe | no, reason) for this phone's own player
function phoneVerdict(v) {
  if (!(IOS ? ["mp4", "m4v", "mov"] : ["mp4", "m4v", "mov", "mkv", "webm"]).includes(v.container)) return ["no", `can't play ${String(v.container).toUpperCase()} files`];
  if (!v.video) return ["maybe", "the video format could not be read"];
  if (!supported("video", v.video)) return ["no", `can't play ${v.video_name} video`];
  if (v.audio && !supported("audio", v.audio)) return ["no", `can't play ${v.audio_name} sound`];
  return ["yes", null];
}
const castVerdict = v => S.castHevc ? v.cast_hevc : v.cast;

/* ------------------------------------------------------------------ list */

async function loadTitles(force) {
  if (S.titles && !force) return;
  const d = await api("/api/m/titles");
  S.titles = d.titles;
  S.drives = d.drives;
}

function filtered() {
  const words = S.q.toLowerCase().replace(/['’]/g, "").split(/\s+/).filter(Boolean);
  let list = S.titles.filter(t => (S.filter === "all" || (S.filter === "film" ? !isSeriesKind(t.kind) : t.kind === S.filter))
    && words.every(w => (t.title || "").toLowerCase().replace(/['’]/g, "").includes(w) || String(t.year) === w)
    && (!S.genre || genresOf(t).includes(S.genre))
    && (!S.minRating || (t.rating ?? 0) >= S.minRating));
  if (S.sort === "rating") list = [...list].sort((a, b) => (b.rating ?? -1) - (a.rating ?? -1));
  else if (S.sort === "added") list = [...list].sort((a, b) => (b.added || "").localeCompare(a.added || ""));
  else if (S.sort === "year") list = [...list].sort((a, b) => (parseInt(b.year) || 0) - (parseInt(a.year) || 0));
  return list;
}

const isSeriesKind = k => k === "series" || k === "anime";
const genresOf = t => (t.genre || "").split(",").map(g => g.trim()).filter(Boolean);
function genreOptions() {
  const count = {};
  for (const t of S.titles || []) for (const g of genresOf(t)) count[g] = (count[g] || 0) + 1;
  if (S.genre && !count[S.genre]) count[S.genre] = 0;
  return `<option value="">All genres</option>` + Object.keys(count).sort()
    .map(g => `<option value="${esc(g)}" ${g === S.genre ? "selected" : ""}>${esc(g)} (${count[g]})</option>`).join("");
}

function tileHtml(t) {
  const seasons = isSeriesKind(t.kind) ? t.copies.filter(c => c.season).length : 0;
  return `<a class="tile" href="#/t/${encodeURIComponent(t.key)}">
    <div class="p"><img loading="lazy" ${/\/posters\/jav-(?!FC2)/.test(t.poster || "") ? 'class="sleeve"' : ""} src="${esc(t.poster || "/noposter.jpeg")}" alt="" onerror="this.src='/noposter.jpeg'">
      ${seasons ? `<span class="badge">${seasons} season${seasons > 1 ? "s" : ""}</span>` : t.copies.length > 1 ? `<span class="badge">${t.copies.length} copies</span>` : ""}
      ${t.rating != null ? `<span class="badge r">★ ${t.rating.toFixed(1)}</span>` : ""}</div>
    <div class="t">${esc(t.title)}</div><div class="y">${esc(t.year || "")}${t.genre ? ` · ${esc(t.genre.split(",")[0])}` : ""}</div></a>`;
}

async function renderList() {
  document.title = VAULT ? "CineVaultX" : "CineVault";
  if (!$(".top", app)) {
    app.innerHTML = `
      <div class="top">
        <div class="row">
          <div class="brand" id="brand">${brandHtml()}</div>
          <button class="icon-btn" id="install" hidden title="Install">⤓</button>
          <a class="icon-btn" id="dlBtn" href="#/downloads" aria-label="Downloads" ${VAULT ? "hidden" : ""}>${ICON.dlTop}</a>
          <button class="icon-btn" id="reload" aria-label="Refresh">${ICON.refresh}</button>
          <button class="icon-btn" id="settings" aria-label="Settings">${ICON.gear}</button>
        </div>
        <input class="search" id="q" type="search" placeholder="Search titles" autocomplete="off" value="${esc(S.q)}">
        <div class="chips">
          ${[["all", "All"], ["film", "Films"], ["series", "Series"], ["anime", "Anime"]].map(([k, l]) => `<button class="chip ${S.filter === k ? "on" : ""}" data-f="${k}">${l}</button>`).join("")}
          <select id="sort">${[["title", "A–Z"], ["added", "Recently added"], ["rating", "Rating"], ["year", "Newest"]].map(([k, l]) => `<option value="${k}" ${S.sort === k ? "selected" : ""}>${l}</option>`).join("")}</select>
        </div>
        <div class="chips filters">
          <select id="genre" class="${S.genre ? "on" : ""}"></select>
          <select id="rating" class="${S.minRating ? "on" : ""}">${[[0, "Any rating"], [5, "★ 5+"], [6, "★ 6+"], [6.5, "★ 6.5+"], [7, "★ 7+"], [7.5, "★ 7.5+"], [8, "★ 8+"]]
            .map(([k, l]) => `<option value="${k}" ${S.minRating === k ? "selected" : ""}>${l}</option>`).join("")}</select>
          <button class="chip" id="clearF" ${S.genre || S.minRating ? "" : "hidden"}>Clear</button>
        </div>
      </div>
      <div class="summary" id="summary">Looking for connected drives…</div>
      <div class="grid" id="grid"></div>`;
    $("#q").oninput = e => { S.q = e.target.value; drawGrid(); };
    $$(".chip[data-f]").forEach(b => b.onclick = () => {
      S.filter = b.dataset.f; store.set("filter", S.filter);
      $$(".chip[data-f]").forEach(x => x.classList.toggle("on", x === b)); drawGrid();
    });
    $("#sort").onchange = e => { S.sort = e.target.value; store.set("sort", S.sort); drawGrid(); };
    const setF = () => {
      store.set("genre", S.genre); store.set("minRating", S.minRating);
      $("#genre").classList.toggle("on", !!S.genre); $("#rating").classList.toggle("on", !!S.minRating);
      $("#clearF").hidden = !S.genre && !S.minRating;
      drawGrid();
    };
    $("#genre").onchange = e => { S.genre = e.target.value; setF(); };
    $("#rating").onchange = e => { S.minRating = Number(e.target.value); setF(); };
    $("#clearF").onclick = () => { S.genre = ""; S.minRating = 0; $("#genre").value = ""; $("#rating").value = "0"; setF(); };
    $("#reload").onclick = async () => { S.titles = null; $("#summary").textContent = "Looking for connected drives…"; await refreshList(true); };
    $("#settings").onclick = openSettings;
    onDoubleTap($("#brand"), () => VAULT ? leaveVault() : openVaultPrompt());
    showInstall();
    dlChanged();
  }
  await refreshList(false);
}

async function refreshList(force) {
  try { await loadTitles(force); } catch (e) {
    $("#summary").textContent = "";
    const n = DL.list.filter(x => x.status === "done").length;
    $("#grid").innerHTML = `<div class="empty">Cannot reach CineVault: ${esc(e.message)}${n ? `<br><br><a class="btn primary" href="#/downloads">${ICON.dl}${n} downloaded video${n > 1 ? "s" : ""}</a>` : ""}</div>`;
    return;
  }
  drawGrid();
  window.scrollTo(0, S.listScroll || 0);
}

function drawGrid() {
  const list = filtered();
  const sum = $("#summary"), grid = $("#grid");
  if (!sum) return;
  const gs = $("#genre");
  if (gs && S.titles && gs.dataset.n !== String(S.titles.length)) { gs.innerHTML = genreOptions(); gs.dataset.n = S.titles.length; }
  sum.textContent = S.drives.length
    ? `${list.length} of ${S.titles.length} titles · on ${S.drives.join(", ")}`
    : "";
  grid.innerHTML = !S.drives.length
    ? `<div class="empty">No catalogue drive is connected to CineVault right now.<br><br>Connect a drive to the server and tap refresh.</div>`
    : list.length ? list.map(tileHtml).join("") : `<div class="empty">Nothing matches${S.genre || S.minRating ? " these filters" : ""}.</div>`;
}

/* ------------------------------------------------------------------ title */

async function renderTitle(key, itemId) {
  await loadTitles();
  const t = S.titles.find(x => x.key === key);
  if (!t) { app.innerHTML = `<div class="empty">This title is not on a connected drive any more. <a href="#/">Back</a></div>`; return; }
  document.title = t.title;
  const copy = t.copies.find(c => String(c.id) === String(itemId)) || t.copies[0];
  const copyLabel = c => isSeriesKind(t.kind) && c.season
    ? `Season ${c.season}${c.episodes ? ` (${c.episodes})` : ""}`
    : [c.quality, c.remark].filter(Boolean).join(" ") + ` · ${c.drive}`;
  app.innerHTML = `
    <div class="hero"><div class="bg" style="background-image:url('${esc(t.poster || "/noposter.jpeg")}')"></div>
      <a class="icon-btn back" href="#/" aria-label="Back">${ICON.back}</a>
      <div class="in"><img class="poster" src="${esc(t.poster || "/noposter.jpeg")}" alt="">
        <div><h1>${esc(t.title)}</h1>
          <div class="facts">${[t.year, t.runtime, t.genre].filter(Boolean).map(esc).join(" · ")}
            ${t.rating != null ? `<div class="rating">★ ${t.rating.toFixed(1)} IMDb</div>` : ""}</div></div></div></div>
    <div class="section">
      ${t.copies.length > 1 ? `<div class="label">${isSeriesKind(t.kind) && t.copies.some(c => c.season) ? "Seasons" : "Copies"}</div>
        <div class="chips">${t.copies.map(c => `<a class="chip ${c === copy ? "on" : ""}" href="#/t/${encodeURIComponent(key)}/${c.id}">${esc(copyLabel(c))}</a>`).join("")}</div>`
        : `<div class="facts" style="margin-top:4px">${esc(copyLabel(copy))}</div>`}
      <div id="detail"><p class="facts">Reading the files…</p></div>
    </div>`;
  let d;
  try { d = S.details[copy.id] || (S.details[copy.id] = await api(`/api/m/item/${copy.id}`)); }
  catch (e) { $("#detail").innerHTML = `<p class="facts" style="color:var(--warn)">${esc(e.message)}</p>`; return; }
  drawDetail(t, d);
}

// The subtitle chosen at first: English (not forced; the server lists it first), else the first unnamed one
// when that is all there is (a track of unknown language in a foreign film is nearly always English).
function defaultSub(subs) {
  const i = subs.findIndex(s => s.lang === "en" && !s.forced);
  if (i >= 0) return i;
  return subs.length && subs.every(s => s.lang === "und") ? subs.findIndex(s => !s.forced) : -1;
}

function seenBar(id, n) {
  const p = store.get(posKey(id, n), null);
  return p && p.d ? `<div class="seen"><i style="width:${Math.min(100, p.t / p.d * 100)}%"></i></div>` : "";
}

function videoHtml(t, d, v) {
  const [phone, phoneWhy] = phoneVerdict(v);
  const [cast, castWhy] = castVerdict(v);
  const ep = v.episode != null ? `<b>E${String(v.episode).padStart(2, "0")}</b>` : "";
  const pick = defaultSub(v.subs);
  const subs = v.subs.length ? `<select class="subsel" data-subs="${v.n}">
      <option value="-1">No subtitles</option>${v.subs.map((s, i) => `<option value="${i}" ${i === pick ? "selected" : ""}>${esc(s.label)}${s.inner && v.subs.some(o => !o.inner && o.lang === s.lang) ? " (in the video)" : ""}</option>`).join("")}</select>` : "";
  const why = [phone !== "yes" && `This phone ${phoneWhy}`, cast !== "yes" && S.castReady && `Chromecast ${castWhy}`].filter(Boolean);
  return `<div class="video" data-n="${v.n}">
    <div class="name">${ep}${esc(v.name)}</div>
    <div class="fmt">${esc(v.format)}${v.size ? ` · ${fmtSize(v.size)}` : ""}${v.audio_tracks > 1 ? " · plays the first sound track" : ""}</div>
    <div class="acts">
      <button class="btn ${phone === "yes" ? "primary" : "dim"}" data-act="play">${ICON.play}Play</button>
      <button class="btn ${phone === "yes" ? "" : "primary"}" data-act="vlc">${ICON.vlc}VLC</button>
      ${S.castReady ? `<button class="btn ${cast === "yes" ? "" : "dim"}" data-act="cast">${ICON.cast}Cast</button>` : ""}
      <span class="dlslot">${dlButtonHtml(d, v)}</span>
      ${subs}
      ${v.picture_subs && !v.subs.length ? `<div class="why">Its subtitles are pictures (Blu-ray/DVD style), which only VLC shows.</div>` : ""}
      ${why.length ? `<div class="why">${why.map(esc).join(". ")}. VLC plays it.</div>` : ""}
    </div>${seenBar(d.id, v.n)}</div>`;
}

function drawDetail(t, d) {
  const main = d.videos.filter(v => !isExtra(v, d.videos)), extras = d.videos.filter(v => isExtra(v, d.videos));
  const isSeason = d.videos.some(v => v.episode != null);
  $("#detail").innerHTML = `
    ${d.plot ? `<p class="plot">${esc(d.plot)}</p>` : ""}
    ${d.director || d.actors ? `<div class="credits">${d.director ? `Director: ${esc(d.director)}<br>` : ""}${d.actors ? `Cast: ${esc(d.actors)}` : ""}</div>` : ""}
    <div class="label">${isSeason ? `${main.length} episodes` : main.length > 1 ? "Videos" : "Video"}
      ${isSeason && main.length > 1 ? ` · <a href="#" id="seasonVlc">whole season in VLC</a>` : ""}</div>
    ${main.map(v => videoHtml(t, d, v)).join("") || `<p class="facts">No video files found in this folder.</p>`}
    ${extras.length ? `<details class="extras"><summary>${extras.length} extra${extras.length > 1 ? "s" : ""}</summary>${extras.map(v => videoHtml(t, d, v)).join("")}</details>` : ""}`;
  S.shown = d;
  $("#detail").onclick = e => {
    const b = e.target.closest(".video [data-act]");
    if (!b) return;
    const n = Number(b.closest(".video").dataset.n), v = d.videos[n];
    const sel = $(`[data-subs="${n}"]`), si = sel ? Number(sel.value) : -1;
    const sub = si >= 0 ? v.subs[si] : null;
    if (b.dataset.act === "play") play(t, d, v, sub);
    else if (b.dataset.act === "vlc") openVlc(t, d, v, sub);
    else if (b.dataset.act === "cast") castVideo(t, d, v, sub);
    else if (b.dataset.act === "dl") startDownload(t, d, v);
    else if (b.dataset.act === "dlgo") location.hash = "#/downloads";
    else if (b.dataset.act === "dlplay") dlPlay(DL.get(dlKey(d.id, v.n)));
  };
  const sv = $("#seasonVlc");
  if (sv) sv.onclick = e => { e.preventDefault(); openVlcPlaylist(t, d); };
}
const isExtra = (v, all) => {
  if (v.episode != null || all.length < 2) return false;
  const big = Math.max(...all.map(x => x.size || 0));
  return /\b(extras?|featurettes?|trailers?|behind.the.scenes|deleted.scenes|bonus|sample)\b/i.test(v.file) || (big && (v.size || 0) < big * 0.2);
};

/* ------------------------------------------------------------------ play in the phone */

function play(t, d, v, sub) {
  S.playing = { t, d, v, sub };
  location.hash = `#/play/${d.id}/${v.n}`;
}

// The same subtitle choice for the next episode: the same language (and file or track inside), else the default.
function sameSub(v, sub) {
  if (sub === undefined) { const i = defaultSub(v.subs); return i >= 0 ? v.subs[i] : null; }
  if (!sub) return null;
  return v.subs.find(s => s.lang === sub.lang && !!s.inner === !!sub.inner && !s.forced)
    || v.subs.find(s => s.lang === sub.lang && !s.forced) || null;
}

const epLabel = (d, v) => v.episode != null ? `S${v.season || d.season || "?"}E${String(v.episode).padStart(2, "0")}` : "";

// A season's episodes in order (no extras): the player steps through these with Previous / Next.
function episodeList(t, d) {
  const main = d.videos.filter(x => !isExtra(x, d.videos));
  return (isSeriesKind(t.kind) || main.some(x => x.episode != null)) && main.length > 1 ? main : [];
}

function renderPlayer(id, n) {
  const p = S.playing;
  if (!p || String(p.d.id) !== String(id) || p.v.n !== Number(n)) { history.back(); return; }
  const { t, d } = p;
  const eps = p.local ? [] : episodeList(t, d);
  app.innerHTML = `<div class="player">
    <div class="bar"><a class="icon-btn" href="javascript:history.back()" aria-label="Back">${ICON.back}</a><div class="t"></div>
      ${eps.length ? `<button class="icon-btn" data-ep="-1" aria-label="Previous episode">${ICON.prev}</button>
        <button class="icon-btn" data-ep="1" aria-label="Next episode">${ICON.next}</button>` : ""}</div>
    <video controls autoplay playsinline x-webkit-airplay="allow" preload="metadata"></video></div>`;
  const player = $(".player", app), video = $("video", app);
  let cur = null, last = 0;
  const clearBoxes = () => $$(".resume, .err, .upnext, .subnote", player).forEach(x => x.remove());
  const at = () => eps.findIndex(x => x.n === cur.v.n);

  // load an episode (or the film) into the same video element, so fullscreen and the controls stay
  const load = (v, sub) => {
    clearBoxes();
    cur = { v, sub, key: p.local ? `pos.${d.id}.${v.n}` : posKey(d.id, v.n) };
    cur.saved = store.get(cur.key, null);
    S.playing = { ...p, v, sub };
    if (location.hash !== `#/play/${d.id}/${v.n}`) history.replaceState(null, "", `#/play/${d.id}/${v.n}`);
    $(".bar .t", player).textContent = `${t.title}${epLabel(d, v) ? ` · ${epLabel(d, v)}` : ""}`;
    $$("track", video).forEach(x => x.remove());
    video.src = v.stream;
    if (sub) {
      const tr = document.createElement("track");
      Object.assign(tr, { kind: "subtitles", src: sub.url, srclang: sub.lang, label: sub.label, default: true });
      video.appendChild(tr);
      if (sub.inner && !sub.ready && !p.local) watchInnerSub(sub, tr);
    }
    last = 0;
    const i = at();
    $$("[data-ep]", player).forEach(b => b.disabled = i < 0 || !eps[i + Number(b.dataset.ep)]);
    video.play().catch(() => {});
  };
  const step = dir => {
    const i = at(), nx = i >= 0 ? eps[i + dir] : null;
    if (nx) load(nx, sameSub(nx, cur.sub));
  };
  $$("[data-ep]", player).forEach(b => b.onclick = () => step(Number(b.dataset.ep)));

  video.addEventListener("loadedmetadata", () => {
    const saved = cur.saved;
    if (saved && saved.t > 60 && saved.t < video.duration - 120) {
      video.pause();
      const box = document.createElement("div");
      box.className = "resume";
      box.innerHTML = `<button class="btn primary">${ICON.play}Resume from ${clock(saved.t)}</button><button class="btn">Start over</button>`;
      player.appendChild(box);
      const [r, s] = $$("button", box);
      r.onclick = () => { video.currentTime = saved.t; video.play(); box.remove(); };
      s.onclick = () => { video.play(); box.remove(); };
    }
  });
  video.addEventListener("timeupdate", () => {
    if (Math.abs(video.currentTime - last) < 5) return;
    last = video.currentTime;
    if (video.duration && video.currentTime > video.duration - 90) localStorage.removeItem("cv." + cur.key);
    else store.set(cur.key, { t: video.currentTime, d: video.duration, at: Date.now() });
  });
  // at the end of an episode: the next one starts in 10 s, unless cancelled
  video.addEventListener("ended", () => {
    const i = at(), nx = i >= 0 ? eps[i + 1] : null;
    if (!nx) return;
    const box = document.createElement("div");
    box.className = "upnext";
    let left = 10;
    const draw = () => box.innerHTML = `<div class="faint">Next episode${left ? ` in ${left} s` : ""}</div>
      <div class="nm">${esc(epLabel(d, nx))} ${esc(nx.name)}</div>
      <div class="row"><button class="btn primary" data-go>${ICON.play}Play now</button><button class="btn" data-no>Cancel</button></div>`;
    draw();
    player.appendChild(box);
    const tick = setInterval(() => {
      if (!document.body.contains(box)) { clearInterval(tick); return; }
      left--;
      if (left <= 0) { clearInterval(tick); step(1); } else draw();
    }, 1000);
    box.onclick = e => {
      if (e.target.closest("[data-go]")) { clearInterval(tick); step(1); }
      else if (e.target.closest("[data-no]")) { clearInterval(tick); box.remove(); }
    };
  });
  video.addEventListener("error", () => {
    if (!video.getAttribute("src")) return;
    const { v, sub } = cur;
    const box = document.createElement("div");
    box.className = "err";
    const local = p.local;
    if (local && !navigator.canShare) { box.innerHTML = `<p>This ${IOS ? "iPhone" : "phone"} could not play the downloaded file (${esc(v.format)}).</p>`; player.appendChild(box); return; }
    box.innerHTML = `<p>This ${IOS ? "iPhone" : "phone"} could not play the ${local ? "downloaded " : ""}file (${esc(v.format)}).</p><button class="btn primary">${ICON.vlc}${local ? "Open in…" : "Open in VLC"}</button>`;
    player.appendChild(box);
    $("button", box).onclick = () => local ? dlAction(local.key, "share") : openVlc(t, d, v, sub);
  });
  video.addEventListener("play", () => {
    // the whole player goes fullscreen (not just the video), so Previous / Next and "Next episode" stay visible
    if (screen.orientation && document.fullscreenElement == null && player.requestFullscreen) {
      player.requestFullscreen().then(() => screen.orientation.lock?.("landscape").catch(() => {})).catch(() => {});
    }
  }, { once: true });
  load(p.v, p.sub);
}

// A subtitle track inside the video is read out of the file on first use (up to a minute or two for older
// files): show how far that is, until the track has loaded.
function watchInnerSub(sub, track) {
  const note = document.createElement("div");
  note.className = "subnote";
  note.textContent = "Reading the subtitles from the video…";
  $(".player", app).appendChild(note);
  let done = false;
  const finish = text => {
    done = true;
    clearInterval(timer);
    if (!text) return note.remove();
    note.textContent = text;
    setTimeout(() => note.remove(), 4000);
  };
  track.addEventListener("load", () => finish(""));
  track.addEventListener("error", () => finish("The subtitles could not be read from the video. VLC shows them."));
  const timer = setInterval(async () => {
    if (done || !note.isConnected) return clearInterval(timer);
    try {
      const st = await fetch(sub.url.replace(/\.vtt(?=\?|$)/, "/state")).then(r => r.json());
      if (!done && st.percent != null) note.textContent = `Reading the subtitles from the video… ${st.percent}%`;
    } catch {}
  }, 2000);
}

/* ------------------------------------------------------------------ VLC */

const VLC_STORE = "https://play.google.com/store/apps/details?id=org.videolan.vlc";
const VLC_APPSTORE = "https://apps.apple.com/app/vlc-media-player/id650377962";
// VLC for iOS: x-callback URL with the stream and an optional subtitle file. When VLC is not installed Safari
// stays on the page (and may say the address is invalid), so offer the App Store after a moment.
function openVlcIos(url, sub) {
  let left = false;
  const gone = () => { left = true; };
  document.addEventListener("visibilitychange", gone, { once: true });
  location.href = `vlc-x-callback://x-callback-url/stream?url=${encodeURIComponent(url)}${sub ? `&sub=${encodeURIComponent(sub)}` : ""}`;
  setTimeout(() => {
    document.removeEventListener("visibilitychange", gone);
    if (left || document.hidden) return;
    const el = document.createElement("div");
    el.className = "sheet";
    el.innerHTML = `<div class="in"><h2>VLC did not open</h2><p>Install VLC for iOS from the App Store, then tap VLC again.</p>
      <a class="btn primary" href="${VLC_APPSTORE}" style="width:100%;justify-content:center;margin-top:8px">Get VLC</a>
      <button class="btn" id="vlcNo" style="width:100%;justify-content:center;margin-top:8px">Close</button></div>`;
    document.body.appendChild(el);
    $("#vlcNo", el).onclick = () => el.remove();
    el.onclick = e => { if (e.target === el) el.remove(); };
  }, 2000);
}
function vlcIntent(url, type, extras) {
  const u = new URL(url);
  const ex = Object.entries(extras).filter(([, v]) => v != null).map(([k, v]) => `S.${k}=${encodeURIComponent(v)};`).join("");
  return `intent://${u.host}${u.pathname}${u.search}#Intent;scheme=${u.protocol.replace(":", "")};package=org.videolan.vlc;` +
    `type=${type};${ex}S.browser_fallback_url=${encodeURIComponent(VLC_STORE)};end`;
}
function openVlc(t, d, v, sub) {
  const title = `${t.title}${v.episode != null ? ` S${String(d.season || "").padStart(2, "0")}E${String(v.episode).padStart(2, "0")}` : ""}`;
  // a track inside the video needs no subtitle file: VLC shows it itself
  const raw = sub && sub.raw ? absUrl(sub.raw) : null;
  if (IOS) return openVlcIos(absUrl(v.stream), raw);
  location.href = vlcIntent(absUrl(v.stream), "video/*", { title, subtitles_location: raw });
}
function openVlcPlaylist(t, d) {
  const url = absUrl(`/api/m/playlist/${d.id}.m3u?base=${encodeURIComponent(location.origin)}${VAULT ? `&x=${encodeURIComponent(VAULT)}` : ""}`);
  if (IOS) return openVlcIos(url, null);
  location.href = vlcIntent(url, "audio/x-mpegurl", { title: `${t.title} season ${d.season || ""}` });
}

/* ------------------------------------------------------------------ Chromecast */

function loadCastSdk() {
  if (!window.isSecureContext) return;               // Chrome only casts from https pages
  if (IOS) return;                                   // the Cast SDK does not run on iOS: AirPlay instead
  window.__onGCastApiAvailable = ok => {
    if (!ok || !window.cast) return;
    const ctx = cast.framework.CastContext.getInstance();
    ctx.setOptions({ receiverApplicationId: chrome.cast.media.DEFAULT_MEDIA_RECEIVER_APP_ID,
                     autoJoinPolicy: chrome.cast.AutoJoinPolicy.ORIGIN_SCOPED });
    S.castReady = true;
    S.player = new cast.framework.RemotePlayer();
    S.ctl = new cast.framework.RemotePlayerController(S.player);
    S.ctl.addEventListener(cast.framework.RemotePlayerEventType.ANY_CHANGE, drawCastBar);
    if (location.hash.startsWith("#/t/")) route();     // show the Cast buttons
  };
  const s = document.createElement("script");
  s.src = "https://www.gstatic.com/cv/js/sender/v1/cast_sender.js?loadCastFramework=1";
  document.head.appendChild(s);
}

async function castVideo(t, d, v, sub) {
  const [ok, why] = castVerdict(v);
  if (ok !== "yes" && !confirm(`The Chromecast ${why}. Try anyway?`)) return;
  const base = store.get("castBase", null) || S.config?.cast_base;
  if (!base) return toast("The server's home-network address is not known. Set it in Settings.", true);
  const ctx = cast.framework.CastContext.getInstance();
  try {
    if (!ctx.getCurrentSession()) await ctx.requestSession();
  } catch (e) { if (e !== "cancel") toast(`Could not connect to the Chromecast (${e})`, true); return; }
  const session = ctx.getCurrentSession();
  const type = { mp4: "video/mp4", m4v: "video/mp4", mov: "video/mp4", webm: "video/webm", mkv: "video/x-matroska" }[v.container] || "video/mp4";
  const info = new chrome.cast.media.MediaInfo(base + v.stream, type);
  const meta = new chrome.cast.media.MovieMediaMetadata();
  meta.title = v.episode != null ? `${t.title} · S${d.season}E${v.episode}` : t.title;
  meta.subtitle = [t.year, t.genre].filter(Boolean).join(" · ");
  if (t.poster) meta.images = [new chrome.cast.Image(t.poster.startsWith("http") ? t.poster : base + t.poster)];
  info.metadata = meta;
  const req = new chrome.cast.media.LoadRequest(info);
  if (sub) {
    const tr = new chrome.cast.media.Track(1, chrome.cast.media.TrackType.TEXT);
    tr.trackContentId = base + sub.url;
    tr.trackContentType = "text/vtt";
    tr.subtype = chrome.cast.media.TextTrackType.SUBTITLES;
    tr.name = sub.label;
    tr.language = sub.lang;
    info.tracks = [tr];
    info.textTrackStyle = new chrome.cast.media.TextTrackStyle();
    info.textTrackStyle.backgroundColor = "#00000000";
    info.textTrackStyle.edgeType = chrome.cast.media.TextTrackEdgeType.DROP_SHADOW;
    info.textTrackStyle.edgeColor = "#000000FF";
    req.activeTrackIds = [1];
  }
  const saved = store.get(posKey(d.id, v.n), null);
  if (saved && saved.t > 60 && confirm(`Resume from ${clock(saved.t)}?`)) req.currentTime = saved.t;
  S.casting = { key: posKey(d.id, v.n), title: meta.title };
  try {
    await session.loadMedia(req);
    toast(`Playing on ${session.getCastDevice().friendlyName}`);
  } catch (e) {
    toast(`The Chromecast could not play it (${e?.code || e}). Try VLC.`, true);
  }
}

function drawCastBar() {
  const p = S.player, bar = $("#castBar");
  const on = p && p.isConnected && p.isMediaLoaded;
  bar.hidden = !on;
  document.body.classList.toggle("casting", !!on);
  if (!on) return;
  if (S.casting && p.duration) {
    if (p.currentTime > p.duration - 90) localStorage.removeItem("cv." + S.casting.key);
    else if (p.currentTime > 30) store.set(S.casting.key, { t: p.currentTime, d: p.duration, at: Date.now() });
  }
  const title = p.mediaInfo?.metadata?.title || S.casting?.title || "Casting";
  if (!$("#castBar .row")) {
    bar.innerHTML = `<div class="row">
        <div class="t"><div id="cbTitle"></div><small id="cbDev"></small></div>
        <button class="icon-btn" id="cbRew" aria-label="Back 10 seconds">${ICON.rew}</button>
        <button class="icon-btn" id="cbPlay" aria-label="Play or pause"></button>
        <button class="icon-btn" id="cbFwd" aria-label="Forward 30 seconds">${ICON.fwd}</button>
        <button class="icon-btn" id="cbStop" aria-label="Stop">${ICON.stop}</button></div>
      <input type="range" id="cbSeek" min="0" max="1000" value="0">
      <div class="time"><span id="cbNow"></span><span id="cbDur"></span></div>`;
    $("#cbPlay").onclick = () => S.ctl.playOrPause();
    $("#cbRew").onclick = () => { p.currentTime = Math.max(0, p.currentTime - 10); S.ctl.seek(); };
    $("#cbFwd").onclick = () => { p.currentTime = Math.min(p.duration, p.currentTime + 30); S.ctl.seek(); };
    $("#cbStop").onclick = () => cast.framework.CastContext.getInstance().endCurrentSession(true);
    const seek = $("#cbSeek");
    seek.oninput = () => { S.seeking = true; $("#cbNow").textContent = clock(seek.value / 1000 * p.duration); };
    seek.onchange = () => { p.currentTime = seek.value / 1000 * p.duration; S.ctl.seek(); S.seeking = false; };
  }
  $("#cbTitle").textContent = title;
  $("#cbDev").textContent = cast.framework.CastContext.getInstance().getCurrentSession()?.getCastDevice().friendlyName || "";
  $("#cbPlay").innerHTML = p.isPaused ? ICON.play : ICON.pause;
  if (!S.seeking) {
    $("#cbSeek").value = p.duration ? Math.round(p.currentTime / p.duration * 1000) : 0;
    $("#cbNow").textContent = clock(p.currentTime);
  }
  $("#cbDur").textContent = clock(p.duration);
}

/* ------------------------------------------------------------------ downloads (kept inside the app) */

// Videos are saved in the page's private storage (OPFS) by dl-worker.js, one at a time, and play from there
// with no connection. The list lives in localStorage ("cv.downloads"). Needs the secure (https) address.
const CAN_DL = window.isSecureContext && !!(navigator.storage && navigator.storage.getDirectory) && typeof Worker !== "undefined";
const DL = {
  list: store.get("downloads", []),
  worker: null, active: null, speed: 0, lastAt: 0, lastDone: 0, wake: null,
  save() { store.set("downloads", this.list.map(({ note, ...x }) => x)); },
  get(key) { return this.list.find(x => x.key === key); },
};
const dlKey = (id, n) => `${id}-${n}`;
async function dlDir() { return (await navigator.storage.getDirectory()).getDirectoryHandle("downloads", { create: true }); }
async function dlFile(name) { return (await (await dlDir()).getFileHandle(name)).getFile(); }

async function startDownload(t, d, v) {
  if (!CAN_DL) { toast("Downloading into the app needs the secure address (https://…ts.net)", true); return; }
  const key = dlKey(d.id, v.n);
  if (DL.get(key)) { location.hash = "#/downloads"; return; }
  try {
    const est = await navigator.storage.estimate();
    const free = (est.quota || 0) - (est.usage || 0);
    if (v.size && free && free < v.size + 200e6) {
      toast(`Not enough room: the video is ${fmtSize(v.size)}, this browser lets CineVault use ${fmtSize(Math.max(0, free))} more`, true);
      return;
    }
    if (navigator.storage.persist) navigator.storage.persist().catch(() => {});
  } catch { /* no estimate: just try */ }
  const ext = (/\.[a-z0-9]{2,4}$/i.exec(v.file || v.name || "") || [".mp4"])[0].toLowerCase();
  const { stream: _s, subs, ...vv } = v;
  const entry = {
    key, item: d.id, n: v.n, tkey: t.key, kind: t.kind, title: t.title, year: t.year,
    label: v.episode != null ? `S${d.season || "?"} E${String(v.episode).padStart(2, "0")}` : [d.quality, d.remark].filter(Boolean).join(" "),
    name: v.name, file: `${key}${ext}`, url: v.stream, size: v.size || 0, done: 0, status: "queued",
    v: vv, subs: (subs || []).map((s, i) => ({ lang: s.lang, label: s.label, forced: s.forced, file: `${key}.s${i}.vtt`, url: s.url })),
    poster: t.poster ? `p-${d.id}.img` : null, posterUrl: t.poster || null, added: Date.now(),
  };
  DL.list.push(entry); DL.save();
  toast(`Downloading ${t.title}${entry.label ? ` (${entry.label})` : ""}`);
  dlPump();
  dlChanged();
}

function dlPump() {
  if (DL.active || !CAN_DL) return;
  const next = DL.list.find(x => x.status === "queued");
  if (!next) { dlWake(false); return; }
  DL.active = next; next.status = "downloading"; next.error = null; DL.save();
  DL.lastAt = Date.now(); DL.lastDone = next.done; DL.speed = 0;
  if (!DL.worker) {
    DL.worker = new Worker("/m/dl-worker.js");
    DL.worker.onmessage = e => dlMessage(e.data);
  }
  dlWake(true);
  DL.worker.postMessage({ cmd: "start", file: next.file, url: next.url, size: next.size,
    extras: [...next.subs.map(s => ({ file: s.file, url: s.url })), ...(next.poster ? [{ file: next.poster, url: next.posterUrl }] : [])] });
}

function dlMessage(m) {
  const x = DL.active;
  if (!x) return;
  if (m.total) x.size = m.total;
  if (m.done != null) x.done = m.done;
  x.note = m.note || null;
  const now = Date.now();
  if (now - DL.lastAt > 1500) {
    const s = (x.done - DL.lastDone) / ((now - DL.lastAt) / 1000);
    DL.speed = DL.speed ? DL.speed * 0.6 + s * 0.4 : s;
    DL.lastAt = now; DL.lastDone = x.done;
  }
  if (m.type === "progress") { if (now - (DL.savedAt || 0) > 5000) { DL.savedAt = now; DL.save(); } dlChanged(x); return; }
  if (m.type === "done") { x.status = "done"; x.doneAt = now; toast(`Downloaded: ${x.title}${x.label ? ` (${x.label})` : ""}`); }
  else if (m.type === "stopped") { if (x.status === "downloading") x.status = "paused"; }
  else if (m.type === "error") { x.status = "error"; x.error = m.message; }
  DL.active = null; DL.save();
  const after = DL.afterStop; DL.afterStop = null;
  if (after) after();
  dlChanged();
  dlPump();
}

function dlStopActive() {
  return new Promise(res => {
    if (!DL.active) { res(); return; }
    DL.afterStop = res;
    DL.worker.postMessage({ cmd: "stop" });
  });
}
async function dlPause(key) {
  const x = DL.get(key);
  if (!x) return;
  if (DL.active === x) { x.status = "paused"; await dlStopActive(); }
  else if (x.status === "queued") { x.status = "paused"; DL.save(); dlChanged(); }
}
function dlResume(key) {
  const x = DL.get(key);
  if (!x || x.status === "done" || x.status === "downloading") return;
  x.status = "queued"; x.error = null; DL.save(); dlPump(); dlChanged();
}
async function dlDelete(key) {
  const x = DL.get(key);
  if (!x) return;
  if (DL.active === x) { x.status = "deleting"; await dlStopActive(); }
  DL.list = DL.list.filter(y => y !== x); DL.save();
  try {
    const dir = await dlDir();
    const names = [x.file, ...x.subs.map(s => s.file)];
    // the poster is shared by every downloaded video of that copy
    if (x.poster && !DL.list.some(y => y.poster === x.poster)) names.push(x.poster);
    for (const n of names) await dir.removeEntry(n).catch(() => {});
  } catch { /* storage gone already */ }
  localStorage.removeItem(`cv.pos.${x.item}.${x.n}`);
  dlChanged();
  dlPump();
}

// keep the screen on while downloading: phones stop a page's downloads when it goes to the background
async function dlWake(on) {
  try {
    if (on && !DL.wake && navigator.wakeLock && document.visibilityState === "visible") {
      DL.wake = await navigator.wakeLock.request("screen");
      DL.wake.addEventListener("release", () => { DL.wake = null; });
    } else if (!on && DL.wake) { await DL.wake.release(); DL.wake = null; }
  } catch { DL.wake = null; }
}
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible" && DL.active) dlWake(true); });

const dlPct = x => x.size ? Math.min(100, x.done / x.size * 100) : 0;
function dlStatusText(x) {
  if (x.status === "done") return `${fmtSize(x.size)} · downloaded`;
  const part = `${fmtSize(x.done) || "0 MB"} of ${fmtSize(x.size) || "?"}`;
  if (x.status === "downloading") {
    if (x.note) return `${part} · ${x.note}`;
    const left = DL.speed > 0 && x.size ? (x.size - x.done) / DL.speed : 0;
    return `${part}${DL.speed > 0 ? ` · ${fmtSize(DL.speed)}/s` : ""}${left ? ` · ${clock(left)} left` : ""}`;
  }
  if (x.status === "queued") return `${part} · waiting`;
  if (x.status === "error") return `${part} · stopped: ${x.error}`;
  return `${part} · paused`;
}

// the Download button on a video, and what it says once the video is in the list
function dlButtonHtml(d, v) {
  if (VAULT) return "";                 // CineVaultX videos are never saved on the phone
  const x = DL.get(dlKey(d.id, v.n));
  if (!CAN_DL && !x) return "";
  if (!x) return `<button class="btn" data-act="dl">${ICON.dl}Download</button>`;
  if (x.status === "done") return `<button class="btn ok" data-act="dlplay">${ICON.check}Downloaded</button>`;
  return `<button class="btn" data-act="dlgo">${ICON.dl}${x.status === "downloading" ? `${Math.floor(dlPct(x))}%` : x.status === "error" ? "Stopped" : x.status === "paused" ? "Paused" : "Waiting"}</button>`;
}

let dlDrawTimer = null;
function dlChanged(x) {
  // repaint whatever shows downloads, at most a few times a second
  if (dlDrawTimer) return;
  dlDrawTimer = setTimeout(() => {
    dlDrawTimer = null;
    const n = DL.list.filter(y => y.status !== "done").length;
    const b = $("#dlBtn");
    if (b) { b.classList.toggle("busy", !!DL.active); b.dataset.n = n || ""; }
    if (location.hash === "#/downloads") drawDownloads();
    $$(".video[data-n]").forEach(el => {
      const d = S.shown, v = d && d.videos[Number(el.dataset.n)];
      const slot = $(".dlslot", el);
      if (v && slot) slot.innerHTML = dlButtonHtml(d, v);
    });
  }, 250);
}

async function renderDownloads() {
  document.title = "Downloads";
  app.innerHTML = `
    <div class="top"><div class="row">
      <a class="icon-btn" href="#/" aria-label="Back">${ICON.back}</a>
      <div class="brand" style="font-size:17px">Downloads</div></div></div>
    <div class="summary" id="dlSum"></div>
    <div id="dlList" class="dl-list"></div>`;
  drawDownloads();
  if (CAN_DL) {
    try {
      const est = await navigator.storage.estimate();
      const persisted = navigator.storage.persisted ? await navigator.storage.persisted() : false;
      S.dlEst = { ...est, persisted };
      drawDownloads();
    } catch { /* fine */ }
  }
}

function drawDownloads() {
  const list = $("#dlList"), sum = $("#dlSum");
  if (!list) return;
  const done = DL.list.filter(x => x.status === "done");
  const est = S.dlEst;
  const used = DL.list.reduce((a, x) => a + (x.done || 0), 0);
  sum.innerHTML = !CAN_DL
    ? `Downloading into the app needs the secure address (https://…ts.net through Tailscale). This page was opened at ${esc(location.origin)}.`
    : `${DL.list.length ? `${done.length} of ${DL.list.length} downloaded · ${fmtSize(used) || "0 MB"} used` : "Nothing downloaded yet"}`
      + (est && est.quota ? ` · ${fmtSize(Math.max(0, est.quota - est.usage))} more allowed` : "")
      + (DL.active ? `<br>Keep CineVault open while it downloads: the phone pauses downloads of a page in the background. They carry on when you come back.` : "")
      + (IOS && !STANDALONE && DL.list.length ? `<br>Safari may clear downloads of a site not opened for 7 days; add CineVault to the Home Screen to keep them.` : "");
  if (!DL.list.length) {
    list.innerHTML = `<div class="empty">Tap <b>Download</b> on a film or episode to save it on this ${IOS ? "iPhone" : "phone"}. It then plays here without a connection.</div>`;
    return;
  }
  // newest first, unfinished on top
  const rows = [...DL.list].sort((a, b) => (a.status === "done") - (b.status === "done") || b.added - a.added);
  list.innerHTML = rows.map(x => {
    const [phone] = phoneVerdict(x.v);
    const busy = x.status === "downloading" || x.status === "queued";
    return `<div class="dl ${x.status}" data-key="${esc(x.key)}">
      <img class="dlp" data-poster="${esc(x.poster || "")}" src="/noposter.jpeg" alt="">
      <div class="dlb">
        <div class="dlt">${esc(x.title)}${x.year ? ` <span>${esc(x.year)}</span>` : ""}</div>
        <div class="dls">${esc([x.label, x.v.format].filter(Boolean).join(" · "))}</div>
        <div class="dls st">${esc(dlStatusText(x))}</div>
        ${x.status !== "done" ? `<div class="seen"><i style="width:${dlPct(x)}%"></i></div>` : seenBar(x.item, x.n)}
        <div class="acts">
          ${x.status === "done" ? `<button class="btn ${phone === "no" ? "dim" : "primary"}" data-a="play">${ICON.play}Play</button>
            ${navigator.canShare ? `<button class="btn" data-a="share" title="Open in VLC or another app">${ICON.vlc}Open in…</button>` : ""}`
            : busy ? `<button class="btn" data-a="pause">${ICON.pause}Pause</button>` : `<button class="btn primary" data-a="resume">${ICON.dl}Resume</button>`}
          <button class="btn" data-a="del">Delete</button>
        </div>
        ${x.status === "done" && phone === "no" ? `<div class="why">This ${IOS ? "iPhone" : "phone"} ${esc(phoneVerdict(x.v)[1])}: use Open in… for VLC.</div>` : ""}
      </div></div>`;
  }).join("") + (done.length > 1 ? `<button class="btn" id="dlAll" style="margin:6px 12px 20px">Delete all downloads</button>` : "");
  $$(".dl", list).forEach(el => {
    const key = el.dataset.key;
    $$("[data-a]", el).forEach(b => b.onclick = () => dlAction(key, b.dataset.a));
  });
  const all = $("#dlAll");
  if (all) all.onclick = async () => {
    if (!confirm(`Delete all ${DL.list.length} downloads (${fmtSize(used)}) from this ${IOS ? "iPhone" : "phone"}?`)) return;
    for (const x of [...DL.list]) await dlDelete(x.key);
  };
  dlPosters(list);
}

async function dlPosters(list) {
  for (const img of $$("img[data-poster]", list)) {
    const name = img.dataset.poster;
    if (!name) continue;
    S.posterUrls = S.posterUrls || {};
    try {
      if (!S.posterUrls[name]) S.posterUrls[name] = URL.createObjectURL(await dlFile(name));
      img.src = S.posterUrls[name];
    } catch { /* not saved */ }
  }
}

async function dlAction(key, a) {
  const x = DL.get(key);
  if (!x) return;
  if (a === "pause") return dlPause(key);
  if (a === "resume") return dlResume(key);
  if (a === "del") {
    if (!confirm(`Delete ${x.title}${x.label ? ` (${x.label})` : ""} from this ${IOS ? "iPhone" : "phone"}?${x.status === "done" ? "" : " The part downloaded so far is deleted too."}`)) return;
    await dlDelete(key); toast("Deleted"); return;
  }
  if (a === "share") {
    try {
      const f = await dlFile(x.file);
      const file = new File([f], x.name || x.file, { type: f.type || "video/*" });
      if (!navigator.canShare({ files: [file] })) throw new Error("This phone cannot hand the file to another app");
      await navigator.share({ files: [file], title: x.title });
    } catch (e) { if (e.name !== "AbortError") toast(e.message, true); }
    return;
  }
  if (a === "play") return dlPlay(x);
}

async function dlPlay(x) {
  let file;
  try { file = await dlFile(x.file); } catch { toast("The downloaded file is gone; delete it and download again", true); return; }
  if (x.size && file.size < x.size) { toast("The download is not complete", true); return; }
  S.blobs = S.blobs || [];
  const src = URL.createObjectURL(file);
  S.blobs.push(src);
  // English subtitles first, as on the title page
  const subs = x.subs.filter(s => s.file);
  let sub = subs.find(s => s.lang === "en" && !s.forced) || null, subSrc = null;
  if (sub) {
    try { subSrc = URL.createObjectURL(await dlFile(sub.file)); S.blobs.push(subSrc); } catch { sub = null; }
  }
  const t = { title: x.title, key: x.tkey, kind: x.kind };
  const d = { id: x.item, season: /^S(\d+)/.exec(x.label || "")?.[1] };
  S.playing = { t, d, v: { ...x.v, n: x.n, stream: src }, sub: sub && { ...sub, url: subSrc }, local: x };
  location.hash = `#/play/${x.item}/${x.n}`;
}

/* ------------------------------------------------------------------ settings and install */

function openSettings() {
  const cfg = S.config || {};
  const base = store.get("castBase", null);
  const el = document.createElement("div");
  el.className = "sheet";
  el.innerHTML = `<div class="in">
    <h2>Settings</h2>
    <div class="label">Connected drives</div>
    <p>${S.drives.length ? S.drives.map(esc).join(", ") : "None"}</p>
    ${IOS ? `<div class="label">iPhone</div>
    <p>Play works for MP4 and MOV files; MKV, AVI and the rest open in VLC for iOS (<a href="${VLC_APPSTORE}">App Store</a>).
      To watch on a TV, start Play and tap AirPlay in the player (Apple TV or an AirPlay TV). Chromecast cannot be used from an iPhone page; VLC for iOS can cast to one from its own player.</p>
    ${STANDALONE ? "" : `<p>Install: in Safari tap Share (the square with an arrow), then <b>Add to Home Screen</b>.</p>`}` : `<div class="label">Chromecast</div>
    ${window.isSecureContext ? "" : `<p style="color:var(--warn)">Casting needs the secure address (https://…ts.net through Tailscale). This page was opened at ${esc(location.origin)}.</p>`}
    <label class="opt"><input type="checkbox" id="hevc" ${S.castHevc ? "checked" : ""}>
      <span>My Chromecast plays 4K and HEVC (x265)<br><small style="color:var(--faint)">Chromecast Ultra or Chromecast with Google TV. Leave off for a regular (1080p) Chromecast.</small></span></label>
    <p style="margin-bottom:6px">The Chromecast fetches videos from the server on the home network at:</p>
    <select id="base">${(cfg.lan || []).map(u => `<option ${u === (base || cfg.cast_base) ? "selected" : ""}>${esc(u)}</option>`).join("")}
      <option value="custom" ${base && !(cfg.lan || []).includes(base) ? "selected" : ""}>Other address…</option></select>
    <input type="text" id="baseCustom" placeholder="http://192.168.1.10:5000" value="${esc(base && !(cfg.lan || []).includes(base) ? base : "")}" style="margin-top:6px" ${base && !(cfg.lan || []).includes(base) ? "" : "hidden"}>`}
    <div class="label">Other</div>
    <p><a href="/">Open the full CineVault</a></p>
    <button class="btn primary" id="done" style="width:100%;justify-content:center;margin-top:8px">Done</button></div>`;
  document.body.appendChild(el);
  const close = () => {
    if (IOS) { el.remove(); return; }
    S.castHevc = $("#hevc", el).checked; store.set("castHevc", S.castHevc);
    const sel = $("#base", el).value;
    const val = sel === "custom" ? $("#baseCustom", el).value.trim().replace(/\/$/, "") : sel;
    store.set("castBase", val && val !== cfg.cast_base ? val : null);
    el.remove();
    S.details = {};
  };
  if ($("#base", el)) $("#base", el).onchange = e => { $("#baseCustom", el).hidden = e.target.value !== "custom"; };
  $("#done", el).onclick = close;
  el.onclick = e => { if (e.target === el) close(); };
}

let installEvent = null;
window.addEventListener("beforeinstallprompt", e => { e.preventDefault(); installEvent = e; showInstall(); });
function showInstall() {
  const b = $("#install");
  if (!b || !installEvent) return;
  b.hidden = false;
  b.onclick = async () => { installEvent.prompt(); await installEvent.userChoice; installEvent = null; b.hidden = true; };
}

/* ------------------------------------------------------------------ CineVaultX
   Double-tap the logo: the phrase opens CineVaultX (its own catalogue and disks, crimson theme). The token lives
   only in this page's memory; double-tapping the CineVaultX logo locks it and reloads into CineVault. Its playback
   positions are kept apart ("xpos.") and its videos cannot be downloaded into the app. */

function brandHtml() {
  return VAULT ? `<img src="/logox.jpeg" alt=""><span>Cine<b>VaultX</b></span>` : `<img src="/m/icon-192.png" alt=""><span>Cine<b>Vault</b></span>`;
}

// two taps within 400 ms (dblclick is unreliable on phones)
function onDoubleTap(el, fn) {
  let last = 0;
  el.addEventListener("click", e => {
    const now = Date.now();
    if (now - last < 400) { last = 0; e.preventDefault(); fn(); } else last = now;
  });
}

function openVaultPrompt() {
  if ($("#cvxTerm")) return $("#cvxTerm input").focus();
  const box = document.createElement("div");
  box.id = "cvxTerm";
  box.className = "cvx-term";
  box.innerHTML = `<div class="cvx-bar"><span></span><span></span><span></span><b>cmd</b><button type="button" aria-label="Close">✕</button></div>
    <div class="cvx-out"></div>
    <div class="cvx-line"><span class="cvx-ps">&gt;</span><input type="text" autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false" data-1p-ignore data-lpignore="true" data-bwignore data-form-type="other" class="masked" enterkeyhint="go" aria-label="Command"></div>`;
  document.body.appendChild(box);
  const out = $(".cvx-out", box), input = $("input", box);
  const say = (text, cls = "") => {
    const line = document.createElement("div");
    line.className = cls;
    line.textContent = text;
    out.appendChild(line);
    out.scrollTop = out.scrollHeight;
  };
  const close = () => box.remove();
  $(".cvx-bar button", box).onclick = close;
  // no <form> and no password field: password managers (1Password, Android autofill) do not offer to save it
  input.onkeydown = async e => {
    if (e.key !== "Enter") return;
    sfx();                                          // sound is allowed from here on
    e.preventDefault();
    const phrase = input.value;
    input.value = "";
    if (!phrase.trim()) return;
    say("> " + "•".repeat(Math.min(phrase.length, 24)), "cvx-echo");
    input.disabled = true;
    try {
      const r = await api("/api/vault/unlock", { method: "POST", body: { phrase } });
      say("I solemnly swear…", "cvx-ok");
      input.blur();
      setTimeout(() => { close(); vaultTransition(() => enterVault(r.token)).then(() => toast("Welcome to CineVaultX")); }, 700);
    } catch (err) {
      say(err.message, "cvx-err");
      input.disabled = false;
      input.focus();
    }
  };
  input.focus();
}

function enterVault(token) {
  VAULT = token;
  Object.assign(S, { titles: null, drives: [], details: {}, q: "", genre: "", minRating: 0, listScroll: 0, shown: null, playing: null });
  document.body.classList.add("vaultx");
  $('meta[name="theme-color"]').content = "#0f0709";
  app.innerHTML = "";
  window.scrollTo(0, 0);
  if (location.hash && location.hash !== "#/") location.hash = "#/";
  else route();
}

// CineVaultX sound effects, made with Web Audio (no files): the vault doors' clank, the bolt's clack, and the
// old-TV "bzzt" when leaving. A page may only make sound after the user acted on it, so sfx() is first called
// from the phrase's Enter key or the logo's double-click.
let SFX_AC = null;
function sfx() {
  try {
    SFX_AC = SFX_AC || new (window.AudioContext || window.webkitAudioContext)();
    if (SFX_AC.state === "suspended") SFX_AC.resume();
  } catch { SFX_AC = null; }
  return SFX_AC;
}
function sfxNoise(ac, secs) {
  const buf = ac.createBuffer(1, Math.ceil(ac.sampleRate * secs), ac.sampleRate), d = buf.getChannelData(0);
  for (let i = 0; i < d.length; i++) d[i] = Math.random() * 2 - 1;
  const src = ac.createBufferSource();
  src.buffer = buf;
  return src;
}
function sfxTone(ac, out, type, f0, f1, t, dur, vol) {
  const o = ac.createOscillator(), g = ac.createGain();
  o.type = type;
  o.frequency.setValueAtTime(f0, t);
  if (f1 !== f0) o.frequency.exponentialRampToValueAtTime(f1, t + dur);
  g.gain.setValueAtTime(vol, t);
  g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
  o.connect(g).connect(out);
  o.start(t);
  o.stop(t + dur + 0.02);
}
// heavy steel doors slamming: a low thud, a burst of grit and a ringing of off-key metal partials
function sfxClank(delay = 0, heavy = true) {
  const ac = sfx();
  if (!ac) return;
  const t = ac.currentTime + delay, out = ac.createGain();
  out.gain.value = heavy ? 0.55 : 0.35;
  out.connect(ac.destination);
  if (heavy) sfxTone(ac, out, "sine", 120, 38, t, 0.45, 1);
  const n = sfxNoise(ac, 0.12), bp = ac.createBiquadFilter(), ng = ac.createGain();
  bp.type = "bandpass"; bp.frequency.value = heavy ? 1800 : 3200; bp.Q.value = 0.9;
  ng.gain.setValueAtTime(heavy ? 0.9 : 0.6, t);
  ng.gain.exponentialRampToValueAtTime(0.0001, t + 0.11);
  n.connect(bp).connect(ng).connect(out);
  n.start(t);
  const base = heavy ? 310 : 820;
  [1, 2.76, 5.40, 8.93, 13.34].forEach((k, i) =>
    sfxTone(ac, out, i ? "sine" : "triangle", base * k, base * k * 0.985, t, (heavy ? 0.9 : 0.35) / (1 + i * 0.5), 0.22 / (1 + i)));
}
// an old TV switching off: an electric buzz that sags, a whine falling away and a click
function sfxBzzt() {
  const ac = sfx();
  if (!ac) return;
  const t = ac.currentTime, out = ac.createGain(), lp = ac.createBiquadFilter();
  out.gain.value = 0.4;
  lp.type = "lowpass"; lp.frequency.setValueAtTime(4000, t); lp.frequency.exponentialRampToValueAtTime(300, t + 0.32);
  lp.connect(out).connect(ac.destination);
  const buzz = ac.createOscillator(), bg = ac.createGain(), trem = ac.createOscillator(), tg = ac.createGain();
  buzz.type = "sawtooth";
  buzz.frequency.setValueAtTime(110, t);
  buzz.frequency.exponentialRampToValueAtTime(45, t + 0.3);
  bg.gain.setValueAtTime(0.0001, t);
  bg.gain.exponentialRampToValueAtTime(0.5, t + 0.015);
  bg.gain.setValueAtTime(0.5, t + 0.18);
  bg.gain.exponentialRampToValueAtTime(0.0001, t + 0.32);
  trem.frequency.value = 38;                          // the rattle of "bzzt"
  tg.gain.value = 0.35;
  trem.connect(tg).connect(bg.gain);
  buzz.connect(bg).connect(lp);
  buzz.start(t); trem.start(t); buzz.stop(t + 0.34); trem.stop(t + 0.34);
  sfxTone(ac, out, "sine", 2400, 140, t + 0.05, 0.27, 0.12);
  const n = sfxNoise(ac, 0.03), ng = ac.createGain();
  ng.gain.setValueAtTime(0.5, t);
  ng.gain.exponentialRampToValueAtTime(0.0001, t + 0.03);
  n.connect(ng).connect(out);
  n.start(t);
}

// Entering CineVaultX: the screen glitches, two vault doors slam shut, a crimson dial spins and unlocks while the
// theme changes behind it ("swap" runs when the doors are closed), then the doors slide open. About 2.8 s.
function vaultTransition(swap) {
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) { swap(); return Promise.resolve(); }
  const ticks = Array.from({ length: 60 }, (_, i) => {
    const a = i * 6 * Math.PI / 180, r1 = i % 5 ? 92 : 86;
    return `<line x1="${100 + r1 * Math.sin(a)}" y1="${100 - r1 * Math.cos(a)}" x2="${100 + 97 * Math.sin(a)}" y2="${100 - 97 * Math.cos(a)}"/>`;
  }).join("");
  const fx = document.createElement("div");
  fx.className = "cvx-fx";
  fx.innerHTML = `<div class="cvx-door l"><i></i></div><div class="cvx-door r"><i></i></div>
    <div class="cvx-seam"></div>
    <div class="cvx-dial">
      <svg viewBox="0 0 200 200" aria-hidden="true">
        <g class="ring r1">${ticks}</g>
        <circle class="ring r2" cx="100" cy="100" r="78"/>
        <circle class="ring r3" cx="100" cy="100" r="66"/>
        <g class="ring r4">${[0, 60, 120, 180, 240, 300].map(d => `<rect x="96" y="22" width="8" height="18" rx="2" transform="rotate(${d} 100 100)"/>`).join("")}</g>
      </svg>
      <div class="cvx-emb"><img src="/logox.jpeg" alt=""></div>
    </div>
    <div class="cvx-msg"></div>
    <div class="cvx-scan"></div>`;
  document.body.appendChild(fx);
  document.body.classList.add("cvx-glitch");
  sfxClank(0.72);                                   // the doors slam shut
  if (navigator.vibrate) setTimeout(() => navigator.vibrate([30, 40, 60]), 720);   // the doors slam
  const msg = $(".cvx-msg", fx), text = "ACCESS GRANTED";
  const wait = ms => new Promise(r => setTimeout(r, ms));
  return (async () => {
    await wait(380); document.body.classList.remove("cvx-glitch");
    await wait(380);                                  // doors shut
    swap();
    for (let i = 1; i <= text.length; i++) { msg.textContent = text.slice(0, i); await wait(45); }
    await wait(650);
    fx.classList.add("open");                         // dial unlocks, doors part
    sfxClank(0, false);                               // the bolt slides back
    await wait(1000);
    fx.remove();
  })();
}

function leaveVault(why) {
  if (!VAULT) return;
  const token = VAULT;
  VAULT = null;
  try { window.cast && cast.framework.CastContext.getInstance().getCurrentSession()?.endSession(true); } catch {}   // stop a CineVaultX video on the TV
  fetch("/api/vault/lock", { method: "POST", headers: { "X-CineVaultX": token } }).catch(() => {});
  if (why) sessionStorage.setItem("cvxNote", why);
  const go = () => location.replace("/m/");          // a fresh page: nothing of the vault stays in memory
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return go();
  // the crimson screen collapses like an old TV switching off; the fresh page flashes back in (backFlash)
  sessionStorage.setItem("cvxBack", "1");
  document.documentElement.classList.add("cvx-leaving");
  sfxBzzt();
  setTimeout(go, 360);
}

// Back from CineVaultX: a white flash fades into CineVault's gold while the page settles. About 0.7 s.
function backFlash() {
  sessionStorage.removeItem("cvxBack");
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const fx = document.createElement("div");
  fx.className = "cv-back";
  fx.innerHTML = `<div class="cv-back-line"></div>`;
  document.body.appendChild(fx);
  document.body.classList.add("cv-back-in");
  setTimeout(() => { fx.remove(); document.body.classList.remove("cv-back-in"); }, 750);
}
if (sessionStorage.getItem("cvxBack")) backFlash();
if (sessionStorage.getItem("cvxNote")) { toast(sessionStorage.getItem("cvxNote")); sessionStorage.removeItem("cvxNote"); }

/* ------------------------------------------------------------------ routing */

async function route() {
  const h = location.hash.slice(1) || "/";
  const parts = h.split("/").filter(Boolean).map(decodeURIComponent);
  if (parts[0] !== "play" && document.fullscreenElement) document.exitFullscreen().catch(() => {});
  if (parts[0] !== "play" && S.blobs) { S.blobs.forEach(u => URL.revokeObjectURL(u)); S.blobs = null; }
  if (parts[0] === "downloads" && !VAULT) return renderDownloads();
  if (parts[0] === "t") return renderTitle(parts[1], parts[2]);
  if (parts[0] === "play") return renderPlayer(parts[1], parts[2]);
  return renderList();
}
window.addEventListener("hashchange", route);
window.addEventListener("scroll", () => { if (!location.hash.startsWith("#/t") && !location.hash.startsWith("#/play")) S.listScroll = window.scrollY; }, { passive: true });

(async () => {
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/m/sw.js", { scope: "/m/" }).catch(() => {});
  try { S.config = await api("/api/m/config"); } catch { S.config = null; }
  loadCastSdk();
  // downloads interrupted by closing the page carry on when the server answers
  DL.list.forEach(x => { if (x.status === "downloading") x.status = "queued"; });
  DL.save();
  if (S.config) dlPump();
  route();
})();
