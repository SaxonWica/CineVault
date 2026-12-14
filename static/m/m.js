/* CineVault mobile: the titles on drives connected now; play them in the phone, in VLC, or on a Chromecast
   (Android) / with AirPlay (iPhone: Safari plays MP4/MOV only, VLC for iOS opens the rest, no Chromecast).
   Hash routes: #/ (list), #/t/<key>[/<item id>] (title), #/play/<item id>/<video n>. */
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
  gear: `<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/></svg>`,
  refresh: `<svg viewBox="0 0 24 24"><path d="M21 12a9 9 0 1 1-2.6-6.4M21 3v6h-6"/></svg>`,
  pause: `<svg viewBox="0 0 24 24"><path d="M6 4h4v16H6zm8 0h4v16h-4z"/></svg>`,
  stop: `<svg viewBox="0 0 24 24"><path d="M6 6h12v12H6z"/></svg>`,
  rew: `<svg viewBox="0 0 24 24"><path d="M11 6v12l-8.5-6zm9 0v12l-8.5-6z"/></svg>`,
  fwd: `<svg viewBox="0 0 24 24"><path d="M13 6v12l8.5-6zM4 6v12l8.5-6z"/></svg>`,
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

async function api(path) {
  const r = await fetch(path, { headers: { Accept: "application/json" } });
  let data = null;
  try { data = await r.json(); } catch { /* not JSON */ }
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
    <div class="p"><img loading="lazy" src="${esc(t.poster || "/noposter.jpeg")}" alt="" onerror="this.src='/noposter.jpeg'">
      ${seasons ? `<span class="badge">${seasons} season${seasons > 1 ? "s" : ""}</span>` : t.copies.length > 1 ? `<span class="badge">${t.copies.length} copies</span>` : ""}
      ${t.rating != null ? `<span class="badge r">★ ${t.rating.toFixed(1)}</span>` : ""}</div>
    <div class="t">${esc(t.title)}</div><div class="y">${esc(t.year || "")}${t.genre ? ` · ${esc(t.genre.split(",")[0])}` : ""}</div></a>`;
}

async function renderList() {
  document.title = "CineVault";
  if (!$(".top", app)) {
    app.innerHTML = `
      <div class="top">
        <div class="row">
          <div class="brand"><img src="/m/icon-192.png" alt=""><span>Cine<b>Vault</b></span></div>
          <button class="icon-btn" id="install" hidden title="Install">⤓</button>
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
    showInstall();
  }
  await refreshList(false);
}

async function refreshList(force) {
  try { await loadTitles(force); } catch (e) {
    $("#summary").textContent = "";
    $("#grid").innerHTML = `<div class="empty">${esc(e.message)}</div>`;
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

function seenBar(id, n) {
  const p = store.get(`pos.${id}.${n}`, null);
  return p && p.d ? `<div class="seen"><i style="width:${Math.min(100, p.t / p.d * 100)}%"></i></div>` : "";
}

function videoHtml(t, d, v) {
  const [phone, phoneWhy] = phoneVerdict(v);
  const [cast, castWhy] = castVerdict(v);
  const ep = v.episode != null ? `<b>E${String(v.episode).padStart(2, "0")}</b>` : "";
  const subs = v.subs.length ? `<select class="subsel" data-subs="${v.n}">
      <option value="-1">No subtitles</option>${v.subs.map((s, i) => `<option value="${i}" ${i === 0 && s.lang === "en" && !s.forced ? "selected" : ""}>${esc(s.label)}</option>`).join("")}</select>` : "";
  const why = [phone !== "yes" && `This phone ${phoneWhy}`, cast !== "yes" && S.castReady && `Chromecast ${castWhy}`].filter(Boolean);
  return `<div class="video" data-n="${v.n}">
    <div class="name">${ep}${esc(v.name)}</div>
    <div class="fmt">${esc(v.format)}${v.size ? ` · ${fmtSize(v.size)}` : ""}${v.audio_tracks > 1 ? " · plays the first sound track" : ""}</div>
    <div class="acts">
      <button class="btn ${phone === "yes" ? "primary" : "dim"}" data-act="play">${ICON.play}Play</button>
      <button class="btn ${phone === "yes" ? "" : "primary"}" data-act="vlc">${ICON.vlc}VLC</button>
      ${S.castReady ? `<button class="btn ${cast === "yes" ? "" : "dim"}" data-act="cast">${ICON.cast}Cast</button>` : ""}
      ${subs}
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
  $$(".video [data-act]").forEach(b => b.onclick = () => {
    const n = Number(b.closest(".video").dataset.n), v = d.videos[n];
    const sel = $(`[data-subs="${n}"]`), si = sel ? Number(sel.value) : -1;
    const sub = si >= 0 ? v.subs[si] : null;
    if (b.dataset.act === "play") play(t, d, v, sub);
    else if (b.dataset.act === "vlc") openVlc(t, d, v, sub);
    else if (b.dataset.act === "cast") castVideo(t, d, v, sub);
  });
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

function renderPlayer(id, n) {
  const p = S.playing;
  if (!p || String(p.d.id) !== String(id) || p.v.n !== Number(n)) { history.back(); return; }
  const { t, d, v, sub } = p;
  const label = `${t.title}${v.episode != null ? ` · S${d.season || "?"}E${v.episode}` : ""}`;
  app.innerHTML = `<div class="player">
    <div class="bar"><a class="icon-btn" href="javascript:history.back()" aria-label="Back">${ICON.back}</a><div class="t">${esc(label)}</div></div>
    <video controls autoplay playsinline x-webkit-airplay="allow" preload="metadata" src="${esc(v.stream)}">
      ${sub ? `<track kind="subtitles" src="${esc(sub.url)}" srclang="${esc(sub.lang)}" label="${esc(sub.label)}" default>` : ""}
    </video></div>`;
  const video = $("video", app), key = `pos.${d.id}.${v.n}`;
  const saved = store.get(key, null);
  let last = 0;
  video.addEventListener("loadedmetadata", () => {
    if (saved && saved.t > 60 && saved.t < video.duration - 120) {
      video.pause();
      const box = document.createElement("div");
      box.className = "resume";
      box.innerHTML = `<button class="btn primary">${ICON.play}Resume from ${clock(saved.t)}</button><button class="btn">Start over</button>`;
      $(".player", app).appendChild(box);
      const [r, s] = $$("button", box);
      r.onclick = () => { video.currentTime = saved.t; video.play(); box.remove(); };
      s.onclick = () => { video.play(); box.remove(); };
    }
  });
  video.addEventListener("timeupdate", () => {
    if (Math.abs(video.currentTime - last) < 5) return;
    last = video.currentTime;
    if (video.duration && video.currentTime > video.duration - 90) localStorage.removeItem("cv." + key);
    else store.set(key, { t: video.currentTime, d: video.duration, at: Date.now() });
  });
  video.addEventListener("error", () => {
    const box = document.createElement("div");
    box.className = "err";
    box.innerHTML = `<p>This ${IOS ? "iPhone" : "phone"} could not play the file (${esc(v.format)}).</p><button class="btn primary">${ICON.vlc}Open in VLC</button>`;
    $(".player", app).appendChild(box);
    $("button", box).onclick = () => openVlc(t, d, v, sub);
  });
  video.addEventListener("play", () => {
    if (screen.orientation && document.fullscreenElement == null) {
      video.requestFullscreen?.().then(() => screen.orientation.lock?.("landscape").catch(() => {})).catch(() => {});
    }
  }, { once: true });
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
  if (IOS) return openVlcIos(absUrl(v.stream), sub ? absUrl(sub.raw) : null);
  location.href = vlcIntent(absUrl(v.stream), "video/*", { title, subtitles_location: sub ? absUrl(sub.raw) : null });
}
function openVlcPlaylist(t, d) {
  const url = absUrl(`/api/m/playlist/${d.id}.m3u?base=${encodeURIComponent(location.origin)}`);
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
  const saved = store.get(`pos.${d.id}.${v.n}`, null);
  if (saved && saved.t > 60 && confirm(`Resume from ${clock(saved.t)}?`)) req.currentTime = saved.t;
  S.casting = { key: `pos.${d.id}.${v.n}`, title: meta.title };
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

/* ------------------------------------------------------------------ routing */

async function route() {
  const h = location.hash.slice(1) || "/";
  const parts = h.split("/").filter(Boolean).map(decodeURIComponent);
  if (parts[0] !== "play" && document.fullscreenElement) document.exitFullscreen().catch(() => {});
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
  route();
})();
