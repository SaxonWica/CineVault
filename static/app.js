/* CineVault front end: hash-routed single page, no build step. */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const view = $("#view");

const KIND_LABEL = { movie: "Movie", series: "Series", anime: "Anime", short: "Short", documentary: "Documentary", music: "Music", other: "Other", jav: "JAV" };
// Kinds with seasons and episodes; anime behaves as a series (a film or OVA without a season is a one-entry series).
const isSeriesKind = k => k === "series" || k === "anime";
// The film's language as the collection writes it ("KR" after the year), same list as scanner.LANG_CODES.
const LANG_NAMES = { KR: "Korean", CN: "Chinese", HK: "Cantonese", TW: "Taiwanese", JP: "Japanese", ID: "Indonesian",
  TH: "Thai", PH: "Filipino", VN: "Vietnamese", MY: "Malay", IN: "Indian", HI: "Hindi", FR: "French", IT: "Italian",
  ITA: "Italian", DE: "German", SP: "Spanish", ES: "Spanish", PT: "Portuguese", BR: "Portuguese", NL: "Dutch",
  DN: "Danish", DK: "Danish", SW: "Swedish", SE: "Swedish", NO: "Norwegian", FI: "Finnish", RU: "Russian",
  PL: "Polish", TR: "Turkish", AR: "Arabic", IR: "Persian", GR: "Greek", HU: "Hungarian", CZ: "Czech",
  IS: "Icelandic", EN: "English" };
const langName = code => code ? (LANG_NAMES[String(code).toUpperCase()] || code) : "";
// Subtitles as the catalogue writes them: "EN", "EN, ID", or NoSub (searched for, none exist).
const isNoSub = v => /^no ?subs?$/i.test(String(v || "").trim());
const subsHtml = v => !v ? "" : isNoSub(v) ? `<span class="chip warn" title="Searched for subtitles: none available">NoSub</span>` : esc(v);
const langHtml = v => v ? `<span title="${esc(langName(v))}">${esc(v)}</span>` : "";
const META_LABEL = { pending: "Not fetched", matched: "Matched", suspect: "Doubtful match", not_found: "No match", ignored: "Ignored" };

const state = { facets: null, drives: [], settings: null };

/* ---------------------------------------------------------------- helpers */

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// Decimal units, the same way drive makers label capacity (a "4TB" drive = 4,000,000,000,000 bytes).
function fmtBytes(b, digits = 1) {
  if (b == null) return "—";
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  let i = 0, n = Number(b);
  while (n >= 1000 && i < units.length - 1) { n /= 1000; i++; }
  return `${n.toFixed(i >= 3 ? digits : 0)} ${units[i]}`;
}

const fmtInt = n => (n ?? 0).toLocaleString();

// CineVaultX: the unlock token, kept only in this page's memory (reloading or revisiting the site leaves the vault).
let VAULT = null;
const vaultUrl = u => VAULT ? `${u}${u.includes("?") ? "&" : "?"}x=${encodeURIComponent(VAULT)}` : u;

async function api(path, opts = {}) {
  const init = { ...opts, headers: { ...(opts.headers || {}) } };
  if (VAULT) init.headers["X-CineVaultX"] = VAULT;
  if (opts.body && typeof opts.body !== "string") {
    init.body = JSON.stringify(opts.body);
    init.headers["Content-Type"] = "application/json";
  }
  const res = await fetch(path, init);
  if (res.status === 204) return null;
  let data = null;
  try { data = await res.json(); } catch { /* non-JSON */ }
  if (!res.ok) {
    const err = new Error((data && data.error) || `${res.status} ${res.statusText}`);
    err.data = data;
    err.status = res.status;
    if (VAULT && data && data.vault_locked) leaveVault("CineVaultX was locked (the server restarted, or it sat unused for 8 hours).");
    throw err;
  }
  return data;
}

function toast(msg, kind = "") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  $("#toasts").appendChild(el);
  setTimeout(() => el.remove(), kind === "err" ? 6000 : 3500);
}

function debounce(fn, ms) {
  let t;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}

function hue(str) {
  let h = 0;
  for (const c of String(str)) h = (h * 31 + c.charCodeAt(0)) % 360;
  return h;
}

function usageClass(used, cap) {
  if (!cap) return "";
  const p = used / cap;
  return p > 1 ? "over" : p > 0.92 ? "warn" : "";
}

// Drive usage bar: the fill is a slice of one green → yellow → red gradient spanning the whole bar, so a nearly
// empty drive shows only green and a nearly full one runs into red. Over capacity: solid red.
function usageBar(used, cap, cls = "") {
  const pct = cap ? Math.min(100, (used / cap) * 100) : 0;
  const spread = pct > 0 ? `background-size:${(10000 / pct).toFixed(1)}% 100%` : "";
  return `<div class="bar heat ${usageClass(used, cap)} ${cls}"><i style="width:${pct.toFixed(1)}%;${spread}"></i></div>`;
}

// Whole percent used; 100 only when the drive is really full (99.85 % with 6 GB free shows 99).
function usagePct(used, cap) {
  const p = Math.round(used / cap * 100);
  return used < cap ? Math.min(p, 99) : p;
}

// The colour of a usage share on the same scale (0 → green, 0.5 → yellow, 1 → red), for the percentage text.
function usageColor(used, cap) {
  const p = Math.max(0, Math.min(1, used / cap));
  return `hsl(${Math.round(130 * (1 - p))} 62% 56%)`;
}

function parseHash() {
  const raw = location.hash.replace(/^#\/?/, "");
  const [path, query = ""] = raw.split("?");
  return { parts: path.split("/").filter(Boolean).map(decodeURIComponent), params: new URLSearchParams(query) };
}

function go(path, params) {
  const q = params && [...params].length ? `?${params}` : "";
  location.hash = `#/${path}${q}`;
}

/* ---------------------------------------------------------------- poster card */

function posterHtml(it, { tags = true, lazy = true } = {}) {
  // no poster (or a dead link, which removes the <img>): the "no poster" picture underneath shows
  const ph = `<div class="ph" role="img" aria-label="No poster for ${esc(it.title)}"></div>`;
  // a JAV cover from jav.guru is the whole sleeve (back left, front right): the card shows its front
  const front = /\/posters\/jav-(?!FC2)/.test(it.poster || "") ? ' class="sleeve"' : "";
  const img = it.poster ? `<img${front} ${lazy ? 'loading="lazy"' : ""} src="${esc(it.poster)}" alt="" onerror="this.remove()">` : "";
  let extra = "";
  if (tags) {
    const x = [];
    if (it.remark && it.remark.startsWith("3D") && !it.film_copies) x.push(`<span>3D</span>`);
    if (it.audio && it.audio.toUpperCase() !== "EN") x.push(`<span class="lang" title="${esc(langName(it.audio))}">${esc(it.audio)}</span>`);
    if (isNoSub(it.subtitle)) x.push(`<span class="nosub" title="No subtitles available">NoSub</span>`);
    if (it.series_key) x.push(`<span class="copies" title="${it.group_count} entries">${it.group_count}</span>`);
    else if (it.other_copies && !it.film_copies) x.push(`<span class="copies" title="You have ${it.other_copies} other cop${it.other_copies > 1 ? "ies" : "y"}">×${it.other_copies + 1}</span>`);
    const q = it.film_copies ? filmVersions(it).join(" · ") : !it.series_key && it.quality;
    extra = `${x.length ? `<div class="x-tag">${x.join("")}</div>` : ""}
      ${q ? `<div class="q-tag">${esc(q)}</div>` : ""}
      ${it.series_key || it.film_copies ? `<div class="drive-tag">${esc(groupDrives(it))}</div>` : it.drive ? `<div class="drive-tag">${esc(it.drive)}</div>` : ""}`;
  }
  return `<div class="poster">${ph}${img}${extra}</div>`;
}

// A series shown as one entry in the library (all its seasons): ranges of seasons and drives.
function groupSeasons(it) {
  const a = it.group_season_min, b = it.group_season_max;
  if (a == null) return `${it.group_count} parts`;
  return a === b ? `Season ${a} · ${it.group_count} parts` : `Seasons ${a}–${b}`;
}
// The versions of a film shown as one card: "TrueHD", "2160p", "3D" or the quality of a regular copy.
const versionLabel = c => c.remark && c.remark.startsWith("3D") ? "3D" : c.remark && c.remark.startsWith("TrueHD") ? "TrueHD"
  : c.quality === "2160p" ? "2160p" : c.quality || c.remark || "?";
const filmVersions = it => [...new Set(it.film_copies.map(versionLabel))];
const filmCopiesText = it => {
  const v = filmVersions(it);
  return v.length > 1 ? `${it.film_copies.length} versions` : `${it.film_copies.length} copies`;
};
const groupDrives = it => it.group_drive_min === it.group_drive_max ? (it.group_drive_min || "") : `${it.group_drive_min} – ${it.group_drive_max}`;

// Library: a title whose drive (any copy's or season's) is connected now can be played; it gets a green frame.
// Cards and rows carry their drives in data-on-drives so the 30 s mounted check updates them.
const itemDrives = it => it.film_copies ? [...new Set(it.film_copies.map(c => c.drive).filter(Boolean))]
  : it.group_drives && it.group_drives.length ? it.group_drives : it.drive ? [it.drive] : [];
function availAttr(it) {
  if (!state.libAvail) return "";
  const ds = itemDrives(it);
  const on = ds.filter(d => (state.mounted || {})[d]);
  return ` data-on-drives="${esc(ds.join("|"))}"${on.length ? ` data-avail="${esc(on.join(", "))}"` : ""}`;
}

// "id" -> "Indonesian" (TMDB's ISO 639-1 language codes)
function languageOf(code) {
  try { return new Intl.DisplayNames(["en"], { type: "language" }).of(code) || code; } catch { return code; }
}

// The film's other name: its original-language title when the catalogue shows another, else IMDb's English
// title when the catalogue uses the original ("Ada Apa Dengan Cinta" -> "What's Up with Cinta?").
function otherName(it, shown = it.title) {
  const o = it.original_title, e = it.imdb_title, s = db_norm(shown || "");
  if (o && db_norm(o) !== s && db_norm(o) !== db_norm(e || "")) return o;
  if (o && e && db_norm(o) === s && db_norm(e) !== s) return e;
  return "";
}

function cardHtml(it) {
  const alt = otherName(it);
  const r = [];
  if (it.imdb_rating != null) r.push(`<span class="rate imdb">${it.imdb_rating.toFixed(1)}</span>`);
  if (it.rt_rating != null) r.push(`<span class="rate rt">${it.rt_rating}%</span>`);
  if (it.series_key) return `<div class="card series-group" data-series="${esc(it.series_key)}"${availAttr(it)} title="${esc(it.title)}: ${it.group_count} entries">
    ${posterHtml(it)}
    <div class="t">${esc(it.title)}</div>
    <div class="y"><span>${esc(groupSeasons(it))}</span>${r.join("")}</div>
  </div>`;
  return `<div class="card" data-id="${it.id}"${availAttr(it)} title="${esc(it.title)}${alt ? ` / ${esc(alt)}` : ""}">
    ${posterHtml(it)}
    <div class="t">${esc(it.title)}</div>
    <div class="y"><span>${it.season || it.episodes ? esc(seasonText(it)) : esc(it.year ?? "—")}${it.film_copies ? ` · ${filmCopiesText(it)}` : ""}</span>${r.join("")}</div>
  </div>`;
}

function bindCards(root, onSeries) {
  root.addEventListener("click", e => {
    const group = e.target.closest("[data-series]");
    if (group && onSeries) return onSeries(group.dataset.series);
    const card = e.target.closest("[data-id]");
    if (card && !e.target.closest("input,button,a")) openItem(Number(card.dataset.id));
  });
}

/* ---------------------------------------------------------------- shared data */

async function loadFacets(force = false) {
  if (!state.facets || force) state.facets = await api("/api/facets");
  return state.facets;
}

async function loadDrives() {
  state.drives = await api("/api/drives");
  renderSideDrives();
  return state.drives;
}

// Drives connected to the computer running CineVault ({label: root}), checked every 30 s while the page is open.
state.mounted = {};
async function loadMounted() {
  try { state.mounted = await api("/api/drives/mounted"); } catch { return; }
  markMounted();
}
function markMounted(root = document) {
  $$("[data-drive]", root).forEach(el => {
    const at = state.mounted[el.dataset.drive];
    el.classList.toggle("mounted", !!at);
    if (at) el.title = `Connected at ${at}`;
    else if (el.title.startsWith("Connected at")) el.title = "";
  });
  $$("[data-on-drives]", root).forEach(el => {
    const on = el.dataset.onDrives.split("|").filter(d => d && state.mounted[d]);
    if (on.length) el.dataset.avail = on.join(", ");
    else el.removeAttribute("data-avail");
  });
}
setInterval(() => { if (!document.hidden) loadMounted(); }, 30000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) loadMounted(); });

function renderSideDrives() {
  const { parts } = parseHash();
  const active = parts[0] === "drive" ? parts[1] : null;
  const discs = state.drives.filter(d => d.media === "disc");
  $("#sideDrives").innerHTML = state.drives.filter(d => d.media !== "disc").map(d => `
    <a href="#/drive/${encodeURIComponent(d.label)}" data-drive="${esc(d.label)}" class="${d.label === active ? "active" : ""} ${["retired", "failed"].includes(d.status) ? "inactive" : ""} ${state.mounted[d.label] ? "mounted" : ""}" title="${esc(state.mounted[d.label] ? `Connected at ${state.mounted[d.label]}` : DRIVE_STATUS[d.status] || "")}">
      <div class="row"><span>${esc(d.label)}</span><span class="faint num">${fmtInt(d.items)}</span></div>
      ${usageBar(d.used_bytes, d.capacity_bytes)}
    </a>`).join("") + (discs.length ? `
    <a href="#/discs" class="${parts[0] === "discs" || (active && discs.some(d => d.label === active)) ? "active" : ""}">
      <div class="row"><span>Discs</span><span class="faint num">${fmtInt(discs.length)}</span></div></a>` : "");
}

function refreshAfterChange() {
  loadDrives();
  loadFacets(true);
}

/* ---------------------------------------------------------------- home */

async function renderHome() {
  view.innerHTML = `<div class="loading">Loading…</div>`;
  const [s, drives, settings] = await Promise.all([api("/api/stats"), loadDrives(), api("/api/settings")]);
  const cap = drives.reduce((a, d) => a + (d.capacity_bytes || 0), 0);
  const kinds = Object.fromEntries(s.by_kind.map(k => [k.kind, k.n]));
  const metaPct = s.items ? Math.round((s.matched / s.items) * 100) : 0;

  view.innerHTML = `
    <div class="page-head"><div><h1>Your vault</h1>
      <div class="sub">${fmtInt(s.items)} titles across ${s.drives} drives</div></div></div>

    ${!settings.omdb_api_key_set ? `
      <div class="card-panel lookup"><h2>Get posters, plots and ratings</h2>
      <p>Add a free OMDb API key in Settings to pull movie information, IMDb ratings and Rotten Tomatoes scores for your catalogue.</p>
      <a class="btn primary" href="#/settings">Open settings</a></div>` : s.pending > 0 ? `
      <div class="card-panel lookup"><h2>${fmtInt(s.pending)} titles have no movie information yet</h2>
      <p>Fetch posters, plots and ratings for them from IMDb in the background.</p>
      <a class="btn primary" href="#/settings">Fetch movie info</a></div>` : ""}

    <div class="tiles">
      <div class="tile"><div class="k">Titles</div><div class="v">${fmtInt(s.items)}</div>
        <div class="s">${fmtInt(kinds.movie || 0)} movies · ${fmtInt(kinds.documentary || 0)} docs · ${fmtInt((kinds.short || 0) + (kinds.series || 0))} shorts & series</div></div>
      <div class="tile"><div class="k">Stored</div><div class="v">${fmtBytes(s.bytes)}</div>
        <div class="s">of ${fmtBytes(cap, 0)} total capacity</div></div>
      <div class="tile"><div class="k">Drives</div><div class="v">${s.drives}</div>
        <div class="s">${fmtBytes(Math.max(cap - s.bytes, 0))} free in total</div></div>
      <div class="tile lookup"><div class="k">Movie info</div><div class="v">${metaPct}%</div>
        <div class="s">${fmtInt(s.matched)} matched · ${fmtInt(s.not_found)} no match</div></div>
      ${s.suspect ? `<a class="tile lookup" href="#/review"><div class="k">Doubtful matches</div><div class="v">${fmtInt(s.suspect)}</div><div class="s">Check and confirm them side by side</div></a>` : ""}
      ${s.action_plans ? `<a class="tile" href="#/library?has_action=1&sort=drive"><div class="k">Action plans</div><div class="v">${s.action_plans}</div><div class="s">Items marked to move or delete</div></a>` : ""}
    </div>

    <div class="section">
      <div class="section-head"><h2>Drives</h2><a href="#/drives">See all</a></div>
      <div class="drive-grid">${drives.filter(d => d.media !== "disc").map(driveCard).join("")}</div>
    </div>

    ${s.top_rated.length ? `<div class="section">
      <div class="section-head"><h2>Highest rated in your vault</h2><a href="#/library?sort=imdb&order=desc">See all</a></div>
      <div class="row-scroll" id="topRow">${s.top_rated.map(cardHtml).join("")}</div></div>` : ""}

    <div class="section">
      <div class="section-head"><h2>Recently added</h2><a href="#/library?sort=added&order=desc">See all</a></div>
      <div class="row-scroll" id="recentRow">${s.recent.map(cardHtml).join("")}</div>
    </div>`;
  $$(".row-scroll", view).forEach(bindCards);
  bindDriveCards(view);
}

/* ---------------------------------------------------------------- drives */

function driveCard(d) {
  const free = (d.capacity_bytes || 0) - d.used_bytes;
  const over = d.capacity_bytes && free < 0;
  const kinds = [["movies", "movies"], ["documentaries", "docs"], ["series", "series"], ["anime", "anime"], ["shorts", "shorts"], ["others", "other"]]
    .filter(([k]) => d[k]).map(([k, l]) => `<span class="chip"><b>${fmtInt(d[k])}</b> ${l}</span>`).join("");
  const at = state.mounted[d.label];
  return `<div class="drive-card ${["retired", "failed"].includes(d.status) ? "inactive" : ""} ${at ? "mounted" : ""}" data-drive="${esc(d.label)}" ${at ? `title="Connected at ${esc(at)}"` : ""}>
    <div class="top">
      <div class="drive-icon"><svg viewBox="0 0 24 24"><rect x="3" y="6" width="18" height="12" rx="2"/><circle cx="17" cy="12" r="1.3"/><path d="M6 12h6"/></svg></div>
      <div style="flex:1;min-width:0"><div class="label">${esc(d.label)} ${statusChip(d.status)}</div>
        <div class="faint">${fmtInt(d.items)} titles${d.location ? ` · ${esc(d.location)}` : ""}</div></div>
      ${d.capacity_bytes ? `<div class="usage-pct" style="color:${usageColor(d.used_bytes, d.capacity_bytes)}"
        title="${fmtBytes(d.used_bytes)} of ${fmtBytes(d.capacity_bytes, 1)} used">${usagePct(d.used_bytes, d.capacity_bytes)}%<span>used</span></div>` : ""}
    </div>
    ${usageBar(d.used_bytes, d.capacity_bytes)}
    <div class="meta"><span>${fmtBytes(d.used_bytes)} used</span>
      <span>${d.capacity_bytes ? (over ? `<span class="over-note">${fmtBytes(-free)} over capacity</span>` : `${fmtBytes(free)} free`) : "capacity unknown"}</span></div>
    <div class="kinds">${kinds}${d.action_plans ? `<span class="chip warn">${d.action_plans} to move</span>` : ""}</div>
  </div>`;
}

function bindDriveCards(root) {
  markMounted(root);
  $$(".drive-card", root).forEach(el => el.addEventListener("click", () => go(`drive/${encodeURIComponent(el.dataset.drive)}`)));
}

const DRIVE_STATUS = { active: "Active", spare: "Spare", retired: "Retired", failed: "Failed" };

function statusChip(s) {
  if (!s || s === "active") return "";
  return `<span class="chip status-${esc(s)}">${esc(DRIVE_STATUS[s] || s)}</span>`;
}

const MEDIA_LABEL = { hdd: "Hard drive", disc: "Disc" };

// One season (or part of it) on a disc, e.g. "Season 3 · ep 13-24".
const seasonText = it => [it.season && (/^\d+$/.test(it.season) ? `Season ${it.season}` : it.season), it.episodes && (/[a-z]/i.test(it.episodes) ? it.episodes : `ep ${it.episodes}`)].filter(Boolean).join(" · ");

async function renderDiscs() {
  view.innerHTML = `<div class="loading">Loading…</div>`;
  const discs = (await loadDrives()).filter(d => d.media === "disc");
  view.innerHTML = `
    <a class="back-link" href="#/drives"><svg viewBox="0 0 24 24"><path d="M15 18l-6-6 6-6"/></svg>All hard drives</a>
    <div class="page-head"><div><h1>Discs</h1>
      <div class="sub">${fmtInt(discs.length)} discs · ${fmtInt(discs.reduce((a, d) => a + d.items, 0))} entries</div></div>
      <div class="inline">
        <input type="search" class="plain" id="discFilter" placeholder="Filter by disc or title" style="width:240px">
        ${discs.length ? `<button class="btn small danger" id="discDeleteAll">Delete all discs…</button>` : ""}</div></div>
    ${discs.length ? `<div class="disc-grid">${discs.map(d => `
      <a class="disc-card ${["retired", "failed"].includes(d.status) ? "inactive" : ""}" href="#/drive/${encodeURIComponent(d.label)}"
         data-t="${esc((d.label + " " + d.contents.map(c => c.title).join(" ")).toLowerCase())}">
        <div class="row" style="justify-content:space-between"><b>${esc(d.label)}</b>${statusChip(d.status)}</div>
        ${d.contents.map(c => `<div class="disc-line"><span>${esc(c.title)}</span><span class="faint">${esc(seasonText(c))}</span></div>`).join("") || `<div class="faint">Empty</div>`}
        ${d.notes ? `<div class="faint" style="font-size:12px">${esc(d.notes)}</div>` : ""}
      </a>`).join("")}</div>` : `<div class="empty"><h2>No discs</h2><p>Discs come from the Series sheet of the spreadsheet import.</p></div>`}`;
  const del = $("#discDeleteAll");
  if (del) del.onclick = async () => {
    const n = discs.reduce((a, d) => a + d.items, 0);
    if (!confirm(`Delete all ${discs.length} discs and the ${n} entries on them from the catalogue?

This cannot be undone. Your hard drives and their titles are not affected, and the spreadsheet import will no longer bring the Series sheet back.`)) return;
    del.disabled = true;
    try {
      const r = await api("/api/discs/delete_all", { method: "POST" });
      toast(`Deleted ${r.discs} discs and ${r.entries} entries`, "ok");
      refreshAfterChange();
      go("drives");
    } catch (e) { toast(e.message, "err"); del.disabled = false; }
  };
  const f = $("#discFilter");
  if (f) f.oninput = () => {
    const q = f.value.toLowerCase();
    $$(".disc-card", view).forEach(el => el.style.display = el.dataset.t.includes(q) ? "" : "none");
  };
}

async function renderDrives() {
  view.innerHTML = `<div class="loading">Loading…</div>`;
  const all = await loadDrives();
  const discs = all.filter(d => d.media === "disc");
  const drives = all.filter(d => d.media !== "disc");
  const mode = parseHash().params.get("view") || localStorage.getItem("cv.drivesView") || "cards";
  const inUse = drives.filter(d => !["retired", "failed"].includes(d.status));
  const used = drives.reduce((a, d) => a + d.used_bytes, 0);
  const cap = inUse.reduce((a, d) => a + (d.capacity_bytes || 0), 0);
  view.innerHTML = `
    <div class="page-head"><div><h1>Drives</h1>
      <div class="sub">${drives.length} drives${drives.length !== inUse.length ? ` (${drives.length - inUse.length} retired or failed)` : ""} · ${fmtBytes(used)} used of ${fmtBytes(cap, 0)}${
        discs.length ? ` · <a href="#/discs">${fmtInt(discs.length)} discs</a>` : ""}</div></div>
      <div class="inline">
        <div class="seg"><button data-dv="cards" class="${mode === "cards" ? "on" : ""}">Cards</button><button data-dv="manage" class="${mode === "manage" ? "on" : ""}">Manage</button></div>
        <a class="btn" href="#/scan">Scan drive</a>
        <button class="btn primary" id="newDrive"><svg viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></svg>Add drive</button>
      </div></div>
    <div id="drivesBody"></div>`;
  $$("[data-dv]", view).forEach(b => b.onclick = () => { localStorage.setItem("cv.drivesView", b.dataset.dv); go("drives", new URLSearchParams({ view: b.dataset.dv })); });
  $("#newDrive").onclick = () => editDrive(null);
  const body = $("#drivesBody");
  if (mode === "cards") {
    body.innerHTML = `<div class="drive-grid">${drives.map(driveCard).join("")}</div>
      ${discs.length ? `<p class="faint" style="margin-top:16px">Plus ${fmtInt(discs.length)} discs (DVDs from the old DivX sheets): <a href="#/discs">view discs</a>.
        The Manage view lists drives and discs together.</p>` : ""}`;
    bindDriveCards(body);
    return;
  }
  body.innerHTML = `<div class="table-wrap"><table class="drive-table">
    <thead><tr><th>Label</th><th>Type</th><th>Status</th><th>Capacity</th><th>Used</th><th style="width:140px"></th><th>Free</th><th>Titles</th>
      <th>Brand / model</th><th>Serial no.</th><th>Purchased</th><th>Location</th><th>Notes</th><th></th></tr></thead>
    <tbody>${all.map(d => {
      const free = d.capacity_bytes ? d.capacity_bytes - d.used_bytes : null;
      return `<tr data-drive="${esc(d.label)}">
        <td class="drive-cell"><a href="#/drive/${encodeURIComponent(d.label)}">${esc(d.label)}</a></td>
        <td>${MEDIA_LABEL[d.media] || ""}</td>
        <td>${statusChip(d.status) || `<span class="chip">Active</span>`}</td>
        <td class="num">${d.capacity_bytes ? fmtBytes(d.capacity_bytes, 1) : "—"}</td>
        <td class="num">${fmtBytes(d.used_bytes)}</td>
        <td>${usageBar(d.used_bytes, d.capacity_bytes)}</td>
        <td class="num ${free != null && free < 0 ? "over-note" : ""}">${free == null ? "—" : free < 0 ? `−${fmtBytes(-free)}` : fmtBytes(free)}</td>
        <td class="num">${fmtInt(d.items)}</td>
        <td>${esc([d.brand, d.model].filter(Boolean).join(" "))}</td>
        <td>${esc(d.serial ?? "")}</td>
        <td>${esc(d.purchased ?? "")}</td>
        <td>${esc(d.location ?? "")}</td>
        <td class="notes-cell">${esc(d.notes ?? "")}</td>
        <td><div class="inline" style="flex-wrap:nowrap">
          <button class="btn small" data-do="edit">Edit</button>
          <button class="btn small" data-do="move" ${d.items ? "" : "disabled"} title="Move every title on this drive to another drive">Move titles</button>
          <button class="btn small danger" data-do="delete">Delete</button></div></td>
      </tr>`;
    }).join("")}</tbody></table></div>
    <p class="faint" style="margin-top:12px">Retired and failed drives stay in the list for your records but are not counted in the total capacity.
    Use <b>Move titles</b> after copying an old drive onto a new one.</p>`;
  body.addEventListener("click", e => {
    const b = e.target.closest("[data-do]");
    if (!b) return;
    const d = all.find(x => x.label === b.closest("tr").dataset.drive);
    if (b.dataset.do === "edit") editDrive(d);
    else if (b.dataset.do === "move") moveDrive(d);
    else if (b.dataset.do === "delete") deleteDrive(d);
  });
}

function driveOptions(exclude) {
  return state.drives.filter(x => x.label !== exclude).map(x => `<option value="${esc(x.label)}">`).join("");
}

function moveDrive(d) {
  const m = modal(`
    <div class="modal-body">
      <h2>Move all titles from ${esc(d.label)}</h2>
      <p class="muted" style="margin:8px 0 16px">Updates the catalogue only. It changes which drive ${fmtInt(d.items)} titles (${fmtBytes(d.used_bytes)}) are recorded on. Copy the files yourself first.
      "Move to" action plans that point at the new drive are cleared.</p>
      <div class="form-grid">
        <div class="field"><label>Move to drive</label><input type="text" name="target" list="dl-mv" placeholder="Existing or new label">
          <datalist id="dl-mv">${driveOptions(d.label)}</datalist><div class="hint">A new label creates the drive.</div></div>
        <div class="field" style="align-self:center"><label class="inline"><input type="checkbox" name="retire" checked> Mark ${esc(d.label)} as retired afterwards</label></div>
      </div>
    </div>
    <div class="modal-foot"><button class="btn" data-act="cancel">Cancel</button><button class="btn primary" data-act="go">Move titles</button></div>`, { narrow: true });
  m.on("cancel", m.close);
  m.on("go", async b => {
    const target = $("[name=target]", m.el).value.trim();
    if (!target) return toast("Choose a drive to move to", "err");
    b.disabled = true;
    try {
      const r = await api(`/api/drives/${encodeURIComponent(d.label)}/move`, { method: "POST", body: { target, retire: $("[name=retire]", m.el).checked } });
      m.close();
      toast(`Moved ${fmtInt(r.moved)} titles from ${d.label} to ${target}`, "ok");
      refreshAfterChange();
      route();
    } catch (e) { toast(e.message, "err"); b.disabled = false; }
  });
}

function afterDriveDelete() {
  refreshAfterChange();
  if (parseHash().parts[0] === "drive") go("drives"); else route();
}

function deleteDrive(d) {
  if (!d.items) {
    if (!confirm(`Delete drive ${d.label} from the list?`)) return;
    api(`/api/drives/${encodeURIComponent(d.label)}`, { method: "DELETE" })
      .then(() => { toast(`Deleted ${d.label}`, "ok"); afterDriveDelete(); })
      .catch(e => toast(e.message, "err"));
    return;
  }
  const n = fmtInt(d.items);
  const m = modal(`
    <div class="modal-body">
      <h2>Delete ${esc(d.label)}</h2>
      <p class="muted" style="margin:8px 0 14px">${esc(d.label)} still holds ${n} titles. What should happen to them?
      If the drive is just out of use, mark it Retired or Failed in Edit instead. That keeps its history.</p>
      <label class="del-choice"><input type="radio" name="how" value="move" checked>
        <div><b>Move them to another drive</b><div class="faint">The titles are now on another drive: they move there, then ${esc(d.label)} is deleted.</div>
          <div class="field" style="margin-top:8px"><input type="text" name="target" list="dl-del" placeholder="Drive label">
          <datalist id="dl-del">${driveOptions(d.label)}</datalist></div></div></label>
      <label class="del-choice"><input type="radio" name="how" value="drop">
        <div><b>Delete them with the drive</b><div class="faint">The ${n} titles are removed from the catalogue together with ${esc(d.label)}
          (their IMDb info stays for other copies). Nothing on the disk itself is touched. Copies on other drives are kept.</div>
          <label class="inline" style="margin-top:8px"><input type="checkbox" name="sure"> Yes, remove ${n} titles from the catalogue</label></div></label>
    </div>
    <div class="modal-foot"><button class="btn" data-act="cancel">Cancel</button><button class="btn danger" data-act="go">Move titles and delete</button></div>`, { narrow: true });
  const how = () => $("[name=how]:checked", m.el).value;
  const sync = () => {
    const drop = how() === "drop";
    $("[data-act=go]", m.el).textContent = drop ? `Delete ${d.label} and its ${n} titles` : "Move titles and delete";
    $("[name=target]", m.el).disabled = drop;
    $("[name=sure]", m.el).disabled = !drop;
  };
  m.el.addEventListener("change", sync);
  $("[name=target]", m.el).addEventListener("focus", () => { $("[name=how][value=move]", m.el).checked = true; sync(); });
  sync();
  m.on("cancel", m.close);
  m.on("go", async b => {
    if (how() === "drop") {
      if (!$("[name=sure]", m.el).checked) return toast(`Tick the box to remove the ${n} titles`, "err");
      b.disabled = true;
      try {
        const r = await api(`/api/drives/${encodeURIComponent(d.label)}?with_items=1`, { method: "DELETE" });
        m.close();
        toast(`Deleted ${d.label} and its ${fmtInt(r.removed_items)} titles from the catalogue.`, "ok");
        afterDriveDelete();
      } catch (e) { toast(e.message, "err"); b.disabled = false; }
      return;
    }
    const target = $("[name=target]", m.el).value.trim();
    if (!target) return toast("Choose where the titles go", "err");
    b.disabled = true;
    try {
      await api(`/api/drives/${encodeURIComponent(d.label)}?move_to=${encodeURIComponent(target)}`, { method: "DELETE" });
      m.close();
      toast(`Deleted ${d.label}. Its titles are now on ${target}.`, "ok");
      afterDriveDelete();
    } catch (e) { toast(e.message, "err"); b.disabled = false; }
  });
}

async function renderDrive(label) {
  view.innerHTML = `<div class="loading">Loading…</div>`;
  let d;
  try { d = await api(`/api/drives/${encodeURIComponent(label)}`); }
  catch (e) { view.innerHTML = `<a class="back-link" href="#/drives"><svg viewBox="0 0 24 24"><path d="M15 18l-6-6 6-6"/></svg>All hard drives</a><div class="empty"><h2>Drive not found</h2><p>${esc(label)}</p></div>`; return; }
  renderSideDrives();
  const free = (d.capacity_bytes || 0) - d.used_bytes;
  view.innerHTML = `
    ${d.media === "disc"
      ? `<a class="back-link" href="#/discs"><svg viewBox="0 0 24 24"><path d="M15 18l-6-6 6-6"/></svg>All discs</a>`
      : `<a class="back-link" href="#/drives"><svg viewBox="0 0 24 24"><path d="M15 18l-6-6 6-6"/></svg>All hard drives</a>`}
    <div class="drive-hero">
      <div class="row" style="justify-content:space-between">
        <div class="row">
          <div class="drive-icon" style="width:56px;height:56px"><svg viewBox="0 0 24 24" style="width:30px;height:30px"><rect x="3" y="6" width="18" height="12" rx="2"/><circle cx="17" cy="12" r="1.3"/><path d="M6 12h6"/></svg></div>
          <div><div class="big">${esc(d.label)} ${statusChip(d.status)}</div>
            <div class="muted">${esc([[d.brand, d.model].filter(Boolean).join(" "), d.serial && `S/N ${d.serial}`, d.purchased && `bought ${d.purchased}`, d.location].filter(Boolean).join(" · ") || "Hard drive")}</div>
            ${d.notes ? `<div class="faint" style="margin-top:2px">${esc(d.notes)}</div>` : ""}</div>
        </div>
        <div class="inline">
          <a class="btn" href="#/library?drive=${encodeURIComponent(d.label)}&view=table">Open as table</a>
          ${d.media === "disc" ? "" : `<a class="btn" href="#/scan?rescan=${encodeURIComponent(d.label)}" title="Read the whole drive again: refresh sizes, files and subtitles, add new titles, remove titles no longer on it">Rescan drive</a>`}
          ${VAULT ? `<button class="btn" id="fetchDrive" title="Look this drive's JAV titles up on jav.guru, trying again the ones not found so far (needs the VPN on the server)">Fetch JAV info</button>`
            : `<button class="btn" id="fetchDrive" title="Match this drive's titles with IMDb, trying again the ones with no match so far">Fetch movie info</button>`}
          <button class="btn" id="spaceDrive" title="Read the whole disk and show what takes its space besides the catalogued titles">Check space on disk</button>
          <button class="btn" id="editDrive">Edit drive</button>
        </div>
      </div>
      ${usageBar(d.used_bytes, d.capacity_bytes)}
      <div class="row muted" style="gap:22px">
        <span><b class="num" style="color:var(--text)">${fmtInt(d.items)}</b> titles</span>
        <span><b style="color:var(--text)">${fmtBytes(d.used_bytes)}</b> used</span>
        <span>${d.capacity_bytes ? (free < 0 ? `<span class="over-note">${fmtBytes(-free)} over the ${fmtBytes(d.capacity_bytes, 1)} capacity. Check the sizes or drive labels.</span>` : `<b style="color:var(--text)">${fmtBytes(free)}</b> free of ${fmtBytes(d.capacity_bytes, 1)}`) : "Capacity unknown"}</span>
        <span>${d.by_quality.map(q => `${esc(q.quality)} <b style="color:var(--text)">${q.n}</b>`).join(" · ")}</span>
      </div>
      ${d.by_collection.length ? `<div style="margin-top:14px" class="chips">
        ${d.by_collection.map(c => `<a class="chip" href="#/library?drive=${encodeURIComponent(d.label)}&collection=${encodeURIComponent(c.collection)}">${esc(c.collection)} <b>${c.n}</b></a>`).join("")}</div>` : ""}
    </div>
    <div id="driveLib"></div>`;
  $("#editDrive").onclick = () => editDrive(d);
  $("#spaceDrive").onclick = () => checkSpace(d.label);
  $("#fetchDrive").onclick = async () => {
    // Asked for one drive: its titles with no match are tried again too, however recently they were tried.
    try { await startFetch({ drive: d.label, retry_not_found: true }, d.label); }
    catch (e) { toast(e.message, "err"); }
  };
  const params = new URLSearchParams(parseHash().params);
  renderLibrary($("#driveLib"), params, { fixed: { drive: d.label }, basePath: `drive/${encodeURIComponent(d.label)}` });
}

// Drive page → Check space on disk (diskspace.py): the disk's own free space against the catalogue's, and what
// takes the difference.
async function checkSpace(label) {
  const m = modal(`<div class="modal-body"><h2>Space on ${esc(label)}</h2><div id="spaceOut" class="faint">Reading the whole disk… this takes a while on a full drive.</div></div>
    <div class="modal-foot"><button class="btn primary" data-act="close">Close</button></div>`);
  m.on("close", m.close);
  const out = $("#spaceOut", m.el);
  let r;
  try { r = await api(`/api/drives/${encodeURIComponent(label)}/space`); }
  catch (e) { out.innerHTML = `<div class="danger-text">${esc(e.message)}</div>`; return; }
  const gib = b => `${(b / 2 ** 30).toFixed(1)} GB`;
  const gap = r.catalogue_free != null ? r.catalogue_free - r.disk_free : null;
  const isBin = o => o.kind === "system" && /[\\/]\$recycle\.bin$/i.test(o.path);
  const KIND = { system: "Windows", move: "Unfinished move", folder: "Folder", file: "File", unreadable: "Unreadable" };
  out.classList.remove("faint");
  out.innerHTML = `
    <div class="space-sum">
      <span>Free on the disk</span><b>${fmtBytes(r.disk_free)}</b><span class="faint">${gib(r.disk_free)} as Windows Explorer counts it · ${fmtBytes(r.disk_total)} in all</span>
      ${r.catalogue_free != null ? `<span>Free by the catalogue</span><b>${fmtBytes(r.catalogue_free)}</b><span class="faint">${fmtBytes(r.capacity)} capacity − ${fmtBytes(r.catalogued)} of catalogued titles</span>` : ""}
      <span>Catalogued titles on disk</span><b>${fmtBytes(r.titles_on_disk)}</b><span class="faint">${r.titles_on_disk !== r.catalogued ? `the catalogue records ${fmtBytes(r.catalogued)}${Math.abs(r.titles_on_disk - r.catalogued) > 1e9 ? ": rescan the drive to update sizes" : ""}` : "as recorded"}</span>
      <span>Everything else</span><b>${fmtBytes(r.other_bytes)}</b><span class="faint">${fmtInt(r.other_count)} folders and files that are not catalogued titles</span>
    </div>
    ${gap != null && gap > 1e9 ? `<p>The catalogue thinks <b>${fmtBytes(gap)}</b> more is free than the disk says. ${r.capacity > r.disk_total ? `Part of it: the capacity ${fmtBytes(r.capacity)} is more than the disk's formatted size ${fmtBytes(r.disk_total)}. ` : ""}What takes it is listed below: things on the disk that are not catalogued titles.</p>` : ""}
    ${r.other.length ? `<table class="space-list"><thead><tr><th>Not a catalogued title</th><th class="num">Size</th></tr></thead><tbody>
      ${r.other.map(o => `<tr><td><code>${esc(o.path)}</code>${o.note ? `<div class="faint"><span class="chip ${o.kind === "move" || o.kind === "system" ? "warn" : ""}">${esc(KIND[o.kind] || o.kind)}</span> ${esc(o.note)}</div>` : ""}
          ${isBin(o) && o.bytes ? `<button class="btn small danger-ghost" data-empty-bin style="margin-top:6px" title="Delete everything in it for good, every account's part">Empty this Recycle Bin…</button>` : ""}</td>
        <td class="num" ${isBin(o) ? "data-bin-size" : ""}>${o.bytes == null ? "?" : fmtBytes(o.bytes)}</td></tr>`).join("")}</tbody></table>
      ${r.other_count > r.other.length ? `<div class="faint">and ${fmtInt(r.other_count - r.other.length)} smaller ones</div>` : ""}
      ${r.small_bytes ? `<div class="faint">Files under 1 MB (${fmtBytes(r.small_bytes)} together) are not listed.</div>` : ""}` : `<p class="faint">Nothing on the disk besides the catalogued titles.</p>`}
    ${r.missing_count ? `<p class="faint">${fmtInt(r.missing_count)} catalogued title${r.missing_count === 1 ? " is" : "s are"} not at their recorded place (${r.missing.slice(0, 5).map(x => esc(x.title)).join(", ")}${r.missing_count > 5 ? "…" : ""}): rescan the drive.</p>` : ""}
    ${r.unreadable ? `<p class="faint">${fmtInt(r.unreadable)} folders or files could not be read (Windows keeps some to itself), so their size is not counted.</p>` : ""}`;
  const binBtn = $("[data-empty-bin]", out);
  if (binBtn) binBtn.onclick = async () => {
    const bin = r.other.find(isBin);
    if (!confirm(`Empty the Recycle Bin of ${label}?\n\n${fmtBytes(bin.bytes)} in ${bin.path} is deleted for good: the files of every account and every computer that deleted something on this disk, also the ones no Recycle Bin window shows. They cannot be restored.`)) return;
    binBtn.disabled = true;
    binBtn.textContent = "Emptying…";
    try {
      const x = await api(`/api/drives/${encodeURIComponent(label)}/recycle_bin`, { method: "POST" });
      $("[data-bin-size]", out).textContent = fmtBytes(x.left || 0);
      binBtn.remove();
      toast(`${label}: Recycle Bin emptied, ${fmtBytes(x.freed || x.before - x.left)} freed · ${fmtBytes(x.disk_free)} free now`, "ok");
      if (x.left) toast(`${fmtBytes(x.left)} could not be deleted (${fmtInt(x.problems)} items): CineVault may need to run as administrator`, "err");
    } catch (e) { toast(e.message, "err"); binBtn.disabled = false; binBtn.textContent = "Empty this Recycle Bin…"; }
  };
}

// One disk health check (health.py) as a small report: verdict, what the disk is, the numbers that matter.
const HEALTH_LABEL = { ok: "Healthy", watch: "Watch", failing: "Failing", unknown: "Unknown" };
function healthHtml(h) {
  const w = h.windows || {}, sm = h.smart && !h.smart.error ? h.smart : null;
  const temp = sm?.temperature ?? w.temperature, hours = sm?.power_on_hours ?? w.power_on_hours;
  const facts = [];
  if (temp != null) facts.push(["Temperature", `${temp} °C`]);
  if (hours != null) facts.push(["Powered on", `${fmtInt(hours)} h (${(hours / 8766).toFixed(1)} years)`]);
  if (sm?.power_cycles != null) facts.push(["Power cycles", fmtInt(sm.power_cycles)]);
  if (sm) for (const [k, v] of Object.entries({ ...sm.counts, ...sm.info })) facts.push([k, typeof v === "number" ? fmtInt(v) : v]);
  if (w.health) facts.push(["Windows says", w.health + (w.operational && w.operational !== "OK" ? ` (${w.operational})` : "")]);
  const notes = [];
  if (h.problem) notes.push(h.problem);
  if (h.smart?.error) notes.push(h.smart.error);
  else if (!h.smartctl && !h.problem) notes.push(`Only Windows' own status, which stays "Healthy" until a disk is nearly dead. Install smartmontools on the computer running CineVault for SMART details (reallocated and pending sectors)${h.admin ? "" : "; reading them needs CineVault to run as administrator"}.`);
  return `<div class="health-verdict"><span class="hbadge ${h.level}">${HEALTH_LABEL[h.level] || h.level}</span>
      <span>${esc([sm?.model || w.model, w.bus, w.media && w.media !== "Unspecified" ? w.media : "", w.size ? fmtBytes(w.size) : ""].filter(Boolean).join(" · "))}</span></div>
    ${(sm?.serial || w.serial) ? `<div class="faint">Serial ${esc(sm?.serial || w.serial)}</div>` : ""}
    ${h.reasons?.length ? `<ul class="health-reasons">${h.reasons.map(r => `<li>${esc(r)}</li>`).join("")}</ul>` : ""}
    ${facts.length ? `<div class="health-facts">${facts.map(([k, v]) => `<span>${esc(k)}</span><b>${esc(String(v))}</b>`).join("")}</div>` : ""}
    ${notes.map(n => `<div class="hint">${esc(n)}</div>`).join("")}
    <div class="faint" style="margin-top:6px">Checked ${esc(h.checked_at || "")}${h.root ? ` on ${esc(h.root)}` : ""}</div>`;
}

function editDrive(d) {
  const isNew = !d;
  d = d || { status: "active" };
  const capTB = d.capacity_bytes ? +(d.capacity_bytes / 1e12).toFixed(3) : "";
  const f = (name, label, attrs = "", cls = "") =>
    `<div class="field ${cls}"><label>${label}</label><input type="text" name="${name}" value="${esc(d[name] ?? "")}" ${attrs}></div>`;
  const m = modal(`
    <div class="modal-body">
      <h2 style="margin-bottom:16px">${isNew ? "Add drive" : `Edit ${esc(d.label)}`}</h2>
      <div class="form-grid">
        ${f("label", "Label", 'placeholder="e.g. 8TB-A"')}
        <div class="field"><label>Capacity (TB)</label><input type="number" step="0.01" min="0" name="cap" value="${capTB}" placeholder="${isNew ? "Read from the label if left blank" : ""}">
          <div class="hint">As printed on the drive (decimal TB)</div></div>
        <div class="field"><label>Type</label><select name="media">${Object.entries(MEDIA_LABEL).map(([v, l]) => `<option value="${v}" ${v === (d.media || "hdd") ? "selected" : ""}>${l}</option>`).join("")}</select></div>
        <div class="field"><label>Status</label><select name="status">${Object.entries(DRIVE_STATUS).map(([v, l]) => `<option value="${v}" ${v === d.status ? "selected" : ""}>${l}</option>`).join("")}</select></div>
        ${f("location", "Location", 'placeholder="Shelf, box, enclosure…"')}
        ${f("brand", "Brand", 'placeholder="e.g. WD, Seagate"')}
        ${f("model", "Model", 'placeholder="e.g. Elements, IronWolf"')}
        ${f("serial", "Serial number")}
        <div class="field"><label>Purchased</label><input type="date" name="purchased" value="${esc(d.purchased ?? "")}"></div>
        ${f("notes", "Notes", "", "full")}
      </div>
      ${!isNew && d.media !== "disc" ? `<div class="health-box"><div class="health-head"><h3>Disk health</h3>
        <button class="btn small" data-act="health">Check health now</button></div><div id="healthOut" class="faint">Loading…</div></div>` : ""}
      ${!isNew && d.label ? `<div class="hint" style="margin-top:12px">Renaming the label also updates its ${fmtInt(d.items)} titles and any "Move to ${esc(d.label)}" action plans.</div>` : ""}
    </div>
    <div class="modal-foot">
      ${!isNew ? `<button class="btn danger" data-act="del" style="margin-right:auto">Delete drive</button>` : ""}
      <button class="btn" data-act="cancel">Cancel</button><button class="btn primary" data-act="save">${isNew ? "Add drive" : "Save"}</button>
    </div>`, { narrow: true });
  const val = n => $(`[name=${n}]`, m.el).value.trim();
  $("[name=label]", m.el).focus();
  m.on("cancel", m.close);
  m.on("del", () => { m.close(); deleteDrive(d); });
  if (!isNew) {
    // The page's copy of the drive may be older than the catalogue (a health check since filled brand, model,
    // serial): take the fresh values into fields not edited yet.
    const shown = Object.fromEntries(["brand", "model", "serial", "purchased", "location", "notes"].map(k => [k, val(k)]));
    api(`/api/drives/${encodeURIComponent(d.label)}`).then(fresh => {
      for (const k of Object.keys(shown)) {
        const inp = $(`[name=${k}]`, m.el);
        if (inp && inp.value.trim() === shown[k] && fresh[k] && fresh[k] !== shown[k]) inp.value = fresh[k];
      }
    }).catch(() => {});
  }
  if (!isNew && d.media !== "disc") {
    const out = $("#healthOut", m.el);
    api(`/api/drives/${encodeURIComponent(d.label)}/health`)
      .then(h => out.innerHTML = h ? healthHtml(h) : "Not checked yet. The drive must be connected to the computer running CineVault.")
      .catch(e => out.textContent = e.message);
    m.on("health", async b => {
      b.disabled = true; b.textContent = "Checking…";
      out.innerHTML = `<span class="faint">Asking the disk… this can take a few seconds while a sleeping disk spins up.</span>`;
      try {
        const r = await api(`/api/drives/${encodeURIComponent(d.label)}/health`, { method: "POST" });
        // Show what the drive has now (filled by this check or an earlier one), so Save keeps it: Save sends every
        // field of the form, and a window opened before an earlier check filled them would otherwise blank them.
        const filled = Object.entries(r.filled || {});
        for (const [k, v] of Object.entries({ ...(r.drive || {}), ...(r.filled || {}) })) {
          const inp = $(`[name=${k}]`, m.el);
          if (inp && v && !inp.value.trim()) { inp.value = v; inp.classList.add("just-filled"); }
        }
        if (filled.length) toast(`Filled in from the disk: ${filled.map(([k]) => ({ purchased: "purchase date" })[k] || k).join(", ")}`, "ok");
        out.innerHTML = r.connected ? healthHtml(r.result)
          : `<div class="danger-text">${esc(d.label)} is not connected now.</div>${r.last ? `<div class="faint" style="margin:6px 0 4px">Last check:</div>${healthHtml(r.last)}` : ""}`;
      } catch (e) { out.innerHTML = `<div class="danger-text">${esc(e.message)}</div>`; }
      b.disabled = false; b.textContent = "Check health now";
    });
  }
  m.on("save", async b => {
    const label = val("label");
    if (!label) return toast("A label is required", "err");
    const body = { status: val("status"), media: val("media") };
    for (const k of ["notes", "brand", "model", "serial", "purchased", "location"]) body[k] = val(k);
    if (val("cap")) body.capacity_bytes = Math.round(parseFloat(val("cap")) * 1e12);
    else if (!isNew) body.capacity_bytes = null;
    b.disabled = true;
    try {
      if (isNew) await api("/api/drives", { method: "POST", body: { ...body, label } });
      else await api(`/api/drives/${encodeURIComponent(d.label)}`, { method: "PUT", body: { ...body, new_label: label } });
      m.close();
      toast(isNew ? `Added ${label}` : "Drive saved", "ok");
      refreshAfterChange();
      if (parseHash().parts[0] === "drive" && label !== d.label) go(`drive/${encodeURIComponent(label)}`);
      else route();
    } catch (e) { toast(e.message, "err"); b.disabled = false; }
  });
}

/* ---------------------------------------------------------------- library */

const SORT_OPTIONS = [["title", "Title"], ["year", "Year"], ["imdb", "IMDb rating"], ["rt", "Rotten Tomatoes"], ["size", "File size"], ["drive", "Drive"], ["added", "Recently added"]];

// Columns of the library table view. f: item field, sort: server sort key, edit: editable in place.
const chip3d = r => r ? `<span class="chip ${r.startsWith("3D") ? "three-d" : ""}">${esc(r)}</span>` : "";
const SHEET_COLS = [
  { f: "title", label: "Title", sort: "title", edit: "text", cls: "title-cell", show: it => `<div class="tc">
      ${it.poster ? `<img class="thumb" loading="lazy" src="${esc(it.poster)}" alt="" data-open onerror="this.onerror=null;this.src='/noposter.jpeg'">` : `<span class="thumb" data-open></span>`}
      <div><a href="#" class="open-link" data-open>${esc(it.title)}</a>
      ${it.season || it.episodes ? ` <span class="faint">${esc(seasonText(it))}</span>` : ""}
      ${otherName(it) ? `<div class="aka-line">${esc(otherName(it))}</div>` : ""}
      ${it.other_copies ? ` <span class="chip" title="Copies elsewhere">×${it.other_copies + 1}</span>` : ""}
      ${it.doubts?.length ? `<div class="doubt-why">Doubtful: ${esc(it.doubts.join(" · "))}</div>` : ""}</div></div>` },
  { f: "year", label: "Year", sort: "year", edit: "number", cls: "num", show: it => esc(it.year ?? "") },
  { f: "drive", label: "Drive", sort: "drive", edit: "text", cls: "drive-cell", show: it => esc(it.drive ?? "") },
  { f: "kind", label: "Kind", sort: "kind", edit: "select", show: it => KIND_LABEL[it.kind] || "" },
  { f: "quality", label: "Quality", sort: "quality", edit: "text", show: it => esc(it.quality ?? "") },
  { f: "container", label: "Type", sort: "container", edit: "text", show: it => esc(it.container ?? "") },
  { f: "remark", label: "Edition", sort: "remark", edit: "text", show: it => chip3d(it.remark) },
  { f: "size_bytes", label: "Size", sort: "size", cls: "num", show: it => fmtBytes(it.size_bytes) },
  { f: "audio", label: "Lang", sort: "audio", edit: "text", show: it => langHtml(it.audio) },
  { f: "subtitle", label: "Subs", sort: "subtitle", edit: "text", show: it => subsHtml(it.subtitle) },
  { f: "collection", label: "Collection", sort: "collection", edit: "text", show: it => esc(it.collection ?? "") },
  { f: "action_plan", label: "Action plan", sort: "action_plan", edit: "text", show: it => it.action_plan ? `<span class="chip warn">${esc(it.action_plan)}</span>` : "" },
  { f: "imdb_rating", label: "IMDb", sort: "imdb", cls: "num", show: it => it.imdb_rating != null ? `<span class="rate imdb">${it.imdb_rating.toFixed(1)}</span>` : "" },
  { f: "rt_rating", label: "RT", sort: "rt", cls: "num", show: it => it.rt_rating != null ? `<span class="rate rt">${it.rt_rating}%</span>` : "" },
];

// The library page's item requests: a new search (each pause while typing) cancels the one still loading, so an
// older, slower answer can neither stop the search box's spinner nor be drawn over the newer one.
let libAbort = null;
async function renderLibrary(container = view, params = parseHash().params, opts = {}) {
  const fixed = opts.fixed || {};
  let mine = null;
  if (container === view) {
    libAbort?.abort();
    mine = libAbort = new AbortController();
  }
  // the green "connected" frame only where titles of many drives are mixed (not on a drive's own page)
  state.libAvail = !fixed.drive && !new URLSearchParams(params).get("drive");
  const basePath = opts.basePath || "library";
  const facets = await loadFacets();
  const p = new URLSearchParams(params);
  const mode = p.get("view") || localStorage.getItem("cv.view") || "grid";
  if (container === view) {
    const q = p.get("q") || "";
    if ($("#globalSearch").value !== q && document.activeElement !== $("#globalSearch")) $("#globalSearch").value = q;
  }

  const sel = (name, label, options) => {
    if (fixed[name]) return "";
    const cur = p.get(name) || "";
    return `<select data-f="${name}" title="${label}"><option value="">${label}</option>
      ${options.map(([v, l]) => `<option value="${esc(v)}" ${v === cur ? "selected" : ""}>${esc(l)}</option>`).join("")}</select>`;
  };
  const pairs = arr => arr.map(v => [v, v]);
  const decades = [];
  for (let y = 2020; y >= 1910; y -= 10) decades.push([String(y), `${y}s`]);

  const series = p.get("series");
  container.innerHTML = `
    ${series ? `<a class="back-link" href="#" data-act="unseries"><svg viewBox="0 0 24 24"><path d="M15 18l-6-6 6-6"/></svg>Back to all titles</a>
      <div class="page-head series-head"><div><h1 id="seriesTitle">Series</h1><div class="sub" id="seriesSub">All seasons</div></div></div>`
    : container === view ? `<div class="page-head"><div><h1>${p.get("collection") ? esc(p.get("collection")) : "Library"}</h1>
      ${p.get("collection") ? `<div class="sub">Collection</div>` : ""}</div></div>` : ""}
    <div class="filters">
      ${sel("kind", "All kinds", facets.kinds.map(k => [k, KIND_LABEL[k]]))}
      ${sel("drive", "All drives", pairs(facets.drives))}
      ${sel("quality", "Any quality", pairs(facets.qualities))}
      ${sel("remark", "Any edition", [["3D", "3D (all)"], ...pairs(facets.remarks)])}
      ${sel("collection", "Any collection", pairs(facets.collections))}
      ${facets.genres.length ? sel("genre", "Any genre", pairs(facets.genres)) : ""}
      ${sel("decade", "Any decade", decades)}
      ${sel("min_imdb", "Any IMDb", [["8", "IMDb 8+"], ["7", "IMDb 7+"], ["6", "IMDb 6+"], ["5", "IMDb 5+"]])}
      ${sel("min_rt", "Any RT", [["90", "RT 90%+"], ["75", "RT 75%+"], ["60", "RT 60%+ (fresh)"]])}
      ${facets.audios?.length ? sel("audio", "Any language", facets.audios.map(a => [a, `${a} · ${langName(a)}`])) : ""}
      ${sel("subtitle", "Any subtitles", pairs(facets.subtitles || []))}
      ${sel("meta", "Any info status", Object.entries(META_LABEL))}
      ${sel("has_action", "Any action plan", [["1", "Has an action plan"]])}
      <span class="spacer"></span>
      ${sel("sort", series ? "Sort: Season" : "Sort: Title", [...(series ? [["title", "Title"]] : []), ...SORT_OPTIONS.slice(1),
        ...SHEET_COLS.filter(c => p.get("sort") === c.sort && !SORT_OPTIONS.some(([v]) => v === c.sort)).map(c => [c.sort, c.label])]
        .map(([v, l]) => [v, `Sort: ${l}`]))}
      <button class="btn small" data-act="order" title="Sort direction">${p.get("order") === "desc" ? "↓ Desc" : "↑ Asc"}</button>
      <div class="seg"><button data-view="grid" class="${mode === "grid" ? "on" : ""}" title="Posters">
        <svg viewBox="0 0 24 24"><rect x="3" y="3" width="7" height="9" rx="1"/><rect x="14" y="3" width="7" height="9" rx="1"/><rect x="3" y="15" width="7" height="6" rx="1"/><rect x="14" y="15" width="7" height="6" rx="1"/></svg></button>
        <button data-view="table" class="${mode === "table" ? "on" : ""}" title="Table">
        <svg viewBox="0 0 24 24"><path d="M3 6h18M3 12h18M3 18h18"/></svg></button></div>
    </div>
    <div class="result-line" id="resultLine">${container === view && p.get("q") ? `<span class="searching-line"><span class="spin"></span> Searching for “${esc(p.get("q"))}”…</span>` : ""}</div>
    <div id="results"></div>
    <div class="sentinel" id="sentinel"></div>`;

  const update = (changes) => {
    const np = new URLSearchParams(p);
    for (const [k, v] of Object.entries(changes)) v ? np.set(k, v) : np.delete(k);
    go(basePath, np);
  };
  $$("select[data-f]", container).forEach(s => s.addEventListener("change", () => update({ [s.dataset.f]: s.value })));
  if (series) $("[data-act=unseries]", container).onclick = e => { e.preventDefault(); update({ series: "" }); };
  const openSeries = key => update({ series: key });
  $("[data-act=order]", container).onclick = () => update({ order: p.get("order") === "desc" ? "" : "desc" });
  $$("[data-view]", container).forEach(b => b.onclick = () => { localStorage.setItem("cv.view", b.dataset.view); update({ view: b.dataset.view }); });

  const query = new URLSearchParams(p);
  query.delete("view");
  for (const [k, v] of Object.entries(fixed)) query.set(k, v);
  query.set("per_page", mode === "table" ? "100" : "60");
  // every season of a series makes one entry; on posters every copy of a film does too (the table lists each copy)
  if (!series) query.set("group", mode === "table" ? "series" : "titles");
  else if (!p.get("sort")) query.set("sort", "season");

  const results = $("#results", container);
  const selected = new Set();
  let page = 0, total = 0, loaded = 0, busy = false, done = false;

  const curSort = p.get("sort") || "title", desc = p.get("order") === "desc";
  if (mode === "table") {
    const lists = { drive: facets.drives, quality: facets.qualities, container: facets.containers, remark: facets.remarks, collection: facets.collections };
    results.innerHTML = `
      <div class="sheet-hint faint">Click a column title to sort · double-click a cell to edit it (Enter saves, Esc cancels, Tab moves on) · click a title to open it · tick rows to move or delete them</div>
      <div class="table-wrap sheet"><table>
      <thead><tr><th><input type="checkbox" id="selAll" title="Select loaded rows"></th>
        ${SHEET_COLS.map(c => c.sort
          ? `<th class="sortable ${curSort === c.sort ? "on" : ""}" data-sort="${c.sort}">${c.label}${curSort === c.sort ? (desc ? " ▼" : " ▲") : ""}</th>`
          : `<th>${c.label}</th>`).join("")}</tr></thead>
      <tbody></tbody></table><div class="sentinel" id="sheetSentinel"></div></div>
      ${Object.entries(lists).map(([f, vals]) => `<datalist id="dl-${f}">${(vals || []).map(v => `<option value="${esc(v)}">`).join("")}</datalist>`).join("")}
      <div id="bulkbar"></div>`;
    $$("th[data-sort]", results).forEach(th => th.onclick = () => {
      const k = th.dataset.sort;
      const firstDesc = ["size", "imdb", "rt"].includes(k);
      update({ sort: k === "title" ? "" : k, order: curSort === k ? (desc ? "" : "desc") : (firstDesc ? "desc" : "") });
    });
  } else {
    results.innerHTML = `<div class="grid"></div>`;
  }
  const body = mode === "table" ? $("tbody", results) : $(".grid", results);
  if (mode !== "table") bindCards(body, openSeries);

  const clearSel = () => {
    selected.clear();
    $$("input[data-sel]", body).forEach(c => { c.checked = false; c.closest("tr").classList.remove("sel"); });
    $("#selAll").checked = false;
    renderBulkbar();
  };
  const renderBulkbar = () => { const bar = $("#bulkbar", results); if (bar) mountBulkbar(bar, selected, facets, clearSel); };

  if (mode === "table") {
    body.addEventListener("change", e => {
      const c = e.target.closest("input[data-sel]");
      if (!c) return;
      const id = Number(c.dataset.sel);
      c.checked ? selected.add(id) : selected.delete(id);
      c.closest("tr").classList.toggle("sel", c.checked);
      renderBulkbar();
    });
    $("#selAll").onchange = e => {
      $$("input[data-sel]", body).forEach(c => {
        c.checked = e.target.checked;
        const id = Number(c.dataset.sel);
        c.checked ? selected.add(id) : selected.delete(id);
        c.closest("tr").classList.toggle("sel", c.checked);
      });
      renderBulkbar();
    };
  }

  // ---- spreadsheet table: rows, in-place editing, opening a title
  const items = new Map();
  const groupCell = (c, it) => {
    switch (c.f) {
      case "title": return `<div class="tc">
        ${it.poster ? `<img class="thumb" loading="lazy" src="${esc(it.poster)}" alt="" data-series-open onerror="this.onerror=null;this.src='/noposter.jpeg'">` : `<span class="thumb" data-series-open></span>`}
        <div><a href="#" class="open-link" data-series-open>${esc(it.title)}</a>
        <div class="faint">${esc(groupSeasons(it))} · ${it.group_count} entries</div></div></div>`;
      case "year": return esc(it.year ?? "");
      case "drive": return esc(groupDrives(it));
      case "kind": return KIND_LABEL[it.kind] || "";
      case "size_bytes": return fmtBytes(it.group_bytes);
      case "imdb_rating": case "rt_rating": return c.show(it);
      default: return "";
    }
  };
  const rowHtml = it => {
    if (it.series_key) return `<tr class="group-row" data-series="${esc(it.series_key)}"${availAttr(it)}><td></td>
      ${SHEET_COLS.map(c => `<td class="${c.cls || ""}">${groupCell(c, it)}</td>`).join("")}</tr>`;
    items.set(it.id, it);
    const on = selected.has(it.id);
    return `<tr data-id="${it.id}" class="${on ? "sel" : ""}"${availAttr(it)}>
      <td><input type="checkbox" data-sel="${it.id}" ${on ? "checked" : ""}></td>
      ${SHEET_COLS.map(c => `<td ${c.edit ? `data-f="${c.f}" class="ed ${c.cls || ""}"` : `class="${c.cls || ""}"`}>${c.show(it)}</td>`).join("")}
    </tr>`;
  };

  state.sheetRow = mode === "table" ? rowHtml : null;
  if (mode === "table") {
    let openTimer = null;
    body.addEventListener("click", e => {
      const g = e.target.closest("[data-series-open]");
      if (g) { e.preventDefault(); openSeries(g.closest("tr").dataset.series); return; }
      const a = e.target.closest("[data-open]");
      if (!a) return;
      e.preventDefault();
      clearTimeout(openTimer);
      openTimer = setTimeout(() => openItem(Number(a.closest("tr").dataset.id)), 260);   // wait: a double-click edits instead
    });
    body.addEventListener("dblclick", e => {
      const td = e.target.closest("td.ed");
      if (!td) return;
      clearTimeout(openTimer);
      startEdit(td);
    });

    const startEdit = td => {
      if (!td || td.querySelector("input:not([data-sel]),select")) return;
      const tr = td.closest("tr"), id = Number(tr.dataset.id), it = items.get(id), f = td.dataset.f;
      const col = SHEET_COLS.find(c => c.f === f);
      const old = it[f] ?? "";
      let ed;
      if (f === "kind") {
        ed = document.createElement("select");
        ed.innerHTML = facets.kinds.map(k => `<option value="${k}" ${k === it.kind ? "selected" : ""}>${KIND_LABEL[k]}</option>`).join("");
      } else {
        ed = document.createElement("input");
        ed.type = col.edit === "number" ? "number" : "text";
        ed.value = old;
        if ($(`#dl-${f}`, results)) ed.setAttribute("list", `dl-${f}`);
      }
      ed.className = "cell-ed";
      td.classList.add("editing");
      td.replaceChildren(ed);
      ed.focus();
      ed.select && ed.select();
      let finished = false;
      const restore = () => { const n = document.createElement("tbody"); n.innerHTML = rowHtml(items.get(id)); tr.replaceWith(n.firstElementChild); };
      const nextCell = back => {
        const cells = $$("td.ed", body.querySelector(`tr[data-id="${id}"]`));
        return cells[cells.findIndex(c => c.dataset.f === f) + (back ? -1 : 1)];
      };
      const finish = async (save, move) => {
        if (finished) return;
        finished = true;
        const val = ed.value.trim();
        if (save && String(val) !== String(old)) {
          if (f === "title" && !val) { toast("A title is required", "err"); restore(); return; }
          try {
            const res = await api(`/api/items/${id}`, { method: "PUT", body: { [f]: val || null } });
            it[f] = res[f] !== undefined ? res[f] : (val || null);
            if (f === "drive") refreshAfterChange();
          } catch (err) { toast(err.message, "err"); }
        }
        restore();
        if (move !== undefined) startEdit(nextCell(move));
      };
      ed.addEventListener("keydown", e => {
        if (e.key === "Enter") { e.preventDefault(); finish(true); }
        else if (e.key === "Escape") { e.preventDefault(); finish(false); }
        else if (e.key === "Tab") { e.preventDefault(); finish(true, e.shiftKey); }
      });
      ed.addEventListener("blur", () => finish(true));
      if (f === "kind") ed.addEventListener("change", () => finish(true));
    };
  }

  async function loadMore() {
    if (busy || done) return;
    busy = true;
    page++;
    query.set("page", page);
    try {
      const data = await api(`/api/items?${query}`, mine ? { signal: mine.signal } : {});
      total = data.total;
      loaded += data.items.length;
      body.insertAdjacentHTML("beforeend", data.items.map(mode === "table" ? rowHtml : cardHtml).join(""));
      done = loaded >= total || !data.items.length;
      if (series && page === 1 && data.items.length) {
        const st = $("#seriesTitle", container), sub = $("#seriesSub", container);
        if (st) st.textContent = data.items[0].title;
        if (sub) {
          const seasons = new Set(data.items.map(i => i.season).filter(Boolean));
          sub.textContent = `${seasons.size ? `${seasons.size} season${seasons.size === 1 ? "" : "s"} · ` : ""}${fmtInt(total)} entries`;
        }
      }
      const line = $("#resultLine", container);
      if (line) {
        const active = [...p].filter(([k]) => !["view", "sort", "order"].includes(k)).length;
        line.innerHTML = `<span><b>${fmtInt(total)}</b> ${total === 1 ? "title" : "titles"} · ${fmtBytes(data.total_bytes)}</span>
          ${active ? `<button class="btn small ghost" id="clearFilters">Clear filters</button>` : ""}`;
        const cf = $("#clearFilters", container);
        if (cf) cf.onclick = () => go(basePath, new URLSearchParams(p.get("view") ? { view: p.get("view") } : {}));
      }
      if (!total) {
        results.innerHTML = `<div class="empty"><h2>Nothing found</h2><p>Try a different search or clear the filters.</p></div>`;
      }
    } catch (e) {
      if (e.name !== "AbortError") toast(e.message, "err");
    } finally {
      busy = false;
      if (page === 1 && container === view && !mine?.signal.aborted) searchBusy(false);
    }
  }

  await loadMore();
  if (mine?.signal.aborted) return;          // a newer search took over the page
  // The table scrolls inside its own box (so the column titles stay in view); the grid scrolls with the page.
  const sheet = mode === "table" ? $(".sheet", results) : null;
  const sentinel = sheet ? $("#sheetSentinel", results) : $("#sentinel", container);
  const io = new IntersectionObserver(entries => {
    if (!document.body.contains(sentinel)) { io.disconnect(); return; }
    if (entries.some(e => e.isIntersecting)) loadMore();
  }, { root: sheet, rootMargin: sheet ? "400px" : "800px" });
  if (sentinel) io.observe(sentinel);
}

/* ---------------------------------------------------------------- bulk actions (table views) */

// Selection bar shown under a table: move, retag or delete the selected catalogue entries.
function mountBulkbar(bar, selected, facets, onClear) {
  if (!selected.size) { bar.innerHTML = ""; return; }
  const n = selected.size;
  const word = n === 1 ? "entry" : "entries";
  bar.innerHTML = `<div class="bulkbar"><b>${n} selected</b>
    <span class="muted">Move to</span>
    <input type="text" list="bulkDriveList" class="bulk-drive" placeholder="Drive" style="width:120px">
    <datalist id="bulkDriveList">${facets.drives.map(d => `<option value="${esc(d)}">`).join("")}</datalist>
    <button class="btn small primary" data-b="move">Move</button>
    <button class="btn small" data-b="plan">Clear action plan</button>
    <select data-b="kind"><option value="">Set kind…</option>${facets.kinds.map(k => `<option value="${k}">${KIND_LABEL[k]}</option>`).join("")}</select>
    <select data-b="meta" class="lookup"><option value="">Movie info…</option><option value="ignored">Don't fetch (not on IMDb)</option><option value="pending">Fetch again</option></select>
    <button class="btn small danger" data-b="remove">Delete</button>
    <span class="spacer" style="flex:1"></span>
    <button class="btn small ghost" data-b="none">Clear selection</button></div>`;
  const finish = msg => { toast(msg, "ok"); refreshAfterChange(); route(); };
  const apply = async (set, msg) => {
    try { await api("/api/items/bulk", { method: "POST", body: { ids: [...selected], set } }); finish(msg); }
    catch (e) { toast(e.message, "err"); }
  };
  $("[data-b=move]", bar).onclick = () => {
    const d = $(".bulk-drive", bar).value.trim();
    if (!d) return toast("Choose a drive first", "err");
    apply({ drive: d, action_plan: null }, `Moved ${n} ${word} to ${d}`);
  };
  $("[data-b=plan]", bar).onclick = () => apply({ action_plan: null }, "Action plans cleared");
  $("[data-b=kind]", bar).onchange = e => e.target.value && apply({ kind: e.target.value }, `Set ${n} ${word} to ${KIND_LABEL[e.target.value]}`);
  $("[data-b=meta]", bar).onchange = async e => {
    const status = e.target.value;
    if (!status) return;
    if (status === "ignored" && !confirm(`Stop fetching movie info for ${n} ${word}?\n\nUse this for demos, home videos and other things that are not on IMDb. They keep their name, drive and details and are no longer looked up; any IMDb match they have is removed. You can undo it with Movie info → Fetch again.`)) { e.target.value = ""; return; }
    try {
      await api("/api/items/bulk_meta", { method: "POST", body: { ids: [...selected], status } });
      finish(status === "ignored" ? `${n} ${word} will not be fetched` : `${n} ${word} will be fetched again on the next movie info fetch`);
    } catch (err) { toast(err.message, "err"); }
  };
  $("[data-b=remove]", bar).onclick = async () => {
    if (!confirm(`Delete ${n} ${word} from the catalogue?\n\nThis removes the catalogue entries only. Nothing on the drives is touched.`)) return;
    try {
      const r = await api("/api/items/bulk_delete", { method: "POST", body: { ids: [...selected] } });
      finish(`Deleted ${r.deleted} ${r.deleted === 1 ? "entry" : "entries"}`);
    } catch (e) { toast(e.message, "err"); }
  };
  $("[data-b=none]", bar).onclick = onClear;
}

/* ---------------------------------------------------------------- doubtful matches */

// Review doubtful automatic matches side by side and confirm the right ones in one go.
async function renderReview() {
  view.innerHTML = `<div class="loading">Loading…</div>`;
  let list;
  try { list = await api("/api/doubtful"); }
  catch (e) { view.innerHTML = `<div class="empty"><h2>Could not load</h2><p>${esc(e.message)}</p></div>`; return; }
  const ticked = new Set(list.filter(d => d.likely).map(d => d.id));
  let filter = "", onlyOdd = false;
  view.innerHTML = `
    <div class="page-head"><div><h1>Doubtful matches</h1>
      <div class="sub">These were matched to IMDb automatically, but IMDb has few votes for them, so a different film
        with the same name is possible. Check the poster and the IMDb title and year: <b>ticked titles are confirmed</b>,
        stop being doubtful and are left alone by re-checks. Titles whose name and year agree with IMDb are ticked for you;
        untick any that are wrong and fix those with <b>Wrong movie?</b>.</div></div></div>
    ${list.length ? `
    <div class="toolbar rv-tools">
      <input type="text" id="rvFilter" placeholder="Filter by name" style="width:220px">
      <button class="btn small" data-rv="all">Tick all</button>
      <button class="btn small" data-rv="none">Untick all</button>
      <button class="btn small" data-rv="likely" title="Tick the titles whose name and year agree with IMDb">Tick name + year matches</button>
      <label class="inline"><input type="checkbox" id="rvOdd"> Only titles whose name or year differ</label>
    </div>
    <div class="rv-grid" id="rvGrid"></div>
    <div class="bulkbar scan-foot"><b id="rvCount"></b><span class="spacer" style="flex:1"></span>
      <button class="btn primary" id="rvConfirm"></button></div>`
    : `<div class="empty"><h2>No doubtful matches</h2><p>Every automatic match looks right, or has been confirmed.</p></div>`}`;
  if (!list.length) return;
  const grid = $("#rvGrid");
  const shown = () => list.filter(d => (!onlyOdd || !d.likely) &&
    (!filter || db_norm(`${d.title} ${d.imdb_title}`).includes(db_norm(filter))));
  const count = () => {
    $("#rvCount").textContent = `${ticked.size} of ${list.length} ticked`;
    $("#rvConfirm").textContent = `Confirm ${ticked.size} ${ticked.size === 1 ? "match" : "matches"}…`;
    $("#rvConfirm").disabled = !ticked.size;
  };
  const draw = () => {
    grid.innerHTML = shown().map(d => `
      <div class="rv-card ${ticked.has(d.id) ? "on" : ""} ${d.likely ? "" : "odd"}" data-id="${d.id}">
        <label class="rv-tick"><input type="checkbox" ${ticked.has(d.id) ? "checked" : ""}></label>
        <div class="rv-poster" data-open>${posterHtml({ ...d, quality: null, drive: null }, { tags: false })}</div>
        <div class="rv-text">
          <div class="faint">Catalogued as</div>
          <div><b>${esc(d.title)}</b> ${d.year ? `<span class="muted">${esc(d.year)}</span>` : ""}${d.season ? ` <span class="faint">season ${esc(d.season)}</span>` : ""}</div>
          <div class="faint" style="margin-top:6px">IMDb</div>
          <div class="rv-imdb"><a href="https://www.imdb.com/title/${esc(d.imdb_id)}/" target="_blank" rel="noopener">${esc(d.imdb_title)}</a>
            <span class="muted">${esc(d.imdb_year ?? "")}${d.imdb_type && d.imdb_type !== "movie" ? ` · ${esc(d.imdb_type)}` : ""}</span></div>
          ${d.director ? `<div class="faint rv-small">Director: ${esc(d.director)}</div>` : ""}
          <div class="rv-small"><span class="chip">${esc(d.doubts.join(" · ") || "doubtful")}</span>
            <span class="faint">${d.copies > 1 ? `${d.copies} copies` : esc(d.drive || "")}</span></div>
          <div class="inline" style="margin-top:8px;gap:6px">
            <button class="btn small ghost" data-open>Open · Wrong movie?</button>
            <button class="btn small ghost" data-unmatch title="Not on IMDb at all: remove this match, keep the title">Remove match</button>
          </div>
        </div>
      </div>`).join("") || `<div class="muted">Nothing matches the filter.</div>`;
    count();
  };
  grid.addEventListener("change", e => {
    const card = e.target.closest(".rv-card");
    if (!card) return;
    const id = Number(card.dataset.id);
    if (e.target.checked) ticked.add(id); else ticked.delete(id);
    card.classList.toggle("on", e.target.checked);
    count();
  });
  grid.addEventListener("click", async e => {
    const card = e.target.closest(".rv-card");
    if (!card) return;
    const d = list.find(x => x.id === Number(card.dataset.id));
    if (e.target.closest("[data-open]")) return openItem(d.id);
    const b = e.target.closest("[data-unmatch]");
    if (!b) return;
    if (!confirm(`Remove the match with “${d.imdb_title}”?\n\n“${d.title}”${d.year ? ` (${d.year})` : ""} keeps its catalogue details${d.copies > 1 ? `, and its ${d.copies} copies lose this match too` : ""}. It will not be looked up again; you can still match it by hand later.`)) return;
    b.disabled = true;
    try {
      const r = await api(`/api/items/${d.id}/meta_status`, { method: "POST", body: { status: "ignored", apply_to_copies: true } });
      toast(r.unmatched > 1 ? `Match removed from ${r.unmatched} copies` : `Match removed from “${d.title}”`, "ok");
      list = list.filter(x => x.id !== d.id);
      ticked.delete(d.id);
      refreshAfterChange();
      draw();
    } catch (err) { toast(err.message, "err"); b.disabled = false; }
  });
  $("#rvFilter").oninput = e => { filter = e.target.value.trim(); draw(); };
  $("#rvOdd").onchange = e => { onlyOdd = e.target.checked; draw(); };
  $$("[data-rv]", view).forEach(b => b.onclick = () => {
    const how = b.dataset.rv;
    for (const d of shown()) {
      if (how === "all" || (how === "likely" && d.likely)) ticked.add(d.id); else ticked.delete(d.id);
    }
    draw();
  });
  $("#rvConfirm").onclick = async () => {
    const n = ticked.size;
    if (!confirm(`Confirm ${n} ${n === 1 ? "match" : "matches"} as correct?\n\nThey stop being doubtful, for every copy, and automatic re-checks leave them alone. You can still change a match later with "Wrong movie?".`)) return;
    try {
      const r = await api("/api/items/confirm_bulk", { method: "POST", body: { ids: [...ticked] } });
      toast(`Confirmed ${n} ${n === 1 ? "match" : "matches"} (${r.confirmed} ${r.confirmed === 1 ? "copy" : "copies"})`, "ok");
      refreshAfterChange();
      renderReview();
    } catch (e) { toast(e.message, "err"); }
  };
  draw();
}

/* ---------------------------------------------------------------- duplicates */

const DUP_SORTS = {
  title: (a, b) => a.title.localeCompare(b.title, undefined, { sensitivity: "base" }),
  year: (a, b) => (a.year || 0) - (b.year || 0),
  n: (a, b) => a.n - b.n,
  bytes: (a, b) => a.bytes - b.bytes,
  free: (a, b) => a.free - b.free,
};

/* ---------------------------------------------------------------- extra tools */

const TOOLS = [
  { id: "duplicates", href: "#/duplicates", name: "Duplicates", icon: "⧉",
    text: "Titles you own more than once, in the same version (3D, UltraHD and TrueHD copies are kept apart). Filter by drive, see how much space keeping only the largest copy frees, and tick copies to move or delete." },
  { id: "organize", href: "#/organize", name: "Organize", icon: "⇄",
    text: "Bring franchises and series spread over several drives together: Hunger Games, Star Wars, all seasons of a series. Shows recommended moves that fit the free space; nothing is moved until you choose." },
  { id: "renamer", name: "Renamer", icon: "✎",
    text: 'Rename downloaded movie folders to "Title [Year]": "Toy.Story.5.2026.1080p.BluRay.x264-KNiVES" becomes "Toy Story 5 [2026]". You check and edit every name before anything is renamed, and can undo it afterwards.' },
  { id: "imdbtitles", lookup: true, name: "IMDb titles", icon: "🎞",
    text: "Give one drive's catalogue entries IMDb's title and year where the bulk fetch matched them but kept your spelling: \"A Bugs Life\" becomes \"A Bug's Life\". Only the catalogue changes, not the files; you tick which ones, and can undo it." },
  { id: "foldernames", lookup: true, name: "IMDb folder names", icon: "🏷",
    text: 'Rename the folders of matched films on a connected drive to IMDb\'s title and year, still as "Title [Year]" and keeping tags like "KR NoSub" or "TrueHD". Only folders whose name differs are listed; you tick which ones to rename, and can undo it.' },
  { id: "collections", name: "Update Collection", icon: "▤",
    text: "Film franchises with all their titles together on one drive get the franchise's name as their collection (\"Harry Potter\"), where they have none. You tick which franchises and can edit the name, and can undo it. Also lists the films of each franchise you are missing (TMDB)." },
  { id: "wishlist", name: "Wish List", icon: "♡",
    text: "Films to look for, added from Update Collection → Missing films. A film leaves the list by itself once a scan (or a movie info fetch) finds it on one of your drives." },
  { id: "health", name: "Drive Health Check", icon: "♥",
    text: "The health of every connected drive on one page: Windows' status and, with smartmontools installed, SMART details such as reallocated and pending sectors, temperature and age. Drives not connected show their last check." },
  { id: "sync", name: "Sync from server", icon: "⟳",
    text: "Copy the home server's catalogue onto this computer: its database (drives, titles, matches) and posters. Replaces what is here (a backup is kept). Video files are not copied." },
  { id: "subtitles", name: "Subtitle check", icon: `<span style="font-size:14px;font-weight:700">CC</span>`,
    text: "Check which titles in a folder have English subtitles: a subtitle track inside the MKV or MP4 file, or an .srt (or other subtitle file) next to it. Only reads the files; nothing is changed." },
];

// Wish list: films to look for, added from Missing films; the server removes a wish once the catalogue has the film.
let wishes = null;                   // [{id, tmdb_id, ...}] as last loaded
const wishParts = {};                // tmdb id -> {part, franchise}, for the buttons drawn by missingHtml
async function loadWishes() {
  try { wishes = (await api("/api/wishlist")).wishes; } catch { wishes = wishes || []; }
  return wishes;
}
const wishOf = tmdbId => (wishes || []).find(w => w.tmdb_id === tmdbId);
function wishButton(p, franchise) {
  wishParts[p.tmdb_id] = { p, franchise };
  return wishOf(p.tmdb_id)
    ? `<button class="btn small ghost wish-btn on" data-unwish="${p.tmdb_id}" title="Take it off the wish list">♥ On wish list</button>`
    : `<button class="btn small ghost wish-btn" data-wish="${p.tmdb_id}" title="Add it to Extra tools → Wish List, to look for it">♡ Wish list</button>`;
}
document.addEventListener("click", async e => {
  const add = e.target.closest("[data-wish]"), del = e.target.closest("[data-unwish]");
  if (!add && !del) return;
  e.preventDefault();
  const b = add || del, tmdbId = Number(b.dataset.wish || b.dataset.unwish), info = wishParts[tmdbId];
  b.disabled = true;
  try {
    if (add && info) {
      const { p, franchise } = info;
      wishes = (await api("/api/wishlist", { method: "POST", body: { tmdb_id: p.tmdb_id, imdb_id: p.imdb_id, title: p.title,
        original_title: p.original_title, year: p.year, poster: p.poster, franchise } })).wishes;
      toast(`${p.title} is on your wish list`, "ok");
    } else if (del) {
      const w = wishOf(tmdbId);
      if (w) wishes = (await api(`/api/wishlist/${w.id}`, { method: "DELETE" })).wishes;
    }
    b.outerHTML = wishButton(info.p, info.franchise);
  } catch (err) { toast(err.message, "err"); b.disabled = false; }
});

// Where a wished film should go so its franchise stays together (wishlist.placement).
function placeHtml(w) {
  const p = w.place;
  if (!p) return w.franchise ? `<div class="wish-place faint">No film of ${esc(w.franchise)} is on a drive yet: any drive will do.</div>` : "";
  const tight = p.free != null && p.free < 20e9;
  return `<div class="wish-place" title="${esc(`${p.films} of the ${p.total} ${w.franchise} film${p.total === 1 ? "" : "s"} you have are on ${p.drive}`)}">
      Put on <a href="#/drive/${encodeURIComponent(p.drive)}"><b>${esc(p.drive)}</b></a>${p.res ? ` · ${esc(p.res)}` : ""}
      <span class="faint">· ${p.films} of ${p.total} there${p.free != null ? ` · <span class="${tight ? "over-note" : ""}">${fmtBytes(Math.max(0, p.free))} free</span>` : ""}</span>
      ${p.folder && p.folder.toLowerCase() !== (p.res || "").toLowerCase() ? `<div class="faint wish-folder">in <code>${esc(p.folder)}</code></div>` : ""}
      ${p.others.length ? `<div class="faint">Also on ${p.others.map(o => `${esc(o.drive)} (${o.films})`).join(", ")}: <a href="#/organize">Organize</a> can bring them together</div>` : ""}
    </div>`;
}

async function renderWishlist() {
  view.innerHTML = `
    <a class="back-link" href="#/tools"><svg viewBox="0 0 24 24"><path d="M15 18l-6-6 6-6"/></svg>Extra tools</a>
    <div class="page-head"><div><h1>Wish List</h1>
      <div class="sub">Films to look for. Add them from <a href="#/tools/collections?tab=missing" style="color:var(--accent)">Update Collection → Missing films</a>.
        A film leaves this list by itself once a scan of a drive (or a movie info fetch) finds it in the catalogue, in any version.
        Each film says which drive to put it on to keep its franchise together.</div></div></div>
    <div id="wlBody"><div class="loading">Loading…</div></div>`;
  let r;
  try { r = await api("/api/wishlist"); }
  catch (e) { $("#wlBody").innerHTML = `<div class="empty"><h2>Could not load</h2><p>${esc(e.message)}</p></div>`; return; }
  wishes = r.wishes;
  if (r.found?.length) toast(`Found in the catalogue now, taken off the wish list: ${r.found.map(w => w.title).join(", ")}`, "ok");
  let filter = "", drive = "";          // drive: "" all, "-" no drive suggested, else the suggested drive
  const body = $("#wlBody");
  const draw = () => {
    if (!wishes.length) {
      body.innerHTML = `<div class="empty"><h2>Your wish list is empty</h2><p>On Update Collection → Missing films, press ♡ Wish list on a film you want to find.</p></div>`;
      return;
    }
    const per = {};
    wishes.forEach(w => { const d = w.place?.drive || "-"; per[d] = (per[d] || 0) + 1; });
    if (drive && !per[drive]) drive = "";
    const shown = wishes.filter(w => (!drive || (w.place?.drive || "-") === drive)
      && (!filter || db_norm(`${w.title} ${w.original_title || ""} ${w.franchise || ""}`).includes(db_norm(filter))));
    const labels = Object.keys(per).filter(d => d !== "-").sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
    body.innerHTML = `<div class="toolbar rv-tools"><span class="faint">${shown.length === wishes.length ? "" : `${shown.length} of `}${wishes.length} film${wishes.length === 1 ? "" : "s"}</span>
        <span class="spacer" style="flex:1"></span>
        <label class="inline faint" style="gap:6px">To put on <select id="wlDrive" title="Show the films whose suggested drive is this one">
          <option value="">All drives</option>
          ${labels.map(d => `<option value="${esc(d)}" ${d === drive ? "selected" : ""}>${esc(d)} (${per[d]})</option>`).join("")}
          ${per["-"] ? `<option value="-" ${drive === "-" ? "selected" : ""}>No drive suggested (${per["-"]})</option>` : ""}
        </select></label>
        <input type="text" id="wlFilter" placeholder="Filter" style="width:200px" value="${esc(filter)}">
        <button class="btn small" id="wlCopy" title="Copy every title with its year, one per line">Copy the list</button></div>
      <div class="wish-grid">${shown.map(w => `<div class="wish-card">
          <img loading="lazy" src="${esc(w.poster || "/noposter.jpeg")}" alt="" onerror="this.src='/noposter.jpeg'">
          <div><div class="t">${esc(w.title)}</div>
            <div class="faint">${esc(w.year || "")}${w.franchise ? ` · ${esc(w.franchise)}` : ""}</div>
            ${w.original_title && db_norm(w.original_title) !== db_norm(w.title) ? `<div class="faint">${esc(w.original_title)}</div>` : ""}
            ${placeHtml(w)}
            <div class="miss-links">${w.tmdb_id ? `<a href="https://www.themoviedb.org/movie/${w.tmdb_id}" target="_blank" rel="noopener">TMDB</a>` : ""}${w.imdb_id ? ` <a href="https://www.imdb.com/title/${esc(w.imdb_id)}/" target="_blank" rel="noopener">IMDb</a>` : ""}</div>
            <div class="acts"><button class="btn small" data-copy="${w.id}" title="Copy “title year” to search for it">Copy title</button>
              <button class="btn small ghost" data-remove="${w.id}">Remove</button></div>
            <div class="faint" style="font-size:11.5px;margin-top:4px">Added ${esc((w.added_at || "").slice(0, 10))}</div></div>
        </div>`).join("") || `<div class="muted">Nothing matches the filter.</div>`}</div>`;
    $("#wlDrive").onchange = e => { drive = e.target.value; draw(); };
    $("#wlFilter").oninput = e => { filter = e.target.value.trim(); const at = e.target.selectionStart; draw(); const f = $("#wlFilter"); f.focus(); f.setSelectionRange(at, at); };
    $("#wlCopy").onclick = () => navigator.clipboard.writeText(shown.map(w => `${w.title}${w.year ? ` ${w.year}` : ""}`).join("\n"))
      .then(() => toast(`Copied ${shown.length} title${shown.length === 1 ? "" : "s"}`, "ok"), () => toast("Could not copy", "err"));
  };
  body.addEventListener("click", async e => {
    const c = e.target.closest("[data-copy]"), d = e.target.closest("[data-remove]");
    if (c) {
      const w = wishes.find(x => x.id === Number(c.dataset.copy));
      navigator.clipboard.writeText(`${w.title}${w.year ? ` ${w.year}` : ""}`).then(() => toast("Copied", "ok"), () => toast("Could not copy", "err"));
    } else if (d) {
      d.disabled = true;
      try { wishes = (await api(`/api/wishlist/${d.dataset.remove}`, { method: "DELETE" })).wishes; draw(); }
      catch (err) { toast(err.message, "err"); d.disabled = false; }
    }
  });
  draw();
}

// Update Collection → Missing films: a TMDB franchise's films and which you have (any drive, any version).
// kept a minute only: a scan or a fetch meanwhile can make a franchise complete
const missingCache = {};
async function loadMissing(cid) {
  const c = missingCache[cid];
  if (c && Date.now() - c.at < 60000) return c.p;
  const p = api(`/api/tools/collections/missing/${cid}`).catch(e => { delete missingCache[cid]; return { error: e.message }; });
  missingCache[cid] = { p, at: Date.now() };
  return p;
}
function missingHtml(r, { all = false } = {}) {
  if (r.error) return `<div class="danger-text">${esc(r.error)}</div>`;
  const show = r.parts.filter(p => all || !p.owned);
  const head = r.missing
    ? `<b class="miss-n">${r.missing} missing</b> · you have ${r.parts.length - r.missing} of ${r.parts.length}`
    : `<span class="ok-text">Complete: you have all ${r.parts.length} films</span>`;
  return `<div class="miss-head">${head}</div>
    ${show.length ? `<div class="miss-parts">${show.map(p => `<div class="miss-part ${p.owned ? "owned" : "missing"}">
        <img loading="lazy" src="${esc(p.poster || "/noposter.jpeg")}" alt="" onerror="this.src='/noposter.jpeg'">
        <div><div class="t">${p.owned ? `<a href="#" data-open="${p.item_id}">${esc(p.title)}</a>` : esc(p.title)}</div>
          <div class="faint">${esc(p.year || "no date")}${p.owned ? " · you have it" : " · missing"}</div>
          <div class="miss-links"><a href="https://www.themoviedb.org/movie/${p.tmdb_id}" target="_blank" rel="noopener">TMDB</a>${p.imdb_id ? ` <a href="https://www.imdb.com/title/${esc(p.imdb_id)}/" target="_blank" rel="noopener">IMDb</a>` : ""}</div>
          ${p.owned ? "" : wishButton(p, r.name)}</div>
      </div>`).join("")}</div>` : ""}`;
}

async function renderMissingFilms(body) {
  body.innerHTML = `<div class="loading">Listing your TMDB franchises…</div>`;
  await loadWishes();
  let d;
  try { d = await api("/api/tools/collections/franchises"); }
  catch (e) { body.innerHTML = `<div class="empty"><h2>Could not list</h2><p>${esc(e.message)}</p></div>`; return; }
  const list = d.franchises, t = d.tmdb || {};
  if (!t.key_set) { body.innerHTML = `<div class="empty"><h2>TMDB key needed</h2><p>Missing films come from TMDB. <a href="#/settings" style="color:var(--accent)">Set a TMDB key in Settings</a>.</p></div>`; return; }
  const note = t.films > t.checked ? `<div class="org-note" style="margin-bottom:12px">${fmtInt(t.films - t.checked)} of ${fmtInt(t.films)} films have not been looked up on TMDB yet, so some franchises may be missing here.
      <a href="#/organize" style="color:var(--accent)">Look up franchises on the Organize page</a>.</div>` : "";
  let onlyMissing = localStorage.getItem("cv.missOnly") !== "0", minOwned = Number(localStorage.getItem("cv.missMin") || 2), filter = "", running = false;
  body.innerHTML = `${note}
    <div class="toolbar rv-tools">
      <span class="faint" id="mfSum"></span><span class="spacer" style="flex:1"></span>
      <input type="text" id="mfFilter" placeholder="Filter by franchise" style="width:200px">
      <select id="mfMin" title="Only franchises of which you have at least this many films">
        ${[1, 2, 3].map(n => `<option value="${n}" ${n === minOwned ? "selected" : ""}>You have ${n}+ of it</option>`).join("")}</select>
      <label class="inline"><input type="checkbox" id="mfOnly" ${onlyMissing ? "checked" : ""}> Only franchises with missing films</label>
      <button class="btn primary small" id="mfAll">Check all</button>
    </div>
    <div class="miss-list" id="mfList"></div>`;
  const shown = () => list.filter(f => f.owned >= minOwned && (!filter || db_norm(f.name).includes(db_norm(filter))));
  const draw = () => {
    const fs = shown(), checked = fs.filter(f => f.result), missing = checked.filter(f => f.result.missing);
    $("#mfSum").textContent = `${fs.length} franchises · ${checked.length} checked · ${missing.length} with missing films (${missing.reduce((n, f) => n + f.result.missing, 0)} films)`;
    $("#mfList").innerHTML = fs.filter(f => !onlyMissing || !f.result || f.result.missing || f.result.error).map(f => `
      <div class="miss-card" data-cid="${f.cid}">
        <div class="uc-head"><b>${esc(f.name)}</b><span class="faint">you have ${f.owned}</span><span class="spacer" style="flex:1"></span>
          ${f.result ? "" : `<button class="btn small" data-check="${f.cid}">Check</button>`}</div>
        ${f.result ? missingHtml(f.result) : ""}
      </div>`).join("") || `<div class="muted">${list.length ? "Nothing to show: untick “Only franchises with missing films”, or press Check all." : "No TMDB franchise in the catalogue yet."}</div>`;
  };
  const check = async f => { f.result = await loadMissing(f.cid); };
  $("#mfList").addEventListener("click", async e => {
    const o = e.target.closest("[data-open]");
    if (o) { e.preventDefault(); return openItem(Number(o.dataset.open)); }
    const b = e.target.closest("[data-check]");
    if (!b) return;
    b.disabled = true; b.textContent = "Checking…";
    await check(list.find(f => f.cid === Number(b.dataset.check)));
    draw();
  });
  $("#mfFilter").oninput = e => { filter = e.target.value.trim(); draw(); };
  $("#mfMin").onchange = e => { minOwned = Number(e.target.value); localStorage.setItem("cv.missMin", minOwned); draw(); };
  $("#mfOnly").onchange = e => { onlyMissing = e.target.checked; localStorage.setItem("cv.missOnly", onlyMissing ? "1" : "0"); draw(); };
  $("#mfAll").onclick = async e => {
    if (running) { running = false; return; }
    running = true;
    const b = e.target, todo = shown().filter(f => !f.result);
    let n = 0;
    const worker = async () => {
      while (running && todo.length) {
        const f = todo.shift();
        await check(f);
        b.textContent = `Stop (${++n} of ${n + todo.length})`;
        if (n % 4 === 0) draw();
      }
    };
    b.textContent = "Stop";
    await Promise.all([worker(), worker(), worker(), worker()]);
    running = false;
    b.textContent = "Check all";
    draw();
  };
  draw();
}

/* Update Collection: film franchises with all their titles together on one drive get the franchise name as collection. */
async function renderCollections(params) {
  const tab = params?.get("tab") === "missing" ? "missing" : "set";
  view.innerHTML = `
    <a class="back-link" href="#/tools"><svg viewBox="0 0 24 24"><path d="M15 18l-6-6 6-6"/></svg>Extra tools</a>
    <div class="seg" style="margin:4px 0 14px">
      <button class="${tab === "set" ? "on" : ""}" onclick="location.hash='#/tools/collections'">Set collection</button>
      <button class="${tab === "missing" ? "on" : ""}" onclick="location.hash='#/tools/collections?tab=missing'">Missing films</button></div>
    ${tab === "missing" ? `<div class="page-head"><div><h1>Missing films</h1>
      <div class="sub">For every TMDB franchise you have films of, the films of it you do not have on any drive, in any version. Released films you are
        missing are listed; films not released yet are left out. Found by title and year, or by IMDb ID. Nothing is changed.</div></div></div>
      <div id="mfBody"></div>` : `<div class="page-head"><div><h1>Update Collection</h1>
      <div class="sub">Film franchises whose titles (two or more, in one resolution) are all together on one drive, where some of them have no
        collection yet; a franchise still spread over drives waits until Organize has brought it together. Ticked
        franchises give those titles the franchise's name as collection ("Harry Potter"); titles that already have a collection keep it.
        Franchises are found as on the Organize page (TMDB franchise, your collections, similar names) and each resolution separately.
        Press Set next to a name to set that franchise now, or tick several and set them together; nothing is ticked at first.
        Under each franchise, its copies elsewhere (other drives and resolutions, 3D, TrueHD, UHD) can be ticked to get the name too.
        Only the catalogue changes, and you can undo it afterwards.</div></div></div>
    <div id="ucBody"><div class="loading">Looking for franchises…</div></div>`}`;
  if (tab === "missing") return renderMissingFilms($("#mfBody"));
  let plan;
  loadWishes();
  try { plan = await api("/api/tools/collections"); }
  catch (e) { $("#ucBody").innerHTML = `<div class="empty"><h2>Could not look</h2><p>${esc(e.message)}</p></div>`; return; }
  const list = plan.groups, body = $("#ucBody"), t = plan.tmdb || {};
  const tmdbNote = t.key_set && t.films > t.checked
    ? `<div class="org-note" style="margin-bottom:12px">${fmtInt(t.films - t.checked)} of ${fmtInt(t.films)} films have not been looked up on TMDB yet, so their franchises may be missing here.
        <a href="#/organize" style="color:var(--accent)">Look up franchises on the Organize page</a>, then come back.</div>` : "";
  if (!list.length) {
    body.innerHTML = `${tmdbNote}<div class="empty"><h2>Nothing to update</h2><p>Every franchise's titles that are together on one drive already have a collection.</p></div>`;
    return;
  }
  const ticked = new Set();          // nothing ticked at first: the user picks, or presses Set on one card
  const doneSet = {};                // key -> {changed, undo} for cards set one at a time
  const extra = {};                  // key -> Set of ids of copies elsewhere (other drives, 3D, TrueHD, UHD) ticked too
  const extraOf = g => [...(extra[g.key] || [])];
  const nameOf = g => g.name.trim();
  const changing = g => g.fill + extraOf(g).length;
  const payload = g => ({ name: nameOf(g), drive: g.drive, ids: g.members.filter(x => !x.collection).map(x => x.id), extra: extraOf(g) });
  const version = e => [e.remark, e.quality].filter(Boolean).join(" ") || "version unknown";
  let filter = "";
  body.innerHTML = `${tmdbNote}
    <div class="toolbar rv-tools">
      <span class="faint">${list.length} franchise${list.length === 1 ? "" : "s"} · ${fmtInt(list.reduce((n, g) => n + g.fill, 0))} titles without a collection</span>
      <span class="spacer" style="flex:1"></span>
      <input type="text" id="ucFilter" placeholder="Filter by name or title" style="width:220px">
      <button class="btn small" data-uc="all">Tick all</button>
      <button class="btn small" data-uc="none">Untick all</button>
      <button class="btn small" data-uc="likely">Tick the likely ones</button>
    </div>
    <div id="ucList" class="uc-list"></div>
    <div class="bulkbar scan-foot"><b id="ucCount"></b><span class="spacer" style="flex:1"></span>
      <button class="btn primary" id="ucGo"></button></div>`;
  const shown = () => list.filter(g => !filter || db_norm(`${g.name} ${g.members.map(m => m.title).join(" ")}`).includes(db_norm(filter)));
  const todo = () => list.filter(g => ticked.has(g.key) && g.name.trim() && !doneSet[g.key]);
  const count = () => {
    const gs = todo(), n = gs.reduce((a, g) => a + changing(g), 0);
    $("#ucCount").textContent = `${gs.length} of ${list.filter(g => !doneSet[g.key]).length} franchises ticked`;
    $("#ucGo").textContent = `Set the collection of ${n} title${n === 1 ? "" : "s"}…`;
    $("#ucGo").disabled = !n;
  };
  const draw = () => {
    $("#ucList").innerHTML = shown().map(g => doneSet[g.key] ? `
      <div class="uc-card done" data-key="${esc(g.key)}">
        <div class="uc-head"><span class="uc-ok">✓</span><b>${esc(g.name.trim())}</b>
          <span class="org-res">${esc(g.res)}</span><span class="drive-cell">${esc(g.drive)}</span>
          <span class="faint">set as the collection of ${doneSet[g.key].changed} title${doneSet[g.key].changed === 1 ? "" : "s"}</span>
          <span class="spacer" style="flex:1"></span>
          ${doneSet[g.key].undo ? `<button class="btn small" data-undo="1">Undo</button>` : ""}</div>
      </div>` : `
      <div class="uc-card ${ticked.has(g.key) ? "on" : ""}" data-key="${esc(g.key)}">
        <div class="uc-head">
          <input type="checkbox" class="uc-tick" ${ticked.has(g.key) ? "checked" : ""} aria-label="Tick">
          <input type="text" class="uc-name" value="${esc(g.name)}" title="The collection name to give; edit it if you like">
          <button class="btn small primary" data-set="1" title="Give this franchise's titles without a collection this name now">Set</button>
          ${g.own ? `<span class="faint" title="Titles of this franchise on ${esc(g.drive)} already use this collection name">your name</span>` : ""}
          <span class="org-res">${esc(g.res)}</span>
          <span class="drive-cell">${esc(g.drive)}</span>
          <span class="faint">all ${g.of} titles on this drive</span>
          ${g.signals.map(s => `<span class="chip">${esc(s)}</span>`).join("")}
          ${g.cid ? `<span class="spacer" style="flex:1"></span><button class="btn small ghost" data-miss="${g.cid}" title="Which films of this franchise you do not have (TMDB)">Check missing</button>` : ""}
        </div>
        <div class="uc-missing" data-for="${g.cid || ""}"></div>
        <div class="uc-members">${g.members.map(m => `<span class="uc-m ${m.collection ? "keeps" : ""}" title="${m.collection ? `Keeps its collection “${esc(m.collection)}”` : "Gets the collection"}">
            <a href="#" data-open="${m.id}">${esc(m.title)}</a>${m.year ? ` <span class="faint">${esc(m.year)}</span>` : ""}
            ${m.collection ? ` <span class="faint">· keeps “${esc(m.collection)}”</span>` : ""}</span>`).join("")}</div>
        ${g.elsewhere?.length ? `<details class="uc-else" ${extra[g.key]?.size ? "open" : ""}>
          <summary>${g.elsewhere.length} more cop${g.elsewhere.length === 1 ? "y" : "ies"} of this franchise elsewhere
            <span class="faint">(other drives, resolutions, 3D, TrueHD, UHD)${extra[g.key]?.size ? ` · ${extra[g.key].size} ticked` : ""}</span></summary>
          <div class="uc-else-tools"><button class="btn small" data-else="all">Tick all</button><button class="btn small" data-else="none">Untick all</button>
            <span class="faint">Ticked copies get the name too, replacing a collection they have (undo puts it back).</span></div>
          ${g.elsewhere.map(e => { const same = e.collection && e.collection === nameOf(g); return `<label class="uc-e ${same ? "same" : ""}">
            <input type="checkbox" data-extra="${e.id}" ${same ? "disabled checked" : extra[g.key]?.has(e.id) ? "checked" : ""}>
            <a href="#" data-open="${e.id}">${esc(e.title)}</a>${e.year ? ` <span class="faint">${esc(e.year)}</span>` : ""}
            <span class="chip">${esc(version(e))}</span><span class="drive-cell">${esc(e.drive || "")}</span>
            <span class="faint">${same ? "already in this collection" : e.collection ? `has “${esc(e.collection)}”` : "no collection"}</span></label>`; }).join("")}
        </details>` : ""}
      </div>`).join("") || `<div class="muted">Nothing matches the filter.</div>`;
    count();
  };
  const ucList = $("#ucList");
  ucList.addEventListener("change", e => {
    const card = e.target.closest(".uc-card");
    if (card && e.target.matches("[data-extra]")) {
      const s = extra[card.dataset.key] ||= new Set(), id = Number(e.target.dataset.extra);
      if (e.target.checked) s.add(id); else s.delete(id);
      const sum = card.querySelector(".uc-else summary .faint");
      if (sum) sum.textContent = `(other drives, resolutions, 3D, TrueHD, UHD)${s.size ? ` · ${s.size} ticked` : ""}`;
      return count();
    }
    if (!card || !e.target.matches(".uc-tick")) return;
    if (e.target.checked) ticked.add(card.dataset.key); else ticked.delete(card.dataset.key);
    card.classList.toggle("on", e.target.checked);
    count();
  });
  ucList.addEventListener("input", e => {
    if (!e.target.matches(".uc-name")) return;
    list.find(g => g.key === e.target.closest(".uc-card").dataset.key).name = e.target.value;
    e.target.parentElement.querySelector("[data-set]").disabled = !e.target.value.trim();
    count();
  });
  ucList.addEventListener("click", async e => {
    const a = e.target.closest("[data-open]");
    if (a) { e.preventDefault(); return openItem(Number(a.dataset.open)); }
    const card = e.target.closest(".uc-card"), g = card && list.find(x => x.key === card.dataset.key);
    const el = e.target.closest("[data-else]");
    if (el && g) {
      const s = extra[g.key] ||= new Set();
      for (const x of g.elsewhere) if (!(x.collection && x.collection === nameOf(g))) el.dataset.else === "all" ? s.add(x.id) : s.delete(x.id);
      return draw();
    }
    const set = e.target.closest("[data-set]");
    if (set && g) {             // this franchise only, right away (undo on the card)
      set.disabled = true; set.textContent = "Setting…";
      try {
        const res = await api("/api/tools/collections/apply", { method: "POST",
          body: { groups: [payload(g)] } });
        doneSet[g.key] = res;
        ticked.delete(g.key);
        refreshAfterChange();
        draw();
      } catch (err) { toast(err.message, "err"); set.disabled = false; set.textContent = "Set"; }
      return;
    }
    const u = e.target.closest("[data-undo]");
    if (u && g) {
      u.disabled = true;
      try {
        const r = await api("/api/tools/collections/undo", { method: "POST", body: { token: doneSet[g.key].undo } });
        toast(`Restored ${r.restored} title${r.restored === 1 ? "" : "s"}`, "ok");
        delete doneSet[g.key];
        refreshAfterChange();
        draw();
      } catch (err) { toast(err.message, "err"); u.disabled = false; }
      return;
    }
    const b = e.target.closest("[data-miss]");
    if (!b) return;
    b.disabled = true; b.textContent = "Checking…";
    const r = await loadMissing(Number(b.dataset.miss));
    $(".uc-missing", b.closest(".uc-card")).innerHTML = missingHtml(r);
    b.remove();
  });
  $("#ucFilter").oninput = e => { filter = e.target.value.trim(); draw(); };
  $$("[data-uc]", body).forEach(b => b.onclick = () => {
    for (const g of shown()) {
      if (doneSet[g.key]) continue;
      if (b.dataset.uc === "all" || (b.dataset.uc === "likely" && g.likely)) ticked.add(g.key); else ticked.delete(g.key);
    }
    draw();
  });
  $("#ucGo").onclick = () => {
    const gs = todo(), n = gs.reduce((a, g) => a + changing(g), 0);
    const m = modal(`<div class="modal-body">
        <h2>Set the collection of ${n} title${n === 1 ? "" : "s"}?</h2>
        <p class="faint">Only titles without a collection get one; only the catalogue changes. You can undo it afterwards.</p>
        <div class="ren-confirm"><table>${gs.map(g => `<tr><td><b>${esc(g.name.trim())}</b> <span class="faint">${esc(g.res)} · ${esc(g.drive)}</span></td>
          <td>${g.members.filter(x => !x.collection).map(x => esc(x.title)).join(", ")}${extraOf(g).length ? `<div class="faint">and elsewhere: ${g.elsewhere.filter(x => extra[g.key].has(x.id)).map(x => `${esc(x.title)} (${esc(version(x))}, ${esc(x.drive || "")})`).join(", ")}</div>` : ""}</td></tr>`).join("")}</table></div>
      </div>
      <div class="modal-foot"><button class="btn" data-act="cancel">Cancel</button><button class="btn primary" data-act="go">Update</button></div>`);
    m.on("cancel", m.close);
    m.on("go", async b => {
      b.disabled = true; b.textContent = "Updating…";
      try {
        const res = await api("/api/tools/collections/apply", { method: "POST",
          body: { groups: gs.map(payload) } });
        m.close();
        const done = modal(`<div class="modal-body"><h2>Set the collection of ${res.changed} title${res.changed === 1 ? "" : "s"}</h2>
            <p class="faint">The library's collection filter and the Organize page use it from now on.</p></div>
          <div class="modal-foot">${res.undo ? `<button class="btn" data-act="undo">Undo</button>` : ""}<button class="btn primary" data-act="ok">Done</button></div>`,
          { narrow: true, onClose: () => { refreshAfterChange(); renderCollections(); } });
        done.on("ok", done.close);
        done.on("undo", async () => {
          try { const r = await api("/api/tools/collections/undo", { method: "POST", body: { token: res.undo } }); toast(`Restored ${r.restored} titles`, "ok"); done.close(); }
          catch (e) { toast(e.message, "err"); }
        });
      } catch (e) { toast(e.message, "err"); b.disabled = false; b.textContent = "Try again"; }
    });
  };
  draw();
}

/* IMDb folder names: rename matched films' folders on a connected drive to IMDb's "Title [Year]". */
async function renderFolderNames(params) {
  await loadMounted();
  const drives = Object.keys(state.mounted || {}).filter(l => (state.drives || []).every(d => d.label !== l || d.media !== "disc")).sort();
  const drive = params.get("drive") || "";
  if (drive && !drives.includes(drive)) drives.unshift(drive);
  view.innerHTML = `
    <a class="back-link" href="#/tools"><svg viewBox="0 0 24 24"><path d="M15 18l-6-6 6-6"/></svg>Extra tools</a>
    <div class="page-head"><div><h1>IMDb folder names</h1>
      <div class="sub">Renames the folders of matched films to IMDb's title and year, as "Title [Year]", keeping what the name has after
        the year ("KR NoSub", "TrueHD", "WebR"). Only films whose folder name differs are listed. Spelling fixes are ticked for you;
        a really different name (an English IMDb title for a film you named by its original title) is not. Series are left out.
        Nothing is renamed until you confirm, and you can undo it afterwards.</div></div>
      <div class="inline"><select id="fnDrive"><option value="">Choose a connected drive…</option>
        ${drives.map(l => `<option value="${esc(l)}" ${l === drive ? "selected" : ""}>${esc(l)}${state.mounted[l] ? ` (${esc(state.mounted[l])})` : ""}</option>`).join("")}
      </select></div></div>
    <div id="fnBody">${drives.length ? (drive ? `<div class="loading">Reading folder names on ${esc(drive)}…</div>` : "")
      : `<div class="empty"><h2>No drive connected</h2><p>Connect a drive that has been scanned (and marked) to rename its folders.</p></div>`}</div>`;
  $("#fnDrive").onchange = e => go("tools/foldernames", new URLSearchParams(e.target.value ? { drive: e.target.value } : {}));
  if (!drive) return;
  let plan;
  try { plan = await api(`/api/tools/foldernames?drive=${encodeURIComponent(drive)}`); }
  catch (e) { $("#fnBody").innerHTML = `<div class="empty"><h2>Could not read the drive</h2><p>${esc(e.message)}</p></div>`; return; }
  const list = plan.entries;
  list.forEach(d => { d.to = d.suggested; });
  const ticked = new Set(list.filter(d => d.likely).map(d => d.id));
  let filter = "", onlyOdd = false;
  const body = $("#fnBody");
  bindKeep(body, () => renderFolderNames(params));
  if (!list.length) {
    body.innerHTML = `<div class="empty"><h2>Every folder already has IMDb's name</h2>
      <p>${plan.checked} matched films checked on ${esc(drive)}${plan.not_found ? `; ${plan.not_found} were not found where the last scan saw them (rescan the drive)` : ""}.</p></div>
      ${keptHtml(plan.kept, "folder name")}`;
    return;
  }
  body.innerHTML = `
    <div class="toolbar rv-tools">
      <span class="faint">${list.length} of ${plan.checked} matched films on ${esc(drive)} at <code>${esc(plan.root)}</code> differ from IMDb${plan.not_found ? ` · ${plan.not_found} not found where the last scan saw them` : ""}</span>
      <span class="spacer" style="flex:1"></span>
      <input type="text" id="fnFilter" placeholder="Filter by name" style="width:200px">
      <button class="btn small" data-fn="all">Tick all</button>
      <button class="btn small" data-fn="none">Untick all</button>
      <button class="btn small" data-fn="likely" title="Tick the spelling fixes">Tick spelling fixes</button>
      <label class="inline"><input type="checkbox" id="fnOdd"> Only really different names</label>
    </div>
    ${keptHtml(plan.kept, "folder name")}
    <div class="rv-grid" id="fnGrid"></div>
    <div class="bulkbar scan-foot"><b id="fnCount"></b><span class="spacer" style="flex:1"></span>
      <button class="btn primary" id="fnGo"></button></div>`;
  const grid = $("#fnGrid");
  const shown = () => list.filter(d => (!onlyOdd || !d.likely) &&
    (!filter || db_norm(`${d.name} ${d.imdb_title}`).includes(db_norm(filter))));
  const todo = () => list.filter(d => ticked.has(d.id) && d.to !== d.name && !renameProblem(d.to));
  const count = () => {
    const n = todo().length;
    $("#fnCount").textContent = `${n} of ${list.length} ticked`;
    $("#fnGo").textContent = `Rename ${n} ${n === 1 ? "folder" : "folders"}…`;
    $("#fnGo").disabled = !n;
  };
  const draw = () => {
    grid.innerHTML = shown().map(d => {
      const p = d.to !== d.name ? renameProblem(d.to) : "The name did not change.";
      return `
      <div class="rv-card ${ticked.has(d.id) ? "on" : ""} ${d.likely ? "" : "odd"}" data-id="${d.id}">
        <label class="rv-tick"><input type="checkbox" ${ticked.has(d.id) ? "checked" : ""}></label>
        <div class="rv-poster" data-open>${posterHtml({ ...d, quality: null, drive: null }, { tags: false })}</div>
        <div class="rv-text">
          <div class="faint">${d.is_dir ? "Folder now" : "File now"}</div>
          <div class="fn-old" title="${esc(d.path)}">${esc(d.name)}</div>
          <div class="faint" style="margin-top:6px">IMDb</div>
          <div class="rv-imdb"><a href="https://www.imdb.com/title/${esc(d.imdb_id)}/" target="_blank" rel="noopener">${esc(d.imdb_title)}</a>
            <span class="muted">${esc(d.imdb_year)}</span></div>
          <div class="faint" style="margin-top:6px">New name</div>
          <input class="cell-in fn-new ${p && ticked.has(d.id) ? "bad" : ""}" data-new value="${esc(d.to)}" spellcheck="false">
          ${p && ticked.has(d.id) ? `<div class="ren-err">${esc(p)}</div>` : ""}
          <div class="inline" style="margin-top:8px;gap:6px">
            <button class="btn small ghost" data-open>Open · Wrong movie?</button>
            <button class="btn small ghost" data-keep="${d.id}" title="Keep this name (e.g. the Indonesian title); IMDb titles and IMDb folder names stop asking">Keep my name</button>
            ${d.to !== d.suggested ? `<button class="btn small ghost" data-reset>Back to IMDb's name</button>` : ""}
          </div>
        </div>
      </div>`;
    }).join("") || `<div class="muted">Nothing matches the filter.</div>`;
    count();
  };
  grid.addEventListener("change", e => {
    const card = e.target.closest(".rv-card");
    if (!card || !e.target.matches(".rv-tick input")) return;
    const id = Number(card.dataset.id);
    if (e.target.checked) ticked.add(id); else ticked.delete(id);
    draw();
  });
  grid.addEventListener("input", e => {
    if (!e.target.matches("[data-new]")) return;
    const d = list.find(x => x.id === Number(e.target.closest(".rv-card").dataset.id));
    d.to = e.target.value;
    ticked.add(d.id);
    count();
  });
  grid.addEventListener("focusout", e => { if (e.target.matches("[data-new]")) draw(); });
  grid.addEventListener("keydown", e => { if (e.target.matches("[data-new]") && e.key === "Enter") { e.preventDefault(); e.target.blur(); } });
  grid.addEventListener("click", e => {
    const card = e.target.closest(".rv-card");
    if (!card) return;
    const d = list.find(x => x.id === Number(card.dataset.id));
    if (e.target.closest("[data-open]")) return openItem(d.id);
    if (e.target.closest("[data-reset]")) { d.to = d.suggested; draw(); }
  });
  $("#fnFilter").oninput = e => { filter = e.target.value.trim(); draw(); };
  $("#fnOdd").onchange = e => { onlyOdd = e.target.checked; draw(); };
  $$("[data-fn]", body).forEach(b => b.onclick = () => {
    for (const d of shown()) {
      if (b.dataset.fn === "all" || (b.dataset.fn === "likely" && d.likely)) ticked.add(d.id); else ticked.delete(d.id);
    }
    draw();
  });
  const showResult = (res, undone) => {
    const ok = res.results.filter(x => x.ok).length, bad = res.results.length - ok;
    const m = modal(`<div class="modal-body">
        <h2>${undone ? "Undone" : "Renamed"} ${ok} of ${res.results.length}</h2>
        ${bad ? `<p style="color:#ff8b8b">${bad} could not be ${undone ? "changed back" : "renamed"}; see below.</p>` : ""}
        ${!undone && ok ? `<p class="faint">The catalogue now records the new folder names, so a rescan pairs them as before.</p>` : ""}
        <div class="ren-confirm"><table>${res.results.map(x => `<tr>
          <td>${x.ok ? "✓" : `<span style="color:#ff8b8b">✗</span>`}</td>
          <td>${esc(x.from || "")}</td><td class="faint">→</td><td><b>${esc(x.to)}</b>${x.error ? `<div class="ren-err">${esc(x.error)}</div>` : ""}</td></tr>`).join("")}</table></div>
      </div>
      <div class="modal-foot">${res.undo ? `<button class="btn ghost" data-act="undo">Undo these renames</button>` : ""}
        <button class="btn primary" data-act="done">Done</button></div>`, { onClose: () => { refreshAfterChange(); renderFolderNames(params); } });
    m.on("done", m.close);
    m.on("undo", async b => {
      b.disabled = true; b.textContent = "Undoing…";
      try {
        const r = await api("/api/tools/foldernames/undo", { method: "POST", body: { token: res.undo } });
        m.close();
        showResult(r, true);
      } catch (err) { toast(err.message, "err"); b.disabled = false; b.textContent = "Undo these renames"; }
    });
  };
  $("#fnGo").onclick = () => {
    const items = todo();
    const m = modal(`<div class="modal-body">
        <h2>Rename ${items.length} ${items.length === 1 ? "folder" : "folders"} on ${esc(drive)}?</h2>
        <p class="faint">Only the names change; nothing inside the folders is touched. You can undo it afterwards.</p>
        <div class="ren-confirm"><table>${items.map(d => `<tr><td>${esc(d.name)}</td><td class="faint">→</td><td><b>${esc(d.to)}</b></td></tr>`).join("")}</table></div>
      </div>
      <div class="modal-foot"><button class="btn" data-act="cancel">Cancel</button><button class="btn primary" data-act="go">Rename</button></div>`);
    m.on("cancel", m.close);
    m.on("go", async b => {
      b.disabled = true; b.textContent = "Renaming…";
      try {
        const res = await api("/api/tools/foldernames/apply", { method: "POST", body: { drive, renames: items.map(d => ({ id: d.id, to: d.to })) } });
        m.close();
        showResult(res, false);
      } catch (err) { toast(err.message, "err"); b.disabled = false; b.textContent = "Rename"; }
    });
  };
  draw();
}

// Names the user keeps (IMDb titles, IMDb folder names): a fold-out list with "Ask again" per title.
function keptHtml(kept, what) {
  if (!kept?.length) return "";
  return `<details class="kept-list"><summary>${kept.length} ${kept.length === 1 ? "title keeps" : "titles keep"} your ${what} <span class="faint">(not offered IMDb's)</span></summary>
    <div class="kept-rows">${kept.map(k => `<div class="kept-row"><b>${esc(k.name || k.title)}</b>${k.year ? ` <span class="faint">${esc(k.year)}</span>` : ""}
      <span class="faint">· IMDb: ${esc(k.imdb_title || "")}</span>
      <button class="btn small ghost" data-unkeep="${(k.ids || [k.id]).join(",")}">Ask again</button></div>`).join("")}</div></details>`;
}
function bindKeep(box, reload) {
  box.addEventListener("click", async e => {
    const keep = e.target.closest("[data-keep]"), un = e.target.closest("[data-unkeep]");
    if (!keep && !un) return;
    e.preventDefault(); e.stopPropagation();
    const b = keep || un, ids = b.dataset.keep ? b.dataset.keep.split(",").map(Number) : b.dataset.unkeep.split(",").map(Number);
    b.disabled = true;
    try {
      await api("/api/items/keep_name", { method: "POST", body: { ids, keep: !!keep } });
      toast(keep ? "Kept: this name is not offered IMDb's again (also for its copies)" : "It is offered IMDb's name again", "ok");
      reload();
    } catch (err) { toast(err.message, "err"); b.disabled = false; }
  }, true);
}

/* IMDb titles: give a drive's catalogue entries IMDb's title and year (the catalogue only; files are not touched). */
async function renderImdbTitles(params) {
  const drives = (state.drives || []).filter(d => d.media !== "disc").map(d => d.label);
  const drive = params.get("drive") || "";
  view.innerHTML = `
    <a class="back-link" href="#/tools"><svg viewBox="0 0 24 24"><path d="M15 18l-6-6 6-6"/></svg>Extra tools</a>
    <div class="page-head"><div><h1>IMDb titles</h1>
      <div class="sub">Lists the matched titles on one drive whose catalogued title or year differs from IMDb's, and gives them IMDb's.
        Only the catalogue changes: folders and files keep their names (use IMDb folder names for those). Confirmed matches and spelling
        fixes are ticked for you; a really different title or a doubtful match is not. Series keep their own years. You can undo it afterwards.</div></div>
      <div class="inline"><select id="itDrive"><option value="">Choose a drive…</option>
        ${drives.map(l => `<option value="${esc(l)}" ${l === drive ? "selected" : ""}>${esc(l)}</option>`).join("")}
      </select></div></div>
    <div id="itBody">${drive ? `<div class="loading">Comparing ${esc(drive)} with IMDb…</div>` : ""}</div>`;
  $("#itDrive").onchange = e => go("tools/imdbtitles", new URLSearchParams(e.target.value ? { drive: e.target.value } : {}));
  if (!drive) return;
  let plan;
  try { plan = await api(`/api/tools/imdbtitles?drive=${encodeURIComponent(drive)}`); }
  catch (e) { $("#itBody").innerHTML = `<div class="empty"><h2>Could not compare</h2><p>${esc(e.message)}</p></div>`; return; }
  const list = plan.entries, body = $("#itBody");
  bindKeep(body, () => renderImdbTitles(params));
  if (!list.length) {
    body.innerHTML = `<div class="empty"><h2>Every title already matches IMDb</h2><p>${plan.checked} matched titles checked on ${esc(drive)}.</p></div>
      ${keptHtml(plan.kept, "title")}`;
    return;
  }
  const ticked = new Set(list.filter(d => d.likely).map(d => d.id));
  list.forEach(d => { d.useTitle = !!d.imdb_title; d.useYear = !!d.imdb_year; });
  let filter = "", onlyOdd = false;
  const elsewhere = list.reduce((n, d) => n + d.copies_elsewhere, 0);
  body.innerHTML = `
    <div class="toolbar rv-tools">
      <span class="faint">${list.length} of ${plan.checked} matched titles on ${esc(drive)} differ from IMDb</span>
      <span class="spacer" style="flex:1"></span>
      <input type="text" id="itFilter" placeholder="Filter by title" style="width:200px">
      <button class="btn small" data-it="all">Tick all</button>
      <button class="btn small" data-it="none">Untick all</button>
      <button class="btn small" data-it="likely">Tick the likely ones</button>
      <label class="inline"><input type="checkbox" id="itOdd"> Only unticked-at-first</label>
    </div>
    ${keptHtml(plan.kept, "title")}
    <div class="rv-grid" id="itGrid"></div>
    <div class="bulkbar scan-foot"><b id="itCount"></b><span class="spacer" style="flex:1"></span>
      ${elsewhere ? `<label class="inline" title="Copies with the same catalogued title and IMDb match on other drives"><input type="checkbox" id="itCopies"> Also change copies on other drives</label>` : ""}
      <button class="btn primary" id="itGo"></button></div>`;
  const grid = $("#itGrid");
  const shown = () => list.filter(d => (!onlyOdd || !d.likely) &&
    (!filter || db_norm(`${d.title} ${d.imdb_title || ""}`).includes(db_norm(filter))));
  const todo = () => list.filter(d => ticked.has(d.id) && (d.useTitle || d.useYear));
  const count = () => {
    const n = todo().length;
    $("#itCount").textContent = `${n} of ${list.length} ticked`;
    $("#itGo").textContent = `Use IMDb's for ${n} ${n === 1 ? "title" : "titles"}…`;
    $("#itGo").disabled = !n;
  };
  const line = (d, key, label, mine, theirs) => `
    <label class="name-fix it-fix"><input type="checkbox" data-part="${key}" ${d[key] ? "checked" : ""}>
      <span class="nf-label">${label}</span><span class="nf-old">${esc(mine ?? "—")}</span>
      <span class="nf-arrow">→</span><span class="nf-new">${esc(theirs)}</span></label>`;
  const draw = () => {
    grid.innerHTML = shown().map(d => `
      <div class="rv-card ${ticked.has(d.id) ? "on" : ""} ${d.likely ? "" : "odd"}" data-id="${d.id}">
        <label class="rv-tick"><input type="checkbox" ${ticked.has(d.id) ? "checked" : ""}></label>
        <div class="rv-poster" data-open>${posterHtml({ ...d, quality: null, drive: null }, { tags: false })}</div>
        <div class="rv-text">
          <div class="rv-imdb"><a href="https://www.imdb.com/title/${esc(d.imdb_id)}/" target="_blank" rel="noopener">IMDb ${esc(d.imdb_id)}</a>
            <span class="muted">${esc(d.imdb_year_text || "")}</span>${d.manual ? ` <span class="chip ok">confirmed</span>` : ""}</div>
          ${d.imdb_title ? line(d, "useTitle", "Title", d.title, d.imdb_title) : `<div class="faint" style="margin:4px 0">${esc(d.title)}</div>`}
          ${d.imdb_year ? line(d, "useYear", "Year", d.year, d.imdb_year) : ""}
          ${d.seasons ? `<div class="faint">${d.seasons} season${d.seasons === 1 ? "" : "s"} on this drive</div>` : ""}
          ${d.copies_elsewhere ? `<div class="faint">${d.copies_elsewhere} cop${d.copies_elsewhere === 1 ? "y" : "ies"} on other drives</div>` : ""}
          ${d.doubt.length ? `<div class="danger-text" style="font-size:12px;margin-top:4px">Doubtful match: ${esc(d.doubt.join(", "))}</div>` : ""}
          <div class="inline" style="margin-top:8px;gap:6px">
            <button class="btn small ghost" data-open>Open · Wrong movie?</button>
            <button class="btn small ghost" data-keep="${d.ids.join(",")}" title="Keep this title (e.g. the Indonesian one); IMDb titles and IMDb folder names stop asking">Keep my name</button></div>
        </div>
      </div>`).join("") || `<div class="muted">Nothing matches the filter.</div>`;
    count();
  };
  grid.addEventListener("change", e => {
    const card = e.target.closest(".rv-card");
    if (!card) return;
    const d = list.find(x => x.id === Number(card.dataset.id));
    if (e.target.matches(".rv-tick input")) { if (e.target.checked) ticked.add(d.id); else ticked.delete(d.id); }
    else if (e.target.dataset.part) { d[e.target.dataset.part] = e.target.checked; if (e.target.checked) ticked.add(d.id); }
    draw();
  });
  grid.addEventListener("click", e => {
    const card = e.target.closest(".rv-card");
    if (card && e.target.closest("[data-open]")) openItem(Number(card.dataset.id));
  });
  $("#itFilter").oninput = e => { filter = e.target.value.trim(); draw(); };
  $("#itOdd").onchange = e => { onlyOdd = e.target.checked; draw(); };
  $$("[data-it]", body).forEach(b => b.onclick = () => {
    for (const d of shown()) {
      if (b.dataset.it === "all" || (b.dataset.it === "likely" && d.likely)) ticked.add(d.id); else ticked.delete(d.id);
    }
    draw();
  });
  $("#itGo").onclick = () => {
    const items = todo(), copies = !!$("#itCopies")?.checked;
    const m = modal(`<div class="modal-body">
        <h2>Use IMDb's title or year for ${items.length} ${items.length === 1 ? "title" : "titles"} on ${esc(drive)}?</h2>
        <p class="faint">Only the catalogue changes; folders and files keep their names.${copies ? " Copies on other drives change too." : ""} You can undo it afterwards.</p>
        <div class="ren-confirm"><table>${items.map(d => `<tr><td>${esc(d.title)}${d.year ? ` (${d.year})` : ""}</td><td class="faint">→</td>
          <td><b>${esc(d.useTitle && d.imdb_title ? d.imdb_title : d.title)}${(d.useYear && d.imdb_year) || d.year ? ` (${d.useYear && d.imdb_year ? d.imdb_year : d.year})` : ""}</b></td></tr>`).join("")}</table></div>
      </div>
      <div class="modal-foot"><button class="btn" data-act="cancel">Cancel</button><button class="btn primary" data-act="go">Update</button></div>`);
    m.on("cancel", m.close);
    m.on("go", async b => {
      b.disabled = true; b.textContent = "Updating…";
      try {
        const changes = items.map(d => ({ ids: d.ids, ...(d.useTitle && d.imdb_title ? { title: d.imdb_title } : {}), ...(d.useYear && d.imdb_year ? { year: d.imdb_year } : {}) }));
        const res = await api("/api/tools/imdbtitles/apply", { method: "POST", body: { drive, changes, copies } });
        m.close();
        const done = modal(`<div class="modal-body"><h2>Updated ${res.changed} catalogue ${res.changed === 1 ? "entry" : "entries"}</h2>
            <p class="faint">Rescans still pair these titles with their folders: by the recorded folder first, then by title or IMDb title.</p></div>
          <div class="modal-foot">${res.undo ? `<button class="btn ghost" data-act="undo">Undo</button>` : ""}<button class="btn primary" data-act="done">Done</button></div>`,
          { onClose: () => { refreshAfterChange(); renderImdbTitles(params); } });
        done.on("done", done.close);
        done.on("undo", async u => {
          u.disabled = true;
          try { const r = await api("/api/tools/imdbtitles/undo", { method: "POST", body: { token: res.undo } }); toast(`Restored ${r.restored} entries`, "ok"); done.close(); }
          catch (err) { toast(err.message, "err"); u.disabled = false; }
        });
      } catch (err) { toast(err.message, "err"); b.disabled = false; b.textContent = "Update"; }
    });
  };
  draw();
}

async function renderTools(parts, params) {
  if (parts[1] === "renamer") return renderRenamer(params);
  if (parts[1] === "subtitles") return renderSubtitleCheck(params);
  if (parts[1] === "foldernames") return renderFolderNames(params);
  if (parts[1] === "imdbtitles") return renderImdbTitles(params);
  if (parts[1] === "collections") return renderCollections(params);
  if (parts[1] === "sync") return renderSync();
  if (parts[1] === "wishlist") return renderWishlist();
  if (parts[1] === "health") return renderHealthCheck();
  view.innerHTML = `
    <div class="page-head"><div><h1>Extra tools</h1>
      <div class="sub">Helpers for looking after the files themselves.</div></div></div>
    <div class="tool-grid">${TOOLS.filter(t => !(VAULT && t.lookup)).map(t => `
      <a class="tool-card" href="${t.href || `#/tools/${t.id}`}"><div class="tool-icon">${t.icon}</div>
        <div><h3>${esc(t.name)}</h3><p>${esc(t.text)}</p></div></a>`).join("")}</div>`;
}

/* Drive Health Check: every hard drive's health on one page; the connected ones are checked again, one at a time. */
let healthRun = 0;                     // a newer visit stops the checks of an older one
async function renderHealthCheck() {
  const run = ++healthRun;
  view.innerHTML = `<div class="loading">Loading drives…</div>`;
  let list;
  try { [list] = await Promise.all([api("/api/tools/health"), loadMounted()]); }
  catch (e) { view.innerHTML = `<div class="empty"><h2>Could not load</h2><p>${esc(e.message)}</p></div>`; return; }
  const drives = list.drives, on = d => !!(state.mounted || {})[d.label];
  const checking = new Set(), fresh = {}, failed = {};
  let busy = false;
  view.innerHTML = `
    <a class="back-link" href="#/tools"><svg viewBox="0 0 24 24"><path d="M15 18l-6-6 6-6"/></svg>Extra tools</a>
    <div class="page-head"><div><h1>Drive Health Check</h1>
      <div class="sub">Each drive shows its last check. Press Check on a connected drive, or Check all connected now to ask them
        one after another (a sleeping disk takes a few seconds to spin up).</div></div>
      <div class="inline"><button class="btn small ghost" id="hcRecheck" title="Check again which drives are connected">Recheck drives</button>
        <button class="btn small primary" id="hcAll">Check all connected now</button></div></div>
    <div class="tiles" id="hcTiles" style="margin:14px 0"></div>
    <div id="hcProgress" class="faint" style="margin-bottom:10px"></div>
    <div id="hcList"></div>`;

  const last = d => fresh[d.label] || d.health;
  const age = h => h?.checked_at ? Math.round((Date.now() - new Date(h.checked_at.replace(" ", "T"))) / 86400000) : null;
  const row = d => {
    const h = last(d), w = h?.windows || {}, sm = h?.smart && !h.smart.error ? h.smart : null;
    const temp = sm?.temperature ?? w.temperature, hours = sm?.power_on_hours ?? w.power_on_hours;
    const counts = sm?.counts ? Object.entries(sm.counts).filter(([, v]) => v).map(([k, v]) => `${esc(k)} ${fmtInt(v)}`) : [];
    const state_ = checking.has(d.label) ? `<span class="hbadge">Checking…</span>`
      : h ? `<span class="hbadge ${h.level}">${HEALTH_LABEL[h.level] || esc(h.level)}</span>` : `<span class="hbadge">Never checked</span>`;
    const when = !h ? "" : fresh[d.label] ? "checked just now" : `last checked ${age(h) === 0 ? "today" : `${fmtInt(age(h))} day${age(h) === 1 ? "" : "s"} ago`}`;
    return `<details class="hc-row ${on(d) ? "on" : "off"} ${h ? `lvl-${h.level}` : ""}">
      <summary>
        <span class="hc-state">${state_}</span>
        <b class="hc-label">${esc(d.label)}</b>
        <span class="hc-what">${esc([sm?.model || w.model || [d.brand, d.model].filter(Boolean).join(" "), d.capacity_bytes ? fmtBytes(d.capacity_bytes, 1) : ""].filter(Boolean).join(" · "))}</span>
        <span class="hc-nums">${temp != null ? `<span title="Temperature">${temp} °C</span>` : ""}${hours != null ? `<span title="Powered on">${hours < 8766 ? `${fmtInt(hours)} h on` : `${(hours / 8766).toFixed(1)} years on`}</span>` : ""}</span>
        <span class="hc-why">${failed[d.label] ? `<span class="danger-text">${esc(failed[d.label])}</span>` : esc((h?.reasons || []).join(" · ") || counts.join(" · "))}</span>
        <span class="hc-when faint">${on(d) ? "" : `<span class="chip">Not connected</span> `}${when}</span>
        ${on(d) ? `<button class="btn small" data-check="${esc(d.label)}" ${checking.has(d.label) || busy ? "disabled" : ""}>Check</button>` : ""}
      </summary>
      <div class="hc-body">${h ? healthHtml(h) : `<span class="faint">${on(d) ? "Not checked yet." : "Never checked: connect the drive to the computer running CineVault."}</span>`}</div>
    </details>`;
  };
  const RANK = { failing: 0, watch: 1, unknown: 2, ok: 3 };
  const draw = () => {
    if (run !== healthRun || !$("#hcList")) return;
    const lv = d => last(d)?.level || "none";
    const n = l => drives.filter(d => on(d) && lv(d) === l).length;
    const conn = drives.filter(on);
    $("#hcTiles").innerHTML = `
      <div class="tile"><div class="k">Connected</div><div class="v">${fmtInt(conn.length)}</div><div class="s">of ${fmtInt(drives.length)} hard drives</div></div>
      <div class="tile"><div class="k">Healthy</div><div class="v" style="color:var(--ok)">${fmtInt(n("ok"))}</div></div>
      <div class="tile"><div class="k">Watch</div><div class="v" style="color:#f0b44c">${fmtInt(n("watch"))}</div><div class="s">early signs of wear</div></div>
      <div class="tile"><div class="k">Failing</div><div class="v" style="color:var(--danger)">${fmtInt(n("failing"))}</div><div class="s">copy its titles off</div></div>
      <div class="tile"><div class="k">Unknown</div><div class="v">${fmtInt(n("unknown") + n("none"))}</div><div class="s">could not be read</div></div>`;
    const sort = arr => arr.sort((a, b) => (RANK[lv(a)] ?? 4) - (RANK[lv(b)] ?? 4) || a.label.localeCompare(b.label, undefined, { numeric: true }));
    const off = sort(drives.filter(d => !on(d)));
    $("#hcList").innerHTML = (conn.length ? `<div class="hc-list">${sort(conn).map(row).join("")}</div>`
        : `<div class="empty"><h2>No drive is connected</h2><p>Connect drives to the computer running CineVault and press Recheck drives.</p></div>`)
      + (off.length ? `<details class="hc-offline"><summary>Not connected: ${fmtInt(off.length)} drive${off.length === 1 ? "" : "s"} (last check)</summary>
          <div class="hc-list">${off.map(row).join("")}</div></details>` : "");
  };
  const checkOne = async d => {
    checking.add(d.label); delete failed[d.label];
    draw();
    try {
      const r = await api(`/api/drives/${encodeURIComponent(d.label)}/health`, { method: "POST" });
      if (r.connected) fresh[d.label] = r.result;
      else failed[d.label] = "Not connected any more";
    } catch (e) { failed[d.label] = e.message; }
    checking.delete(d.label);
  };
  // Checks run one at a time (Check all, or one drive's Check): the buttons wait while one runs.
  const checkAll = async (todo = drives.filter(on)) => {
    busy = true;
    $("#hcAll").disabled = true;
    for (const [i, d] of todo.entries()) {
      if (run !== healthRun || !$("#hcList")) return;
      $("#hcProgress").textContent = todo.length > 1 ? `Checking ${d.label} (${i + 1} of ${todo.length})…` : `Checking ${d.label}…`;
      await checkOne(d);
      draw();
    }
    if (run !== healthRun || !$("#hcList")) return;
    busy = false;
    $("#hcProgress").textContent = !todo.length ? "No drive is connected."
      : todo.length === 1 ? `Checked ${todo[0].label}.` : `Checked ${todo.length} drives.`;
    $("#hcAll").disabled = false;
    draw();
  };
  $("#hcAll").onclick = () => checkAll();
  $("#hcList").addEventListener("click", e => {
    const b = e.target.closest("[data-check]");
    if (!b) return;
    e.preventDefault();                     // a button in the row's summary: do not open or close the row
    const d = drives.find(x => x.label === b.dataset.check);
    if (d && !busy) checkAll([d]);
  });
  $("#hcRecheck").onclick = async e => { e.target.disabled = true; await loadMounted(); draw(); e.target.disabled = false; toast(`${Object.keys(state.mounted || {}).length} drives connected`, "ok"); };
  draw();
}

/* Sync from server: copy another CineVault's catalogue (database and posters) onto this one. */
let syncTimer = null;
async function renderSync() {
  const source = localStorage.getItem("cv.syncSource") || "http://saxonnuc:5000";
  const what = VAULT ? "CineVaultX catalogue" : "catalogue";
  view.innerHTML = `
    <a class="back-link" href="#/tools"><svg viewBox="0 0 24 24"><path d="M15 18l-6-6 6-6"/></svg>Extra tools</a>
    <div class="page-head"><div><h1>Sync from server</h1>
      <div class="sub">Make this computer's ${what} a copy of the server's: database and posters. Video files stay where they are.</div></div></div>
    <div class="card-panel">
      <div class="form-grid" style="max-width:640px">
        <div class="field"><label>Server address</label><input id="syncSource" value="${esc(source)}" placeholder="http://saxonnuc:5000"></div>
        ${VAULT ? `<div class="field"><label>CineVaultX phrase on the server</label><input id="syncPhrase" type="text" autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false" data-1p-ignore data-lpignore="true" data-bwignore data-form-type="other" class="masked"></div>` : ""}
      </div>
      <p class="faint" style="margin:10px 0 14px">Everything in this computer's ${what} is replaced by the server's: drives, titles, matches, edits and
      settings${VAULT ? "" : " (API keys included)"}, and posters the server does not have are deleted. The current database is first saved in
      <code>data${VAULT ? "/vault" : ""}/backups/</code> (the last five are kept). The server must run with <code>--allow-remote</code> and the same version.
      ${VAULT ? "" : "CineVaultX is synced separately: open this tool inside it."}</p>
      <button class="btn primary" id="syncGo">Sync now</button>
      <div id="syncOut" style="margin-top:16px"></div>
    </div>`;
  const out = $("#syncOut");
  const show = s => {
    if (!s || !s.step) { out.innerHTML = ""; return; }
    if (s.running) {
      const pct = s.total ? Math.min(100, s.done / s.total * 100) : 0;
      const n = s.step.startsWith("Downloading") ? `${fmtBytes(s.done)}${s.total ? ` of ${fmtBytes(s.total)}` : ""}`
        : s.total ? `${fmtInt(s.done)} of ${fmtInt(s.total)}` : "";
      out.innerHTML = `<div><b>${esc(s.step)}</b> <span class="muted">${n}</span> ${s.current ? `<span class="faint">${esc(s.current)}</span>` : ""}</div>
        <div class="bar" style="margin:8px 0"><i style="width:${Math.max(2, pct).toFixed(1)}%"></i></div>
        <button class="btn small" id="syncStop">Stop</button>`;
      $("#syncStop").onclick = () => api("/api/tools/sync", { method: "DELETE" }).catch(e => toast(e.message, "err"));
      return;
    }
    if (s.error) { out.innerHTML = `<div class="chip warn">Not synced</div> <span>${esc(s.error)}</span>`; return; }
    const r = s.result || {};
    out.innerHTML = `<div class="chip status-new">Synced</div>
      <span>${fmtInt(r.drives)} drives, ${fmtInt(r.items)} titles${VAULT ? "" : `, ${fmtInt(r.titles)} IMDb records`};
      posters: ${fmtInt(r.posters_copied)} copied, ${fmtInt(r.posters_removed)} removed${r.posters_failed ? `, <b>${fmtInt(r.posters_failed)} failed</b>` : ""}
      (${fmtInt(r.posters_total)} on the server)${r.stopped ? ". Stopped before all posters were copied" : ""}.</span>
      <p class="faint">The previous database is saved as ${esc(r.backup || "?")}.</p>`;
  };
  const poll = async () => {
    clearTimeout(syncTimer);
    if (!$("#syncOut")) return;
    const s = await api("/api/tools/sync").catch(() => null);
    show(s);
    $("#syncGo").disabled = !!s?.running;
    if (s?.running) syncTimer = setTimeout(poll, 800);
    else if (s?.result) { await loadDrives(); state.facets = null; }
  };
  $("#syncGo").onclick = async () => {
    const src = $("#syncSource").value.trim().replace(/\/+$/, "");
    if (!confirm(`Replace this computer's ${what} with the one on ${src}?\n\nA backup of the current database is kept.`)) return;
    localStorage.setItem("cv.syncSource", src);
    try {
      await api("/api/tools/sync", { method: "POST", body: { source: src, phrase: $("#syncPhrase")?.value } });
      poll();
    } catch (e) { toast(e.message, "err"); }
  };
  poll();
}

const driveTagName = () => VAULT ? ".cvx-drive.json" : "CineVault-drive.json";

let lastSubCheck = null;   // the subtitle check's result, kept while you move around the app

const SUB_STATUS = {
  english: { label: "English", cls: "status-new", text: "Has English subtitles" },
  partly: { label: "Some episodes", cls: "accent", text: "English for some videos only" },
  other: { label: "Other languages", cls: "warn", text: "Subtitles, but none in English" },
  none: { label: "No subtitles", cls: "warn", text: "No subtitles at all" },
  unknown: { label: "Can't tell", cls: "", text: "A disc image (ISO, M2TS, VOB) or a file that cannot be read, or a subtitle file whose language is unclear" },
  no_video: { label: "No video", cls: "", text: "No video file found (still packed in RAR files?)" },
};

// "en" -> "English", "French" stays, a bare code is shown in capitals.
const subLang = l => l === "en" ? "English" : l === "?" ? "language unknown" : /^[a-z]{2,3}$/.test(l) ? l.toUpperCase() : l;

async function renderSubtitleCheck(params) {
  const recent = JSON.parse(localStorage.getItem("cv.subPaths") || "[]");
  let filter = localStorage.getItem("cv.subFilter") || "missing";
  view.innerHTML = `
    <a class="back-link" href="#/tools"><svg viewBox="0 0 24 24"><path d="M15 18l-6-6 6-6"/></svg>Extra tools</a>
    <div class="page-head"><div><h1>Subtitle check</h1>
      <div class="sub">Finds the titles in a folder and checks each for English subtitles: a subtitle track inside the MKV or MP4 file,
        or a subtitle file (.srt, .ass, .vtt, .sub/.idx, .sup) next to the video or in a Subs folder. A file's language comes from its name
        ("Movie.en.srt", "English.srt"); an .srt without a language in its name is read to see whether it is English. Nothing is changed.</div></div></div>
    <div class="card-panel">
      <div class="field"><label>Folder to check</label>
        <div class="inline"><input type="text" id="subPath" placeholder="e.g. \\\\saxonnuc\\jk8tba\\1080p TrueHD" style="flex:1"
          value="${esc(params.get("path") || lastSubCheck?.path || recent[0] || "")}">
          <button class="btn" id="subBrowse">Browse…</button></div></div>
      <button class="btn primary" id="subGo">Check subtitles</button>
      ${recent.length ? `<div class="recent-paths"><span class="faint">Recent:</span> ${recent.map(r => `<a href="#" data-path="${esc(r)}">${esc(r)}</a>`).join("")}</div>` : ""}
    </div>
    <div id="subResults"></div>`;

  $$("[data-path]", view).forEach(a => a.onclick = e => { e.preventDefault(); $("#subPath").value = a.dataset.path; });
  $("#subBrowse").onclick = () => browseFolders($("#subPath").value, p => { $("#subPath").value = p; });
  $("#subPath").onkeydown = e => { if (e.key === "Enter") $("#subGo").click(); };
  $("#subGo").onclick = async () => {
    const path = $("#subPath").value.trim();
    if (!path) return toast("Type or browse to a folder first", "err");
    const btn = $("#subGo");
    btn.disabled = true;
    btn.textContent = "Checking…";
    $("#subResults").innerHTML = `<div class="empty"><p>Reading the files… a drive with many titles takes a little while.</p></div>`;
    try {
      const r = await api("/api/tools/subtitles/check", { method: "POST", body: { path } });
      localStorage.setItem("cv.subPaths", JSON.stringify([r.path, ...recent.filter(x => x !== r.path)].slice(0, 6)));
      lastSubCheck = r;
      draw();
    } catch (e) { toast(e.message, "err"); $("#subResults").innerHTML = ""; }
    finally { btn.disabled = false; btn.textContent = "Check subtitles"; }
  };

  const where = e => {
    const bits = [];
    if (e.inside_en) bits.push(e.videos > 1 ? `inside ${e.inside_en} of ${e.videos}` : "inside the file");
    if (e.outside_en) bits.push(e.videos > 1 ? `subtitle file for ${e.outside_en}` : "subtitle file");
    return bits.join(" · ");
  };
  const langList = (langs, max = 6) => {
    if (!langs.length) return `<span class="faint">—</span>`;
    const shown = langs.slice(0, max).map(l => l === "en" ? `<b>English</b>` : esc(subLang(l))).join(", ");
    return shown + (langs.length > max ? ` <span class="faint">+${langs.length - max} more</span>` : "");
  };
  const detail = e => `
    <div class="sub-detail">
      ${e.files.map(f => `<div class="sub-file"><span class="sub-fname">🎞 ${esc(f.file)}</span>
        ${f.error ? `<span class="chip warn">Could not read: ${esc(f.error)}</span>`
          : f.tracks === null ? `<span class="faint">This kind of file is not read inside</span>`
          : f.tracks.length ? f.tracks.map(t => `<span class="chip ${t.lang === "en" && !t.forced ? "status-new" : ""}">${esc(subLang(t.lang))}${t.forced ? " (forced)" : ""}${t.name ? ` · ${esc(t.name)}` : ""}</span>`).join(" ")
          : `<span class="faint">No subtitle tracks inside</span>`}</div>`).join("")}
      ${e.subs.length ? `<div class="sub-file"><span class="sub-fname faint">Subtitle files</span>
        ${e.subs.map(s => `<span class="chip ${s.lang === "en" && !s.forced ? "status-new" : ""}" title="${esc(s.how === "text" ? "Language read from the text" : s.how === "idx" ? "Language from the .idx file" : s.how === "name" ? "Language from the file name" : "No language in the name")}">${esc(s.file)} · ${esc(subLang(s.lang || "?"))}${s.forced ? " (forced)" : ""}</span>`).join(" ")}</div>` : ""}
    </div>`;

  const draw = () => {
    const r = lastSubCheck, box = $("#subResults");
    if (!r) return;
    const count = st => r.entries.filter(e => e.status === st).length;
    const missing = r.entries.filter(e => e.status !== "english");
    const shown = filter === "all" ? r.entries : filter === "missing" ? missing : r.entries.filter(e => e.status === filter);
    const btn = (key, label, n) => n || key === filter || key === "all" || key === "missing"
      ? `<button data-f="${key}" class="${filter === key ? "on" : ""}">${label} <span class="faint">${n}</span></button>` : "";
    box.innerHTML = `
      <div class="filters">
        <span><b>${r.entries.length}</b> titles in <code>${esc(r.path)}</code> · <span style="color:var(--ok)">${count("english")} with English</span>${missing.length ? ` · <span style="color:#ff8b8b">${missing.length} without</span>` : ""}</span>
        <span class="spacer"></span>
        <div class="seg" id="subFilter">
          ${btn("missing", "Without English", missing.length)}${btn("all", "All", r.entries.length)}
          ${Object.keys(SUB_STATUS).map(k => btn(k, SUB_STATUS[k].label, count(k))).join("")}
        </div>
      </div>
      ${shown.length ? `<div class="table-wrap"><table class="sub-table">
        <thead><tr><th>Title</th><th>English subtitles</th><th>Inside the video</th><th>Subtitle files</th></tr></thead>
        <tbody>${shown.map(e => `
          <tr data-i="${r.entries.indexOf(e)}" class="sub-row">
            <td><div class="sub-name" title="${esc(e.path)}">${esc(e.name)}</div>
              ${e.videos > 1 ? `<div class="faint">${e.videos} videos</div>` : ""}</td>
            <td><span class="chip ${SUB_STATUS[e.status].cls}" title="${esc(SUB_STATUS[e.status].text)}">${SUB_STATUS[e.status].label}${e.status === "partly" ? `: ${e.with_english} of ${e.videos}` : ""}</span>
              ${where(e) ? `<div class="faint">${where(e)}</div>` : ""}
              ${e.forced_en ? `<div class="faint">English only for the foreign-language parts (forced)</div>` : ""}</td>
            <td>${e.readable ? langList(e.inside) : `<span class="faint">${e.videos ? "not read (not MKV / MP4)" : "—"}</span>`}</td>
            <td>${langList(e.outside)}</td>
          </tr>`).join("")}</tbody></table></div>`
        : `<div class="empty"><h2>${filter === "missing" ? "Every title has English subtitles" : "Nothing here"}</h2></div>`}
      <p class="faint" style="margin-top:10px">Click a row to see each file's subtitle tracks and subtitle files.</p>`;

    $$("#subFilter button", box).forEach(b => b.onclick = () => {
      filter = b.dataset.f;
      localStorage.setItem("cv.subFilter", filter);
      draw();
    });
    const tbody = $(".sub-table tbody", box);
    if (tbody) tbody.onclick = ev => {
      const tr = ev.target.closest("tr.sub-row");
      if (!tr) return;
      const next = tr.nextElementSibling;
      if (next && next.classList.contains("sub-detail-row")) { next.remove(); tr.classList.remove("open"); return; }
      tr.classList.add("open");
      tr.insertAdjacentHTML("afterend", `<tr class="sub-detail-row"><td colspan="4">${detail(r.entries[Number(tr.dataset.i)])}</td></tr>`);
    };
  };
  if (lastSubCheck) draw();
}

let lastRename = null;   // the renamer's list, kept while you move around the app

// Why a new name cannot be used (same rules as the server), or "".
function renameProblem(name) {
  if (!name || !name.trim()) return "The new name is empty.";
  if (/[<>:"/\\|?*\x00-\x1f]/.test(name)) return 'A name cannot contain any of  \\ / : * ? " < > |';
  if (name !== name.trim() || name.endsWith(".")) return "A name cannot start or end with a space, or end with a dot.";
  return "";
}

async function renderRenamer(params) {
  const recent = JSON.parse(localStorage.getItem("cv.renamePaths") || "[]");
  const opts = { folders: true, ...JSON.parse(localStorage.getItem("cv.renameOpts") || '{"add_edition":true,"files":false,"hide_named":true}') };
  view.innerHTML = `
    <a class="back-link" href="#/tools"><svg viewBox="0 0 24 24"><path d="M15 18l-6-6 6-6"/></svg>Extra tools</a>
    <div class="page-head"><div><h1>Renamer</h1>
      <div class="sub">Renames the folders inside a folder to "Title [Year]", from what their names say. Nothing is renamed until you
        check the list and confirm, only the folders themselves are renamed (not the files in them), and you can undo it afterwards.</div></div></div>
    <div class="card-panel">
      <div class="field"><label>Folder to tidy up</label>
        <div class="inline"><input type="text" id="renPath" placeholder="e.g. \\\\saxonnuc\\DOWNLOADER\\Downloads\\To Rename" style="flex:1"
          value="${esc(params.get("path") || lastRename?.path || recent[0] || "")}">
          <button class="btn" id="renBrowse">Browse…</button></div></div>
      <div class="inline" style="gap:18px;margin:4px 0 14px;flex-wrap:wrap">
        <label class="inline"><input type="checkbox" id="renEdition" ${opts.add_edition ? "checked" : ""}> Add the edition after the year for TrueHD, 3D, 2160p and WebR (WEB / WEBRip)
          <span class="faint">("Godzilla Minus One [2023] TrueHD")</span></label>
        <label class="inline"><input type="checkbox" id="renFiles" ${opts.files ? "checked" : ""}> Also rename video files lying directly in the folder</label>
        <label class="inline" id="renFoldersRow" ${opts.files ? "" : "hidden"}><input type="checkbox" id="renFolders" ${opts.folders ? "checked" : ""}> …and put each one in a folder of its own
          <span class="faint">(with its subtitles and other files of the same name)</span></label>
      </div>
      <button class="btn primary" id="renScan">Read folder names</button>
      ${recent.length ? `<div class="recent-paths"><span class="faint">Recent:</span> ${recent.map(r => `<a href="#" data-path="${esc(r)}">${esc(r)}</a>`).join("")}</div>` : ""}
    </div>
    <div id="renResults"></div>`;

  const saveOpts = () => localStorage.setItem("cv.renameOpts", JSON.stringify(opts));
  $$("[data-path]", view).forEach(a => a.onclick = e => { e.preventDefault(); $("#renPath").value = a.dataset.path; });
  $("#renBrowse").onclick = () => browseFolders($("#renPath").value, p => { $("#renPath").value = p; });
  $("#renPath").onkeydown = e => { if (e.key === "Enter") $("#renScan").click(); };
  $("#renEdition").onchange = e => { opts.add_edition = e.target.checked; saveOpts(); };
  $("#renFiles").onchange = e => { opts.files = e.target.checked; $("#renFoldersRow").hidden = !opts.files; saveOpts(); };
  $("#renFolders").onchange = e => { opts.folders = e.target.checked; saveOpts(); };

  const scan = async () => {
    const path = $("#renPath").value.trim();
    if (!path) return toast("Type or browse to a folder first", "err");
    const btn = $("#renScan");
    btn.disabled = true;
    btn.textContent = "Reading…";
    try {
      const r = await api("/api/tools/rename/scan", { method: "POST", body: { path, files: opts.files, folders: opts.folders, add_edition: opts.add_edition } });
      localStorage.setItem("cv.renamePaths", JSON.stringify([r.path, ...recent.filter(x => x !== r.path)].slice(0, 6)));
      r.entries.forEach((e, i) => { e.i = i; e.to = e.suggested; e.tick = e.status === "rename" || e.status === "folder"; });
      lastRename = r;
      drawList();
    } catch (e) { toast(e.message, "err"); }
    finally { btn.disabled = false; btn.textContent = "Read folder names"; }
  };
  $("#renScan").onclick = scan;

  // Problems with a row's new name: invalid, unchanged, taken by another folder or by another ticked row.
  const problems = () => {
    const r = lastRename, out = new Map();
    const names = new Map(r.entries.map(e => [e.name.toLowerCase(), e]));
    const wanted = new Map();
    for (const e of r.entries) if (e.tick && e.to !== e.name) {
      const k = e.to.toLowerCase();
      wanted.set(k, [...(wanted.get(k) || []), e]);
    }
    for (const e of r.entries) {
      if (!e.tick || e.to === e.name) continue;
      let p = renameProblem(e.to);
      const k = e.to.toLowerCase();
      if (!p && (wanted.get(k) || []).length > 1) p = "Another ticked row has the same new name.";
      const other = names.get(k);
      if (!p && other && other !== e && !(other.tick && other.to.toLowerCase() !== k)) p = `"${e.to}" already exists in this folder.`;
      if (p) out.set(e.i, p);
    }
    return out;
  };

  const statusText = e => ({
    named: `<span class="faint">Already named</span>`,
    folder: `<span class="faint">Already named: goes into a folder of that name</span>`,
    no_year: `<span class="chip warn">No year found: add it</span>`,
    conflict: `<span class="chip warn">Another folder gets this name</span>`,
  })[e.status] || "";

  const rowHtml = (e, probs) => {
    const changed = e.to !== e.name;
    const tm = (e.tmdb || [])[0];
    const tmName = tm && tmdbName(e, tm);
    return `<tr data-i="${e.i}" class="${e.tick && changed ? "" : "dim"}">
      <td><input type="checkbox" data-tick ${e.tick ? "checked" : ""}></td>
      <td class="ren-old" title="${esc(e.name)}">${e.is_dir ? "📁" : "🎞"} ${esc(e.name)}</td>
      <td class="faint">→</td>
      <td>${e.folder ? `<div class="faint" style="font-size:11.5px">📁 new folder, holding the video${e.file_ext ? ` as “…${esc(e.file_ext)}”` : ""}:</div>` : ""}<input class="cell-in ren-new ${probs.has(e.i) ? "bad" : ""}" data-new value="${esc(e.to)}" spellcheck="false">
        ${probs.has(e.i) ? `<div class="ren-err">${esc(probs.get(e.i))}</div>` : ""}</td>
      <td class="ren-status">${statusText(e)}
        ${tmName && tmName !== e.to ? `<div class="ren-tmdb">TMDB: ${esc(tm.title)} (${esc(tm.year ?? "?")})
          <a href="#" data-use="${esc(tmName)}">Use “${esc(tmName)}”</a></div>` : ""}
        ${e.tmdb && !e.tmdb.length ? `<div class="faint">Not found on TMDB</div>` : ""}
        ${e.tmdb && tmName === e.to ? `<div class="faint">Matches TMDB</div>` : ""}</td>
    </tr>`;
  };
  // The name a TMDB result gives, in the same "Title [Year] Edition" form.
  const tmdbName = (e, tm) => {
    const tag = e.status === "named" ? e.edition : (opts.add_edition ? e.edition : null);
    return `${tm.clean} [${tm.year ?? e.year ?? ""}]${tag ? ` ${tag}` : ""}${e.ext || ""}`;
  };

  const drawList = () => {
    const r = lastRename;
    const box = $("#renResults");
    if (!r) { box.innerHTML = ""; return; }
    const probs = problems();
    const todo = r.entries.filter(e => e.tick && e.to !== e.name && !probs.has(e.i));
    const named = r.entries.filter(e => e.status === "named").length;
    const attention = r.entries.filter(e => ["no_year", "conflict"].includes(e.status)).length;
    const shown = r.entries.filter(e => !(opts.hide_named && e.status === "named" && !e.tick));
    box.innerHTML = `
      <div class="filters">
        <span><b>${r.entries.length}</b> in <code>${esc(r.path)}</code> · ${named} already named${attention ? ` · <span style="color:#ff8b8b">${attention} need a look</span>` : ""}</span>
        <span class="spacer"></span>
        <label class="inline faint"><input type="checkbox" id="renHide" ${opts.hide_named ? "checked" : ""}> Hide already named</label>
        <button class="btn small" id="renTmdb" title="Compare each title with TMDB and offer its spelling">Check names with TMDB</button>
        <button class="btn small ghost" id="renAll">Tick all</button>
        <button class="btn small ghost" id="renNone">Untick all</button>
      </div>
      ${shown.length ? `<div class="table-wrap"><table class="ren-table">
        <thead><tr><th></th><th>Current name</th><th></th><th>New name <span class="faint">(click to edit)</span></th><th></th></tr></thead>
        <tbody>${shown.map(e => rowHtml(e, probs)).join("")}</tbody></table></div>`
        : `<div class="empty"><h2>Nothing to rename</h2><p>Every folder here is already named "Title [Year]".</p></div>`}
      <div class="ren-foot">
        <span class="faint">${todo.length ? `${todo.length} ${todo.length === 1 ? "entry" : "entries"} will be renamed` : "Tick the rows to rename"}${probs.size ? ` · <span style="color:#ff8b8b">${probs.size} with a problem (left out)</span>` : ""}</span>
        <button class="btn primary" id="renGo" ${todo.length ? "" : "disabled"}>Rename ${todo.length || ""}…</button>
      </div>`;

    $("#renHide").onchange = ev => { opts.hide_named = ev.target.checked; saveOpts(); drawList(); };
    $("#renAll").onclick = () => { r.entries.forEach(e => { if (e.status !== "named") e.tick = true; }); drawList(); };   // "folder" rows too
    $("#renNone").onclick = () => { r.entries.forEach(e => e.tick = false); drawList(); };
    $("#renTmdb").onclick = async ev => {
      const b = ev.target;
      b.disabled = true; b.textContent = "Asking TMDB…";
      try {
        const items = r.entries.map(e => {
          const m = e.to.replace(e.ext || "", "").match(/^(.*?) \[(\d{4})\]/);
          return { id: e.i, title: m ? m[1] : e.title, year: m ? Number(m[2]) : e.year };
        });
        const res = await api("/api/tools/rename/tmdb", { method: "POST", body: { items } });
        r.entries.forEach(e => { e.tmdb = res[e.i] || []; });
        drawList();
      } catch (err) { toast(err.message, "err"); b.disabled = false; b.textContent = "Check names with TMDB"; }
    };
    const tbody = $(".ren-table tbody", box);
    if (tbody) {
      tbody.addEventListener("change", ev => {
        const tr = ev.target.closest("tr"), e = r.entries[Number(tr.dataset.i)];
        if (ev.target.matches("[data-tick]")) { e.tick = ev.target.checked; drawList(); }
      });
      tbody.addEventListener("input", ev => {
        if (!ev.target.matches("[data-new]")) return;
        const e = r.entries[Number(ev.target.closest("tr").dataset.i)];
        e.to = ev.target.value;
        if (e.to !== e.name) e.tick = true;
      });
      tbody.addEventListener("focusout", ev => { if (ev.target.matches("[data-new]")) drawList(); });
      tbody.addEventListener("keydown", ev => {
        if (ev.target.matches("[data-new]") && ev.key === "Enter") { ev.preventDefault(); ev.target.blur(); }
      });
      tbody.addEventListener("click", ev => {
        const a = ev.target.closest("[data-use]");
        if (!a) return;
        ev.preventDefault();
        const e = r.entries[Number(a.closest("tr").dataset.i)];
        e.to = a.dataset.use; e.tick = true;
        drawList();
      });
    }
    $("#renGo").onclick = () => confirmRename(todo);
  };

  const confirmRename = todo => {
    const r = lastRename;
    const m = modal(`<div class="modal-body">
        <h2>Rename ${todo.length} ${todo.length === 1 ? "entry" : "entries"}?</h2>
        <p class="faint">In <code>${esc(r.path)}</code>. Only the names change; nothing inside the folders is touched.${
          todo.some(e => e.folder) ? " Videos marked 📁 go into a new folder of that name, together with their subtitles and other files of the same name, all named after the folder." : ""}</p>
        <div class="ren-confirm"><table>${todo.map(e => `<tr><td>${esc(e.name)}</td><td class="faint">→</td><td><b>${e.folder ? `📁 ${esc(e.to)}\\${esc(e.to + (e.file_ext || ""))}` : esc(e.to)}</b></td></tr>`).join("")}</table></div>
      </div>
      <div class="modal-foot"><button class="btn" data-act="cancel">Cancel</button><button class="btn primary" data-act="go">Rename</button></div>`);
    m.on("cancel", m.close);
    m.on("go", async b => {
      b.disabled = true; b.textContent = "Renaming…";
      try {
        const res = await api("/api/tools/rename/apply", { method: "POST", body: { path: r.path, renames: todo.map(e => ({ from: e.name, to: e.to, folder: !!e.folder })) } });
        m.close();
        showRenameResult(res, r.path);
      } catch (err) { toast(err.message, "err"); b.disabled = false; b.textContent = "Rename"; }
    });
  };

  const showRenameResult = (res, path, undone = false) => {
    const ok = res.results.filter(x => x.ok).length, bad = res.results.length - ok;
    const m = modal(`<div class="modal-body">
        <h2>${undone ? "Undone" : "Renamed"} ${ok} of ${res.results.length}</h2>
        ${bad ? `<p style="color:#ff8b8b">${bad} could not be ${undone ? "changed back" : "renamed"}; see below.</p>` : ""}
        <div class="ren-confirm"><table>${res.results.map(x => `<tr>
          <td>${x.ok ? "✓" : `<span style="color:#ff8b8b">✗</span>`}</td>
          <td>${esc(x.from)}</td><td class="faint">→</td><td><b>${esc(x.to)}</b>${x.moved > 1 ? ` <span class="faint">(${x.moved} files moved in)</span>` : ""}${x.error ? `<div class="ren-err">${esc(x.error)}</div>` : ""}</td></tr>`).join("")}</table></div>
      </div>
      <div class="modal-foot">${res.undo ? `<button class="btn ghost" data-act="undo">Undo these renames</button>` : ""}
        <button class="btn primary" data-act="done">Done</button></div>`, { onClose: () => scan() });
    m.on("done", m.close);
    m.on("undo", async b => {
      if (!confirm(`Change the ${ok} renamed ${ok === 1 ? "entry" : "entries"} back to their old names?`)) return;
      b.disabled = true;
      try {
        const u = await api("/api/tools/rename/undo", { method: "POST", body: { token: res.undo } });
        m.close();
        showRenameResult({ results: u.results }, path, true);
      } catch (err) { toast(err.message, "err"); b.disabled = false; }
    });
  };

  drawList();
}

/* ---------------------------------------------------------------- organize (keep franchises together) */

const ORG_STATUS = {
  ok: "",
  make_room: "make room first",
  no_room: "no drive has room",
};

// Franchises the server named because all their titles are now on one drive (organize.auto_collections)
function toastCollections(list) {
  if (!list?.length) return;
  toast(`Collection set, all titles together now: ${list.map(c => `${c.name} on ${c.drive}`).join(", ")}`, "ok");
}

async function renderOrganize() {
  view.innerHTML = `<div class="loading">Analysing your drives…</div>`;
  const kind = localStorage.getItem("cv.orgkind") || "all";
  let [data, moveNow] = await Promise.all([api(`/api/organize?kind=${kind}`), api("/api/organize/move").catch(() => null), loadMounted()]);
  let filter = "", showHidden = false, poll = null, onlyNow = localStorage.getItem("cv.orgnow") === "1";
  // Titles in the running Move files job (id -> "current" | "queued" | "done"): their cards are greyed out and offer
  // no Move files, so nothing is queued twice. Kept up to date by watchMoves' "cv:moves" event.
  let moving = new Map();
  const setMoving = s => {
    const m = new Map();
    if (s?.running) {
      for (const r of s.results || []) if (r.ok) m.set(r.id, "done");
      if (s.current) for (const id of [s.current.id, ...(s.current.along || [])]) m.set(id, "current");
      for (const q of s.queue || []) for (const id of [q.id, ...(q.along || [])]) if (!m.has(id)) m.set(id, "queued");
    }
    const changed = [...m].join() !== [...moving].join();
    moving = m;
    return changed;
  };
  setMoving(moveNow || moveLast);
  const onMoves = e => {
    if (!document.body.contains($("#orgList"))) return document.removeEventListener("cv:moves", onMoves);
    if (setMoving(e.detail) && e.detail.running) draw();     // the finish itself redraws the whole page
  };
  document.addEventListener("cv:moves", onMoves);

  view.innerHTML = `
    <a class="back-link" href="#/tools"><svg viewBox="0 0 24 24"><path d="M15 18l-6-6 6-6"/></svg>Extra tools</a>
    <div class="page-head"><div><h1>Organize</h1>
      <div class="sub">Franchises and series spread over several drives, with a recommendation for bringing each one together on one drive.
        These are suggestions only: nothing changes until you choose to add a recommendation to the action plan or mark it as moved.</div>
      <div class="sub faint">Titles belong together when TMDB lists them in one franchise (The Hunger Games, Star Wars), when you put them
        in the same collection, when they are seasons of one series, or, for titles TMDB does not know, when their names say so
        ("Rocky", "Rocky II"). Each group goes to the drive that already holds most of it, if the rest fits there (1% of every
        drive is kept free). Resolutions are never combined: 1080p, 720p and 480p titles of one franchise are planned separately,
        as your folders are by resolution. A film already on that drive in the same resolution (in one file or on two discs) is not moved, and extra copies
        stay where they are. Discs, 3D, TrueHD and UltraHD (2160p) copies are left alone: you keep those in their own places.</div></div></div>
    <div id="orgTmdb"></div>
    <div id="orgAdvice"></div>
    <div class="tiles" id="orgTiles" style="margin:14px 0"></div>
    <div class="filters">
      <div class="seg" id="orgKind">
        ${[["all", "All"], ["films", "Films"], ["series", "Series"]].map(([k, l]) => `<button data-k="${k}" class="${kind === k ? "on" : ""}">${l}</button>`).join("")}
      </div>
      <input type="search" class="plain" id="orgFilter" placeholder="Filter by name" style="width:220px">
      <label class="inline faint"><input type="checkbox" id="orgHidden"> Show hidden groups</label>
      <label class="inline faint" title="Only groups with at least one move whose two drives are both connected now"><input type="checkbox" id="orgNow" ${onlyNow ? "checked" : ""}> Only what can be done now</label>
      <button class="btn small ghost" id="orgRecheck" title="Check again which drives are connected">Recheck drives</button>
      <span class="spacer"></span>
      <button class="btn small danger-ghost" id="orgMoveAll" title="Move the files of every move whose two drives are connected now (asks first)">Move all that can be done now…</button>
      <button class="btn small ghost" id="orgPlanAll" title="Write every recommended move into the action plan (asks first)">Add all to action plan…</button>
    </div>
    <div id="orgList"></div>`;

  const reload = async () => {
    const y = window.scrollY;
    data = await api(`/api/organize?kind=${localStorage.getItem("cv.orgkind") || "all"}`);
    draw();
    window.scrollTo(0, y);
  };

  const movesOf = g => [...(g.make_room || []), ...(g.moves || []).map(m => withFranchise(g, m))];
  // members: the title goes into the folder where its group already is on the new drive; a film franchise brought
  // together also gives the titles together there its name as collection
  const withFranchise = (g, m) => ({ ...m, members: g.members.map(x => x.id), ...(g.kind === "films" ? { collection: g.name } : {}) });
  // Can a move be done now? Only when both its drives are connected to the computer running CineVault.
  const online = d => !!(state.mounted || {})[d];
  const canMove = m => online(m.drive) && online(m.to) && !moving.has(m.id);
  const readiness = g => {
    const all = g.hidden || g.status === "no_room" ? [] : movesOf(g);
    const now = all.filter(canMove).length;
    const offline = [...new Set(all.flatMap(m => [m.drive, m.to]).filter(d => !online(d)))].sort();
    return { all: all.length, now, offline, state: !all.length ? "none" : now === all.length ? "ready" : now ? "partly" : "later" };
  };
  const RANK = { ready: 0, partly: 1, later: 2, none: 3 };
  const planned = g => movesOf(g).length && movesOf(g).every(m => m.action_plan === `Move to ${m.to}`);
  const what = m => [m.year, m.season ? seasonText(m) : "", m.quality, m.remark].filter(Boolean).map(esc).join(" · ");

  const driveCell = d => `<td class="drive-cell ${online(d) ? "org-on" : "org-off"}" title="${online(d) ? `Connected at ${esc(state.mounted[d])}` : "Not connected"}">${esc(d)}</td>`;
  const moveRows = (list, room) => list.map(m => `<tr class="${canMove(m) ? "org-can" : ""}">
      <td><span class="org-dot ${canMove(m) ? "on" : ""}" title="${canMove(m) ? "Both drives are connected: this move can be done now" : "Connect both drives to do this move"}"></span><a href="#" class="open-link" data-open="${m.id}">${esc(m.title)}</a> <span class="faint">${what(m)}</span></td>
      ${driveCell(m.drive)}<td class="faint">→</td>${driveCell(m.to)}
      <td class="num">${fmtBytes(m.size)}</td>
      <td>${m.action_plan === `Move to ${m.to}` ? `<span class="chip">In action plan</span>` : room ? `<span class="chip warn">to make room</span>` : ""}</td></tr>`).join("");

  const card = g => {
    const total = movesOf(g).length;
    const roomBytes = (g.make_room || []).reduce((a, m) => a + m.size, 0);
    let proposal;
    const rec = g.chosen ? `<span class="org-rec mine">Your choice</span>` : `<span class="org-rec">Recommendation</span>`;
    if (g.hidden) proposal = `<span class="faint">Hidden: left out of the plan.</span>`;
    else if (g.status === "no_room") proposal = g.chosen
        ? `<span class="org-warn">${esc(g.chosen)} has no room for this group.</span> It would need ${fmtBytes(g.short_by)} more free space, and the other titles on it cannot be moved elsewhere.`
        : `<span class="org-warn">No drive has room for this group.</span>
        ${g.target ? `${esc(g.target)} would need ${fmtBytes(g.short_by)} more free space, and the other titles on it cannot be moved elsewhere.` : ""}`;
    else if (g.status === "make_room") proposal = `${rec} <b>${esc(g.target)}</b> is full: first move ${g.make_room.length} other
        title${g.make_room.length === 1 ? "" : "s"} (${fmtBytes(roomBytes)}) off it, then move ${g.moves.length}
        title${g.moves.length === 1 ? "" : "s"} (${fmtBytes(g.move_bytes)}) onto it.`;
    else proposal = `${rec} Move ${g.moves.length} title${g.moves.length === 1 ? "" : "s"} (${fmtBytes(g.move_bytes)}) to <b>${esc(g.target)}</b>
        <span class="faint">· ${fmtBytes(g.target_free)} free there</span>`;
    const r = readiness(g);
    const mv = g.hidden ? [] : movesOf(g).map(m => moving.get(m.id)).filter(Boolean);
    const busy = mv.length > 0;
    const ready = busy ? `<div class="org-ready moving"><span class="job-dot"></span> ${mv.includes("current") ? "Moving now" : "Waiting to be moved"}:
        ${mv.filter(x => x === "done").length} of ${mv.length} title${mv.length === 1 ? "" : "s"} done${mv.length < total ? ` · ${total - mv.length} more not queued (drives not connected)` : ""}
        · <a href="#/moves">See progress</a></div>`
      : r.state === "ready" ? `<div class="org-ready ready">Can be done now: ${r.all === 1 ? "both drives are" : "every drive involved is"} connected</div>`
      : r.state === "partly" ? `<div class="org-ready partly">${r.now} of ${r.all} moves can be done now · connect ${r.offline.map(esc).join(", ")} for the rest</div>`
      : r.state === "later" ? `<div class="org-ready later">Not possible now: connect ${r.offline.map(esc).join(", ")}</div>` : "";
    return `<div class="org-card ${g.hidden ? "hidden-group" : ""} org-st-${r.state} ${busy ? "org-moving" : ""}" data-key="${esc(g.key)}">
      <div class="org-head">
        <h3>${esc(g.name)} <span class="org-res">${esc(g.res || "")}</span></h3>
        ${g.signals.map(s => `<span class="chip">${esc(s)}</span>`).join("")}
        <span class="faint">${g.titles} titles · ${g.entries} entries · ${fmtBytes(g.bytes)}</span>
        <span class="spacer"></span>
        ${busy ? `<span class="chip">In progress</span>` : g.hidden ? `<button class="btn small" data-org="unhide">Show again</button>` : `
          ${total && g.status !== "no_room" ? (planned(g)
            ? `<button class="btn small" data-org="unplan">Remove from action plan</button>`
            : `<button class="btn small ghost" data-org="plan" title="Write &quot;Move to …&quot; in the action plan of these titles (asks first)">Add to action plan…</button>`) : ""}
          ${total && g.status !== "no_room" && r.now ? `<button class="btn small danger-ghost" data-org="movefiles" title="Copy the titles that can be moved now to their new drive, check each copy by hash, then delete the originals (asks first)">Move files…</button>` : ""}
          ${total && g.status !== "no_room" ? `<button class="btn small ghost" data-org="moved" title="After moving the files yourself: record the titles on their new drives (asks first)">Mark as moved…</button>` : ""}
          <button class="btn small ghost" data-org="hide" title="Leave this group out of the plan">Hide</button>`}
      </div>
      <div class="org-drives">${g.drives.map(d => `<span class="org-drive ${d.drive === g.target ? "target" : ""} ${online(d.drive) ? "on" : ""}" title="${online(d.drive) ? "Connected" : "Not connected"}">
          <b>${esc(d.drive)}</b> ${d.titles} ${d.titles === 1 ? "entry" : "entries"} · ${fmtBytes(d.bytes)}</span>`).join("")}</div>
      <div class="org-proposal">${proposal}</div>
      ${!g.hidden && !busy && g.choices?.length > 1 ? `<div class="org-pick"><label class="faint">Bring together on
        <select class="plain" data-org-target>
          <option value="" ${g.chosen ? "" : "selected"}>${g.chosen ? "the recommended drive" : `${esc(g.target || "")} (recommended)`}</option>
          ${g.choices.filter(c => c.drive !== (g.chosen ? "" : g.target)).map(c => `<option value="${esc(c.drive)}" ${c.drive === g.chosen ? "selected" : ""}>${esc(c.drive)}: move ${c.moves} title${c.moves === 1 ? "" : "s"} (${fmtBytes(c.move_bytes)})${c.holds ? "" : " · holds none yet"}${c.fits ? "" : " · not enough free space"}</option>`).join("")}
        </select></label></div>` : ""}${ready}
      ${!g.hidden && total ? `<table class="org-moves"><tbody>${moveRows(g.make_room || [], true)}${moveRows(g.moves || [], false)}</tbody></table>` : ""}
      <details class="org-members"><summary>All ${g.entries} entries</summary>
        <table class="org-moves"><tbody>${g.members.map(m => `<tr>
          <td><a href="#" class="open-link" data-open="${m.id}">${esc(m.title)}</a> <span class="faint">${what(m)}</span></td>
          <td class="drive-cell">${esc(m.drive)}</td><td class="num">${fmtBytes(m.size)}</td></tr>`).join("")}</tbody></table></details>
    </div>`;
  };

  const drawTmdb = t => {
    const box = $("#orgTmdb");
    if (!box) return;
    const left = t.films - t.checked;
    if (!t.key_set) {
      box.innerHTML = `<div class="org-note">Franchises are found best with TMDB. <a href="#/settings" style="color:var(--accent)">Set a TMDB key in Settings</a>;
        until then titles are grouped by your collections, series and similar names only.</div>`;
    } else if (t.running) {
      const pct = t.total ? Math.round(t.done / t.total * 100) : 0;
      box.innerHTML = `<div class="org-note"><div class="inline" style="justify-content:space-between">
          <span>Asking TMDB which franchise each film belongs to… ${fmtInt(t.done)} of ${fmtInt(t.total)} · ${fmtInt(t.found)} in a franchise</span>
          <button class="btn small ghost" id="orgTmdbStop">Stop</button></div>
        <div class="bar" style="margin-top:8px"><i style="width:${pct}%"></i></div></div>`;
      $("#orgTmdbStop").onclick = () => api("/api/organize/tmdb", { method: "DELETE" });
    } else if (left > 0) {
      box.innerHTML = `<div class="org-note inline" style="justify-content:space-between">
          <span>${t.checked ? `${fmtInt(left)} of ${fmtInt(t.films)} films have not been looked up on TMDB yet.` :
            `Look up which franchise each of your ${fmtInt(t.films)} matched films belongs to (one TMDB request per film, a few minutes; it does not use OMDb lookups).`}
          ${t.message ? `<span class="faint">${esc(t.message)}</span>` : ""}</span>
          <button class="btn small primary" id="orgTmdbGo">Look up franchises on TMDB</button></div>`;
      $("#orgTmdbGo").onclick = async () => {
        try { drawTmdb(await api("/api/organize/tmdb", { method: "POST" })); watchTmdb(); } catch (e) { toast(e.message, "err"); }
      };
    } else {
      box.innerHTML = t.message ? `<div class="org-note faint">${esc(t.message)}</div>` : "";
    }
  };
  const watchTmdb = () => {
    clearInterval(poll);
    poll = setInterval(async () => {
      if (!document.body.contains($("#orgTmdb"))) return clearInterval(poll);
      const t = await api("/api/organize/tmdb").catch(() => null);
      if (!t) return;
      drawTmdb(t);
      if (!t.running) { clearInterval(poll); reload(); }
    }, 1500);
  };

  // Which drives to connect: the set of drives, as many as are connected now, that makes the most moves possible
  // (swap one connected drive for another while that adds moves), and the one drive that adds the most if connected too.
  const drawAdvice = () => {
    const box = $("#orgAdvice");
    if (!box) return;
    const moves = data.groups.filter(g => !g.hidden && g.status !== "no_room").flatMap(movesOf);
    if (!moves.length) { box.innerHTML = ""; return; }
    const score = set => {
      let n = 0, bytes = 0;
      for (const m of moves) if (set.has(m.drive) && set.has(m.to)) { n++; bytes += m.size || 0; }
      return { n, bytes };
    };
    const better = (a, b) => a.n > b.n || (a.n === b.n && a.bytes > b.bytes);
    const involved = [...new Set(moves.flatMap(m => [m.drive, m.to]))];
    const now = new Set(Object.keys(state.mounted || {}));
    const base = score(now);
    // swaps: start from what is connected, keep the swap that adds most, until none adds anything
    let best = new Set(now), bestScore = base;
    for (let round = 0; round < 20; round++) {
      let pick = null;
      for (const out of best) for (const inn of involved) {
        if (best.has(inn)) continue;
        const t = new Set(best); t.delete(out); t.add(inn);
        const sc = score(t);
        if (better(sc, pick ? pick.sc : bestScore)) pick = { t, sc };
      }
      if (!pick) break;
      best = pick.t; bestScore = pick.sc;
    }
    const connect = [...best].filter(d => !now.has(d)).sort(), disconnect = [...now].filter(d => !best.has(d)).sort();
    // one more drive on top of the connected ones
    let add = null;
    for (const d of involved) if (!now.has(d)) {
      const t = new Set(now); t.add(d);
      const sc = score(t);
      if (sc.n > base.n && (!add || better(sc, add.sc))) add = { d, sc };
    }
    const idle = [...now].filter(d => !involved.includes(d)).sort();
    const amount = sc => `<b>${fmtInt(sc.n)}</b> move${sc.n === 1 ? "" : "s"} (${fmtBytes(sc.bytes)})`;
    const list = ds => ds.map(d => `<b>${esc(d)}</b>`).join(", ");
    const lines = [];
    lines.push(`With the ${fmtInt(now.size)} drive${now.size === 1 ? "" : "s"} connected now: ${amount(base)} of ${fmtInt(moves.length)} can be done.`);
    if (connect.length) lines.push(`<span class="org-rec">Swap</span> Disconnect ${list(disconnect)} and connect ${list(connect)}:
      ${amount(bestScore)} with the same number of drives.`);
    if (add && (!connect.length || add.sc.n > bestScore.n || connect.length > 1 || connect[0] !== add.d))
      lines.push(`<span class="org-rec">Add</span> Connect ${list([add.d])} as well: ${amount(add.sc)}.`);
    if (!connect.length && !add) lines.push(`The connected drives already make the most moves possible.`);
    if (idle.length) lines.push(`<span class="faint">Connected but not needed for any move: ${idle.map(esc).join(", ")}.</span>`);
    box.innerHTML = `<div class="org-note org-advice"><b>Which drives to connect</b>${lines.map(l => `<div>${l}</div>`).join("")}</div>`;
  };

  const draw = () => {
    drawAdvice();
    const s = data.summary;
    $("#orgTiles").innerHTML = `
      <div class="tile"><div class="k">Spread groups</div><div class="v">${fmtInt(s.groups)}</div><div class="s">on more than one drive</div></div>
      <div class="tile"><div class="k">Moves recommended</div><div class="v">${fmtInt(s.moves)}</div><div class="s">${fmtBytes(s.move_bytes)} to copy</div></div>
      <div class="tile"><div class="k">Can be brought together</div><div class="v">${fmtInt(s.movable)}</div><div class="s">${s.no_room ? `${s.no_room} do not fit anywhere` : "all of them fit"}</div></div>
      <div class="tile"><div class="k">Can be done now</div><div class="v">${fmtInt(data.groups.filter(g => readiness(g).state === "ready").length)}</div><div class="s">${(() => { const p = data.groups.filter(g => readiness(g).state === "partly").length; return `${p ? `${fmtInt(p)} partly · ` : ""}${fmtInt(Object.keys(state.mounted || {}).length)} drives connected`; })()}</div></div>
      <div class="tile"><div class="k">Hidden</div><div class="v">${fmtInt(s.hidden)}</div><div class="s">left out of the plan</div></div>`;
    drawTmdb(data.tmdb);
    const f = filter.toLowerCase();
    // what can be done now first (all moves, then some), then the rest in the plan's own order
    const list = [...data.groups, ...(showHidden ? data.hidden : [])]
      .filter(g => !f || g.name.toLowerCase().includes(f) || g.members.some(m => m.title.toLowerCase().includes(f)))
      .filter(g => !onlyNow || ["ready", "partly"].includes(readiness(g).state) || movesOf(g).some(m => moving.has(m.id)))
      .map((g, i) => ({ g, i, r: readiness(g) }))
      .map(x => ({ ...x, busy: movesOf(x.g).some(m => moving.has(m.id)) }))
      .sort((a, b) => (b.busy - a.busy) || RANK[a.r.state] - RANK[b.r.state] || (b.r.now - a.r.now) || a.i - b.i)
      .map(x => x.g);
    $("#orgList").innerHTML = list.length ? list.map(card).join("")
      : `<div class="empty"><h2>${data.groups.length ? "Nothing matches" : "Everything is together"}</h2>
          <p>${data.groups.length ? "Try another name." : "No franchise or series is spread over more than one drive."}</p></div>`;
  };

  draw();
  if (data.tmdb.running) watchTmdb();

  $("#orgFilter").oninput = e => { filter = e.target.value.trim(); draw(); };
  $("#orgNow").onchange = e => { onlyNow = e.target.checked; localStorage.setItem("cv.orgnow", onlyNow ? "1" : ""); draw(); };
  $("#orgRecheck").onclick = async e => { e.target.disabled = true; await loadMounted(); draw(); e.target.disabled = false; toast(`${Object.keys(state.mounted || {}).length} drives connected`, "ok"); };
  $("#orgHidden").onchange = e => { showHidden = e.target.checked; draw(); };
  $$("#orgKind button").forEach(b => b.onclick = () => { localStorage.setItem("cv.orgkind", b.dataset.k); renderOrganize(); });

  const apply = async (action, moves, msg) => {
    const r = await api("/api/organize/apply", { method: "POST", body: { action, moves: moves.map(m => ({ id: m.id, to: m.to, collection: m.collection, members: m.members })) } });
    toast(msg, "ok");
    toastCollections(r.collections_set);
    if (action === "moved") refreshAfterChange();
    await reload();
  };
  $("#orgMoveAll").onclick = () => {
    const moves = data.groups.filter(g => g.status !== "no_room").flatMap(movesOf).filter(canMove);
    if (!moves.length) return toast("No move can be done now: connect the drives involved and press Recheck drives", "err");
    moveFilesDialog(moves, `${moves.length} title${moves.length === 1 ? "" : "s"}`);
  };
  $("#orgPlanAll").onclick = async () => {
    const groups = data.groups.filter(g => g.status !== "no_room" && movesOf(g).length && !planned(g));
    const moves = groups.flatMap(movesOf);
    if (!moves.length) return toast("Every proposed move is already in the action plan", "ok");
    if (!confirm(`Add every recommendation to the action plan?\n\nThis writes "Move to <drive>" in the Action plan column of ${moves.length} titles (${groups.length} groups). Nothing is moved.`)) return;
    try { await apply("plan", moves, `${moves.length} moves added to the action plan`); } catch (e) { toast(e.message, "err"); }
  };
  $("#orgList").addEventListener("change", async e => {
    const sel = e.target.closest("[data-org-target]");
    if (!sel) return;
    const key = sel.closest(".org-card").dataset.key;
    const g = data.groups.find(x => x.key === key);
    sel.disabled = true;
    try {
      if (g && planned(g)) await api("/api/organize/apply", { method: "POST", body: { action: "unplan", moves: movesOf(g).map(m => ({ id: m.id, to: m.to })) } });
      await api("/api/organize/target", { method: "POST", body: { key, drive: sel.value } });
      toast(sel.value ? `${g?.name || "This group"} will be brought together on ${sel.value}` : `${g?.name || "This group"}: back to the recommended drive`, "ok");
      await reload();
    } catch (err) { toast(err.message, "err"); sel.disabled = false; }
  });
  $("#orgList").addEventListener("click", async e => {
    const open = e.target.closest("[data-open]");
    if (open) { e.preventDefault(); return openItem(Number(open.dataset.open)); }
    const b = e.target.closest("[data-org]");
    if (!b) return;
    const key = b.closest(".org-card").dataset.key;
    const g = [...data.groups, ...data.hidden].find(x => x.key === key);
    if (!g) return;
    b.disabled = true;
    try {
      const act = b.dataset.org;
      if (act === "plan") {
        const list = movesOf(g);
        const lines = list.slice(0, 12).map(m => `• ${m.title}: ${m.drive} → ${m.to}`).join("\n");
        if (!confirm(`Add these recommended moves to the action plan of ${g.name}?\n\n${lines}${list.length > 12 ? `\n… and ${list.length - 12} more` : ""}\n\nThis only writes "Move to <drive>" in the Action plan column. Nothing is moved.`)) return;
        await apply("plan", list, `Added to the action plan: ${list.length} moves for ${g.name}`);
      }
      else if (act === "unplan") await apply("unplan", movesOf(g), `Removed from the action plan: ${g.name}`);
      else if (act === "movefiles") await moveFilesDialog(movesOf(g).filter(canMove), g.name);
      else if (act === "moved") {
        const n = movesOf(g).length;
        if (!confirm(`Move the files first.\n\nThis records ${n} title${n === 1 ? "" : "s"} of ${g.name} on ${g.target}${g.make_room?.length ? " (and the titles moved to make room on their new drives)" : ""}.${g.kind === "films" ? ` Its titles on ${g.target} without a collection get "${g.name}" as their collection.` : ""} Nothing on the drives is touched.`)) return;
        await apply("moved", movesOf(g), `${g.name}: ${n} title${n === 1 ? "" : "s"} recorded on the new drive`);
      } else if (act === "hide" || act === "unhide") {
        await api("/api/organize/hide", { method: "POST", body: { key, hidden: act === "hide" } });
        toast(act === "hide" ? `${g.name} hidden` : `${g.name} shown again`, "ok");
        await reload();
      }
    } catch (err) { toast(err.message, "err"); }
    finally { b.disabled = false; }
  });
}

async function renderDuplicates(params) {
  view.innerHTML = `<div class="loading">Loading…</div>`;
  const [all, facets] = await Promise.all([api("/api/duplicates"), loadFacets(), loadMounted()]);
  for (const g of all) {
    g.copies.sort((a, b) => (b.size_bytes || 0) - (a.size_bytes || 0));   // largest copy first
    g.free = g.bytes - (g.copies[0].size_bytes || 0);
  }
  // drive filter: only the titles with a copy on that drive
  const drive = new URLSearchParams(params).get("drive") || "";
  const perDrive = {};
  for (const g of all) for (const d of new Set(g.copies.map(c => c.drive || "?"))) perDrive[d] = (perDrive[d] || 0) + 1;
  const driveOrder = facets.drives.filter(d => perDrive[d]).concat(Object.keys(perDrive).filter(d => !facets.drives.includes(d)));
  const groups = drive ? all.filter(g => g.copies.some(c => (c.drive || "?") === drive)) : all;
  const onDrive = c => drive && (c.drive || "?") === drive;
  const wasted = groups.reduce((a, g) => a + g.free, 0);
  const mode = localStorage.getItem("cv.dupview") || "cards";
  view.innerHTML = `
    <a class="back-link" href="#/tools"><svg viewBox="0 0 24 24"><path d="M15 18l-6-6 6-6"/></svg>Extra tools</a>
    <div class="page-head"><div><h1>Duplicates</h1>
      <div class="sub">${groups.length} titles you own more than once${drive ? ` with a copy on <b>${esc(drive)}</b>` : ""} · about ${fmtBytes(wasted)} could be freed by keeping only the largest copy</div>
      <div class="sub faint">Grouped by IMDb match, or by identical title and year. Different versions of a film are not counted as duplicates: 3D, UltraHD (2160p) and TrueHD copies are kept apart from the regular copy. Fetching movie info finds more, such as "Star Wars Episode 4" and "Star Wars - Episode IV".</div></div>
      <div class="inline">
        <select id="dupDrive" title="Only titles with a copy on this drive">
          <option value="">All drives (${all.length})</option>
          ${driveOrder.map(d => `<option value="${esc(d)}" ${d === drive ? "selected" : ""}>${esc(d)} (${perDrive[d]})</option>`).join("")}
        </select>
        <input type="search" class="plain" id="dupFilter" placeholder="Filter" style="width:220px">
        <div class="seg"><button data-dv="cards" class="${mode === "cards" ? "on" : ""}" title="Cards">
          <svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="7" rx="1"/><rect x="3" y="14" width="18" height="7" rx="1"/></svg></button>
          <button data-dv="table" class="${mode === "table" ? "on" : ""}" title="Table">
          <svg viewBox="0 0 24 24"><path d="M3 6h18M3 12h18M3 18h18"/></svg></button></div>
      </div></div>
    <div id="dups"></div>`;
  $$("[data-dv]", view).forEach(b => b.onclick = () => { localStorage.setItem("cv.dupview", b.dataset.dv); renderDuplicates(params); });
  $("#dupDrive").onchange = e => go("duplicates", new URLSearchParams(e.target.value ? { drive: e.target.value } : {}));
  if (!groups.length) { $("#dups").innerHTML = `<div class="empty"><h2>No duplicates${drive ? ` on ${esc(drive)}` : ""}</h2></div>`; return; }
  if (mode === "table") return renderDupTable(groups, facets, onDrive);
  $("#dups").innerHTML = `${groups.map(g => `
      <div class="dup" data-t="${esc(g.title.toLowerCase())}">
        <div class="head"><b>${esc(g.title)} <span class="faint">${esc(g.year ?? "")}</span>${g.edition ? ` <span class="chip ${g.edition === "3D" ? "three-d" : ""}">${esc(g.edition)}</span>` : ""}</b><span class="muted">${g.n} copies · ${fmtBytes(g.bytes)}</span></div>
        <div class="copies">${g.copies.map(c => `
          <div class="copy ${onDrive(c) ? "on-drive" : ""}" data-id="${c.id}"><span class="d">${esc(c.drive ?? "?")}</span>
            <span class="t">${esc(c.title)}</span>
            <span class="ed">${c.remark ? `<span class="chip ${c.remark.startsWith("3D") ? "three-d" : ""}">${esc(c.remark)}</span>` : ""}</span>
            <span class="muted q">${esc(c.quality ?? "")} ${esc(c.container ?? "")}</span>
            <span class="num muted sz">${fmtBytes(c.size_bytes)}</span>
            <span class="act">${deletable(g, c) ? `<button class="btn small del-files" data-del="${c.id}" title="Delete this copy's files from ${esc(c.drive)}, keeping another copy${keepOptions(g, c).some(o => o.offline) && !keepOptions(g, c).some(o => !o.offline) ? " (on a drive that is not connected)" : ""}">Delete files…</button>` : ""}</span></div>`).join("")}</div>
      </div>`).join("")}`;
  bindCards($("#dups"));
  $("#dups").addEventListener("click", e => {
    const b = e.target.closest("[data-del]");
    if (!b) return;
    const g = groups.find(x => x.copies.some(c => c.id === Number(b.dataset.del)));
    deleteCopyFiles(g, g.copies.find(c => c.id === Number(b.dataset.del)), () => renderDuplicates(params));
  });
  $("#dupFilter").oninput = e => {
    const q = e.target.value.toLowerCase();
    $$(".dup", view).forEach(el => el.style.display = el.dataset.t.includes(q) ? "" : "none");
  };
}

// A copy's files can be deleted when it and at least one other copy are on drives connected now (and were
// found by a folder scan, so their folders are known). A copy kept on another drive that is not connected counts
// too: it cannot be checked, so the catalogue's word is taken and the confirm window asks for an extra tick.
const onMountedDrive = c => !!(c.scan_path && c.drive && (state.mounted || {})[c.drive]);
const keepOptions = (g, c) => {
  const on = g.copies.filter(o => o.id !== c.id && onMountedDrive(o));
  const off = g.copies.filter(o => o.id !== c.id && o.drive && o.drive !== c.drive && !(state.mounted || {})[o.drive])
    .map(o => ({ ...o, offline: true }));
  return on.concat(off);
};
const deletable = (g, c) => onMountedDrive(c) && keepOptions(g, c).length > 0;

// Delete one copy's files, keeping another: checked by the server first, confirmed in a pulsing red window.
async function deleteCopyFiles(g, c, onDone) {
  const others = keepOptions(g, c);
  let keep = others[0];
  const m = modal(`<div class="modal-body"><div class="loading">Checking both copies on disk…</div></div>`, { narrow: true,
    onClose: () => document.body.classList.remove("sensitive") });
  document.body.classList.add("sensitive");
  m.el.classList.add("danger-modal");
  const show = async () => {
    let p;
    try { p = await api(`/api/items/${c.id}/delete_files?keep=${keep.id}${keep.offline ? "&offline=1" : ""}`); } catch (e) { p = { error: e.message }; }
    m.set(`<div class="modal-body">
        <h2 class="danger-text">Delete files from ${esc(c.drive)}?</h2>
        <p style="margin:6px 0 12px"><b>${esc(g.title)}</b>${g.year ? ` <span class="faint">${esc(g.year)}</span>` : ""}</p>
        ${p.error ? `<div class="danger-text">${esc(p.error)}</div>` : `
        <div class="del-what"><div class="faint">Deleted</div>
          <div><code>${esc(p.path)}</code></div>
          <div>${p.is_dir ? `The whole folder: ${fmtInt(p.files)} file${p.files === 1 ? "" : "s"}, ` : "This video file, "}${fmtBytes(p.size)}</div></div>
        <div class="del-what keep"><div class="faint">Kept</div>
          ${others.length > 1 ? `<select id="keepSel">${others.map(o => `<option value="${o.id}" ${o.id === keep.id ? "selected" : ""}>${esc(o.drive)} · ${esc(o.quality || "")} · ${fmtBytes(o.size_bytes)}${o.offline ? " · not connected" : ""}</option>`).join("")}</select>` : ""}
          ${p.keep.offline ? `<div><b>${esc(p.keep.drive)}</b>${p.keep.path ? ` <code>${esc(p.keep.path)}</code>` : ""}</div>
            <div class="danger-text">${esc(p.keep.drive)} is not connected, so this copy cannot be checked. Only the catalogue says it is there.</div>
            <label class="inline" style="margin-top:6px;gap:6px"><input type="checkbox" id="offlineOk"> I know the copy on ${esc(p.keep.drive)} is still there</label>`
          : `<div><code>${esc(p.keep.path)}</code></div><div class="faint">Found on disk just now.</div>`}</div>
        <p class="danger-text" style="margin-top:12px"><b>The files are deleted for good, not to the Recycle Bin, so the space is free at once and they cannot be restored.</b>
          The catalogue entry of this copy is removed too.</p>`}
      </div>
      <div class="modal-foot"><button class="btn" data-act="cancel">Cancel</button>
        ${p.error ? "" : `<button class="btn danger" data-act="go" ${p.keep.offline ? "disabled" : ""}>Delete for good</button>`}</div>`);
    $("#keepSel", m.el)?.addEventListener("change", e => { keep = others.find(o => o.id === Number(e.target.value)); show(); });
    $("#offlineOk", m.el)?.addEventListener("change", e => { $("[data-act=go]", m.el).disabled = !e.target.checked; });
  };
  m.on("cancel", m.close);
  m.on("go", async b => {
    b.disabled = true; b.textContent = "Deleting…";
    try {
      const r = await api(`/api/items/${c.id}/delete_files`, { method: "POST", body: { keep: keep.id, offline: !!keep.offline } });
      toast(`Deleted for good: ${g.title} on ${c.drive} (${fmtBytes(r.size)})`, "ok");
      m.close();
      refreshAfterChange();
      onDone && onDone();
    } catch (e) { toast(e.message, "err"); b.disabled = false; b.textContent = "Try again"; }
  });
  show();
}

// Spreadsheet-style view: one row per copy, copies of a title kept together (largest first),
// sortable column headers, tick boxes, and the move / delete bar.
function renderDupTable(groups, facets, onDrive = () => false) {
  const wrap = $("#dups");
  const selected = new Set();
  let sort = JSON.parse(localStorage.getItem("cv.dupsort") || '{"key":"title","dir":1}');
  const cols = [["title", "Title"], ["year", "Year"], ["n", "Copies"], [null, "Drive"], [null, "Quality"], [null, "Type"],
    [null, "Edition"], [null, "Size"], ["bytes", "Total"], ["free", "Can free"], [null, "Subs"], [null, "Collection"], [null, "Action plan"]];
  wrap.innerHTML = `
    <div class="row" style="gap:8px;margin-bottom:10px">
      <button class="btn small" id="selSmaller" title="Tick every copy except the largest one of each title shown">Select all but the largest copy</button>
      <span class="faint">Click a column title to sort. Click a row to open it.</span></div>
    <div class="table-wrap"><table class="dup-table">
      <thead><tr><th><input type="checkbox" id="selAll" title="Select all shown"></th>
        ${cols.map(([k, l]) => k ? `<th class="sortable ${sort.key === k ? "on" : ""}" data-sort="${k}">${l}${sort.key === k ? (sort.dir > 0 ? " ▲" : " ▼") : ""}</th>` : `<th>${l}</th>`).join("")}</tr></thead>
      <tbody></tbody></table></div>
    <div id="bulkbar"></div>`;
  const body = $("tbody", wrap);
  const ordered = [...groups].sort((a, b) => sort.dir * DUP_SORTS[sort.key](a, b) || DUP_SORTS.title(a, b));
  body.innerHTML = ordered.map((g, gi) => g.copies.map((c, ci) => `
    <tr data-id="${c.id}" data-g="${gi}" data-t="${esc(g.title.toLowerCase())}" class="${gi % 2 ? "alt" : ""} ${ci === 0 ? "first" : ""} ${onDrive(c) ? "on-drive" : ""}">
      <td><input type="checkbox" data-sel="${c.id}"></td>
      <td>${ci === 0 ? `<b>${esc(g.title)}</b>${g.edition ? ` <span class="chip ${g.edition === "3D" ? "three-d" : ""}">${esc(g.edition)}</span>` : ""}`
        : `<span class="faint">${c.title !== g.title ? esc(c.title) : "〃"}</span>`}</td>
      <td class="num">${ci === 0 ? esc(g.year ?? "") : ""}</td>
      <td class="num">${ci === 0 ? g.n : ""}</td>
      <td class="drive-cell">${esc(c.drive ?? "")}</td>
      <td>${esc(c.quality ?? "")}</td>
      <td>${esc(c.container ?? "")}</td>
      <td>${c.remark ? `<span class="chip ${c.remark.startsWith("3D") ? "three-d" : ""}">${esc(c.remark)}</span>` : ""}</td>
      <td class="num">${fmtBytes(c.size_bytes)}${ci === 0 ? ` <span class="chip" title="Largest copy">largest</span>` : ""}</td>
      <td class="num">${ci === 0 ? fmtBytes(g.bytes) : ""}</td>
      <td class="num">${ci === 0 ? fmtBytes(g.free) : ""}</td>
      <td>${esc(c.subtitle ?? "")}</td>
      <td>${esc(c.collection ?? "")}</td>
      <td>${c.action_plan ? `<span class="chip warn">${esc(c.action_plan)}</span>` : ""}</td>
    </tr>`).join("")).join("");
  bindCards(body);

  const visibleBoxes = () => $$("tr", body).filter(r => r.style.display !== "none").map(r => $("input[data-sel]", r));
  const setBox = (c, on) => {
    c.checked = on;
    on ? selected.add(Number(c.dataset.sel)) : selected.delete(Number(c.dataset.sel));
    c.closest("tr").classList.toggle("sel", on);
  };
  const clearSel = () => { $$("input[data-sel]", body).forEach(c => setBox(c, false)); $("#selAll").checked = false; renderBar(); };
  const renderBar = () => mountBulkbar($("#bulkbar", wrap), selected, facets, clearSel);

  body.addEventListener("change", e => { const c = e.target.closest("input[data-sel]"); if (c) { setBox(c, c.checked); renderBar(); } });
  $("#selAll").onchange = e => { visibleBoxes().forEach(c => setBox(c, e.target.checked)); renderBar(); };
  $("#selSmaller").onclick = () => {
    visibleBoxes().forEach(c => setBox(c, !c.closest("tr").classList.contains("first")));
    renderBar();
  };
  $$("th[data-sort]", wrap).forEach(th => th.onclick = () => {
    const key = th.dataset.sort;
    localStorage.setItem("cv.dupsort", JSON.stringify({ key, dir: sort.key === key ? -sort.dir : (key === "title" || key === "year" ? 1 : -1) }));
    renderDupTable(groups, facets, onDrive);
    $("#dupFilter").dispatchEvent(new Event("input"));
  });
  $("#dupFilter").oninput = e => {
    const q = e.target.value.toLowerCase();
    $$("tr", body).forEach(r => r.style.display = r.dataset.t.includes(q) ? "" : "none");
  };
}

/* ---------------------------------------------------------------- scan folder */

let lastScan = null;   // the scan being confirmed, kept while you move around the app

// Scan drive: pick one of your drives and read all of it again from its root (a full refresh: every title's files,
// sizes and subtitles are read again; titles no longer there can be removed). A new drive is scanned from a folder.
async function renderScan(params) {
  const drives = await loadDrives();
  const facets = await loadFacets();
  const p = new URLSearchParams(params);
  const want = p.get("rescan") || p.get("drive") || "";
  if (lastScan && !p.get("new") && !(p.get("rescan") && lastScan.rescan_drive !== p.get("rescan"))) return renderScanConfirm(lastScan, drives, facets);
  try { state.mounted = await api("/api/drives/mounted"); } catch { /* another computer */ }
  const hdds = drives.filter(d => d.media !== "disc" && !["retired", "failed"].includes(d.status));
  const on = d => !!(state.mounted || {})[d.label];
  let pick = hdds.find(d => d.label.toLowerCase() === want.toLowerCase())?.label || "";
  const recent = JSON.parse(localStorage.getItem("cv.scanPaths") || "[]");
  const byDrive = JSON.parse(localStorage.getItem("cv.scanPathByDrive") || "{}");
  const sorted = [...hdds].sort((x, y) => (on(y) - on(x)) || x.label.localeCompare(y.label, undefined, { numeric: true }));
  view.innerHTML = `
    <div class="page-head"><div><h1>Scan drive</h1>
      <div class="sub">Pick a drive to read all of it again from its root: every title's files, sizes, quality and subtitles
        are read afresh, new titles are added, and titles no longer on the drive can be removed. Titles found again keep
        their IMDb info, poster, collection, action plan and notes. Nothing changes until you confirm.</div></div></div>
    <div class="card-panel scan-panel">
      <div class="sd-grid">${sorted.map(d => `<button class="sd-drive ${on(d) ? "on" : ""} ${d.label === pick ? "sel" : ""}" data-sd="${esc(d.label)}" ${on(d) ? "" : `title="${esc(d.label)} is not connected"`}>
          <b>${esc(d.label)}</b><span class="faint">${fmtInt(d.items)} titles · ${fmtBytes(d.used_bytes)}</span>
          <span class="sd-at">${on(d) ? esc(state.mounted[d.label]) : "not connected"}</span></button>`).join("")}</div>
      <div id="sdPanel" class="sd-panel"></div>
    </div>
    <details class="card-panel scan-panel sd-new" ${p.get("drive") && !pick ? "open" : ""}><summary><b>A new drive</b> <span class="faint">· record what is in a folder or disk on a drive not in your list yet</span></summary>
      <div class="field" style="margin-top:12px"><label>Folder to scan</label>
        <div class="inline"><input type="text" id="scanPath" placeholder="e.g. G:\\ or G:\\Movies" style="flex:1" value="${esc(p.get("path") || recent[0] || "")}">
          <button class="btn" id="browse">Browse…</button></div></div>
      <div class="field"><label>Record on drive <span class="faint">(you can change it on the next page)</span></label>
        <input type="text" id="scanDrive" list="scanDrives" placeholder="Drive label, e.g. 4TB-G" style="width:220px" value="${esc(!pick ? p.get("drive") || "" : "")}">
        <datalist id="scanDrives">${drives.map(d => `<option value="${esc(d.label)}">`).join("")}</datalist></div>
      <div class="faint" style="margin:-4px 0 14px">Each sub-folder becomes one title, and so does each video file lying directly in the folder.
        A folder named "[PACK] Name" is a collection: the titles inside it get that collection.</div>
      <button class="btn primary" id="scanGo">Scan</button>
      <div id="scanProg" class="srv-progress scan-prog" hidden></div>
      ${recent.length ? `<div class="recent-paths"><span class="faint">Recent:</span> ${recent.map(r => `<a href="#" data-path="${esc(r)}">${esc(r)}</a>`).join("")}</div>` : ""}
    </details>`;

  // What a finished scan leads to: the confirm page (rescan: compared with the drive's titles).
  const finished = (r, label, btn, idle) => {
    localStorage.setItem("cv.scanPaths", JSON.stringify([r.path, ...recent.filter(x => x !== r.path)].slice(0, 6)));
    r.drive = label || r.suggested_drive || "";
    r.entries.forEach((e, i) => {
      e.i = i;
      if (e.match) {   // found again: keep the title as catalogued, not as guessed from the folder name
        // ...unless the name now reads as another title than the catalogued one and IMDb's (the scanner learned
        // to read it): then the new title (and year) is offered, and an automatic match is looked up again
        const retitle = (e.changes || []).includes("title"), rekind = (e.changes || []).includes("kind");
        if (retitle) { e.retitle = true; e.year = e.year ?? e.match.year; }
        else { e.title = e.match.title; e.year = e.match.year ?? e.year; }
        if (!rekind) e.kind = e.match.kind || e.kind;
        e.collection = e.match.collection ?? e.collection;
      }
    });
    if (r.rescan_drive) {
      byDrive[r.rescan_drive] = r.path;
      localStorage.setItem("cv.scanPathByDrive", JSON.stringify(byDrive));
      r.removeIds = new Set((r.missing || []).filter(m => !m.unknown_place).map(m => m.id));
    }
    lastScan = r;
    if (!r.entries.length) {   // never offer to wipe a drive because a folder was empty or unreachable
      lastScan = null;
      toast(r.rescan_drive ? "Nothing found on the drive. Check that it is the right disk: nothing was changed." : "No folders or video files found there", "err");
      idle(); return;
    }
    if (location.hash.startsWith("#/scan")) { if (location.hash === "#/scan") route(); else go("scan"); }
    else toast(`Scan finished: ${r.entries.length} titles found. Open “Scan drive” to check and record them.`, "ok");
  };

  // The drive picked: where it is now, and Scan.
  const panel = $("#sdPanel");
  const showPick = async () => {
    $$("[data-sd]", view).forEach(b => b.classList.toggle("sel", b.dataset.sd === pick));
    if (!pick) { panel.innerHTML = `<div class="faint">Pick a drive above. Connected drives are green.</div>`; return; }
    const label = pick;
    panel.innerHTML = `<div class="loading">Finding ${esc(label)}…</div>`;
    let last = null;
    try { last = await api(`/api/drives/${encodeURIComponent(label)}/last_scan`); } catch (e) { last = { error: e.message }; }
    if (pick !== label) return;
    if (!last?.root) {
      panel.innerHTML = `<div class="danger-text">${esc(label)} is not connected to the computer running CineVault${last?.error ? ` (${esc(last.error)})` : ""}.</div>
        <div class="faint">Connect it (or share it on the server) and pick it again.</div>`;
      return;
    }
    const only = last.scan_folder;
    panel.innerHTML = `<div class="sd-root">${only
        ? `Reads only <code>${esc(last.scan_path)}</code> on <b>${esc(label)}</b> <span class="faint">(the folder you chose for this drive; titles elsewhere on it are left as they are)</span>`
        : `Reads all of <b>${esc(label)}</b> from <code>${esc(last.root)}</code>`}</div>
      <div class="inline" style="margin-top:6px;gap:8px">
        <button class="btn small" id="sdFolder" title="Read only one folder of this drive from now on, for a drive where only that folder holds your films">${only ? "Change folder…" : "Read only one folder…"}</button>
        ${only ? `<button class="btn small ghost" id="sdWhole">Read the whole drive again</button>` : ""}</div>
      <div class="faint" style="margin:8px 0 12px">Every title's subtitles and episode files are read again, so a full drive takes a while. Stop at any time: nothing changes until you confirm.</div>
      <button class="btn primary" id="sdGo">Scan ${esc(label)}</button>
      <div id="sdProg" class="srv-progress scan-prog" hidden></div>`;
    const setFolder = async folder => {
      try {
        await api(`/api/drives/${encodeURIComponent(label)}/scan_folder`, { method: "POST", body: { folder } });
        toast(folder ? `${label}: from now on only ${folder} is read` : `${label}: the whole drive is read again`, "ok");
        showPick();
      } catch (e) { toast(e.message, "err"); }
    };
    $("#sdFolder").onclick = () => browseFolders(last.scan_path || last.root, path => setFolder(path), () => label);
    if ($("#sdWhole")) $("#sdWhole").onclick = () => setFolder("");
    $("#sdGo").onclick = async () => {
      const btn = $("#sdGo");
      const idle = () => { if (btn.isConnected) { btn.disabled = false; btn.textContent = `Scan ${label}`; } };
      btn.disabled = true; btn.textContent = "Scanning…";
      try {
        const r = await scanWithProgress({ path: last.scan_path || last.root, rescan_drive: label, all_subs: true }, $("#sdProg"));
        if (!r) return idle();     // stopped
        finished(r, label, btn, idle);
      } catch (e) { toast(e.message, "err"); idle(); }
    };
  };
  $$("[data-sd]", view).forEach(b => b.onclick = () => { pick = b.dataset.sd; showPick(); });
  showPick();

  // A new drive: a folder of your choice.
  $$("[data-path]", view).forEach(a => a.onclick = e => { e.preventDefault(); $("#scanPath").value = a.dataset.path; });
  $("#browse").onclick = () => browseFolders($("#scanPath").value, path => { $("#scanPath").value = path; }, () => $("#scanDrive")?.value);
  $("#scanPath").onkeydown = e => { if (e.key === "Enter") $("#scanGo").click(); };
  $("#scanGo").onclick = async () => {
    const path = $("#scanPath").value.trim();
    if (!path) return toast("Type or browse to a folder first", "err");
    const btn = $("#scanGo");
    const idle = () => { if (btn.isConnected) { btn.disabled = false; btn.textContent = "Scan"; } };
    btn.disabled = true; btn.textContent = "Scanning…";
    try {
      const r = await scanWithProgress({ path }, $("#scanProg"));
      if (!r) return idle();
      finished(r, $("#scanDrive").value.trim(), btn, idle);
    } catch (e) { toast(e.message, "err"); idle(); }
  };
}

// A magnifying glass going over three folders, lighting each as it passes (CSS animation, see .scan-anim).
const SCAN_GLASS = `<svg class="scan-anim" viewBox="0 0 88 50" aria-hidden="true">
  ${[6, 32, 58].map((x, i) => `<path class="sa-f sa-f${i + 1}" d="M${x} 24h8l2.5 3h11.5v15h-22z"/>`).join("")}
  <g class="sa-glass"><circle r="8.5"/><circle class="sa-shine" r="5" /><path d="M6 6l7 7"/></g></svg>`;

// Run a scan in the background and show what CineVault is doing in `box`: the step, a progress bar, the folder
// or file it is at, how many of how many, and the time taken, with a Stop button. Resolves to the scan result,
// or null when stopped.
async function scanWithProgress(body, box) {
  const { job } = await api("/api/scan", { method: "POST", body: { ...body, background: true } });
  const secs = s => s < 60 ? `${Math.round(s)} s` : `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`;
  // The magnifying glass is drawn once, so its animation runs on while the text beside it is redrawn.
  box.innerHTML = `${SCAN_GLASS}<div class="scan-body"></div>`;
  const body_ = $(".scan-body", box);
  const draw = j => {
    if (!box.isConnected) return;
    box.hidden = false;
    box.classList.toggle("stopping", !!j.cancel);
    const count = j.total ? `${Math.min(j.done + (j.phase === "read" && j.done < j.total ? 1 : 0), j.total)} of ${j.total}` : "";
    const what = { read: "Reading folder sizes and names", subs: "Checking subtitles inside the videos and next to them",
                   compare: "Comparing with the catalogue" }[j.phase] || j.label;
    body_.innerHTML = `<div class="srv-step"><span>${esc(what)}${count ? ` · <b>${count}</b>` : ""}</span><b>${Math.round(j.percent || 0)}%</b></div>
      <div class="bar progress"><i style="width:${Math.max(2, j.percent || 0).toFixed(1)}%"></i></div>
      <div class="scan-now"><span class="faint" title="${esc(j.current || "")}">${j.current ? esc(j.current) : "&nbsp;"}</span>
        <span class="faint">${secs(j.elapsed || 0)}</span>
        <button class="btn small ghost" data-stop ${j.cancel ? "disabled" : ""}>${j.cancel ? "Stopping…" : "Stop"}</button></div>`;
    $("[data-stop]", box).onclick = ev => { ev.target.disabled = true; ev.target.textContent = "Stopping…"; box.classList.add("stopping");
      api(`/api/scan/job/${job}`, { method: "DELETE" }).catch(() => {}); };
  };
  for (;;) {
    let j;
    try { j = await api(`/api/scan/job/${job}`); }
    catch (e) { if (/not known/.test(e.message)) throw e; await new Promise(r => setTimeout(r, 1000)); continue; }
    draw(j);
    if (!j.running) {
      if (j.cancelled) { box.hidden = true; toast("Scan stopped. Nothing was changed.", "ok"); return null; }
      if (j.error) { box.hidden = true; throw new Error(j.error); }
      return j.result;
    }
    await new Promise(r => setTimeout(r, 400));
  }
}

// Follow a background /api/scan/import job in a window: its steps (done ones ticked), a bar, the title being
// recorded and the time taken. A step that waits long for the catalogue says why. Resolves to the import result.
const IMPORT_STEPS = [["open", "Opening the catalogue"], ["record", "Recording titles"],
  ["remove", "Removing titles no longer on the drive"], ["disk", "Marking the disk"], ["save", "Saving"],
  ["wish", "Checking the wish list"], ["collections", "Naming franchises now together on one drive"]];
async function importWithProgress(job, heading, has) {
  const steps = IMPORT_STEPS.filter(([k]) => has[k] !== false);
  const m = modal(`<div class="modal-body imp-prog"><h2>${esc(heading)}</h2>
      <ol class="imp-steps">${steps.map(([k, label]) => `<li data-step="${k}"><i></i><span>${esc(label)}</span><b></b></li>`).join("")}</ol>
      <div class="srv-step"><span class="imp-now faint">&nbsp;</span><b class="imp-pct">0%</b></div>
      <div class="bar progress"><i style="width:2%"></i></div>
      <div class="scan-now"><span class="imp-hint faint">&nbsp;</span><span class="imp-time faint"></span></div>
    </div>`, { narrow: true });
  const el = m.el;
  const secs = s => s < 60 ? `${Math.round(s)} s` : `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`;
  let phaseSince = 0, lastKey = "";
  const draw = j => {
    if (!el.isConnected) return;
    const at = steps.findIndex(([k]) => k === j.phase);
    $$("[data-step]", el).forEach((li, i) => {
      li.className = !j.running || i < at ? "done" : i === at ? "now" : "";
      $("b", li).textContent = li.dataset.step === "record" && j.phase === "record" && j.total ? `${Math.min(j.done + 1, j.total)} of ${j.total}` : "";
    });
    $(".imp-now", el).textContent = j.current || "\u00a0";
    $(".imp-now", el).title = j.current || "";
    $(".imp-pct", el).textContent = `${Math.round(j.percent || 0)}%`;
    $(".bar i", el).style.width = `${Math.max(2, j.percent || 0).toFixed(1)}%`;
    $(".imp-time", el).textContent = secs(j.elapsed || 0);
    const key = `${j.phase}|${j.done}`;
    if (key !== lastKey) { lastKey = key; phaseSince = j.elapsed || 0; }
    const still = (j.elapsed || 0) - phaseSince;
    $(".imp-hint", el).textContent = still < 4 ? "\u00a0"
      : j.phase === "open" || j.phase === "save" ? "Waiting for the catalogue: a movie info fetch or another job may be writing to it…"
      : j.phase === "disk" ? "Writing the drive's mark at the disk root (a sleeping disk can take a moment to wake)…"
      : j.phase === "collections" ? "Looking through the franchises on every drive…"
      : "Still working…";
  };
  try {
    for (;;) {
      let j;
      try { j = await api(`/api/scan/job/${job}`); }
      catch (e) { if (/not known/.test(e.message)) throw e; await new Promise(r => setTimeout(r, 1000)); continue; }
      draw(j);
      if (!j.running) {
        if (j.error) throw new Error(j.error);
        await new Promise(r => setTimeout(r, 350));     // let the full bar show
        return j.result;
      }
      await new Promise(r => setTimeout(r, 300));
    }
  } finally { m.close(); }
}

function renderScanConfirm(scan, drives, facets) {
  const isRescan = !!scan.rescan_drive;
  const missing = scan.missing || [];
  const onDrive = (e, label) => e.existing.filter(x => (x.drive || "").toLowerCase() === label.toLowerCase());
  // New scan: tick everything except titles already recorded on the chosen drive. Rescan: tick everything.
  if (!scan.ticked) scan.ticked = new Set(scan.entries.filter(e => isRescan || !onDrive(e, scan.drive).length).map(e => e.i));
  const counts = { new: 0, changed: 0, same: 0 };
  scan.entries.forEach(e => { if (e.status) counts[e.status]++; });
  view.innerHTML = `
    <div class="page-head"><div><h1>${isRescan ? `Rescan ${esc(scan.drive)}` : "Confirm scanned titles"}</h1>
      <div class="sub">${scan.entries.length} found in <b>${esc(scan.path)}</b>${scan.volume_label ? ` (disk name ${esc(scan.volume_label)})` : ""} · ${fmtBytes(scan.total_bytes)}
        ${scan.disk_tag?.drive ? ` · <span class="chip status-new" title="Found ${esc(driveTagName())} at ${esc(scan.disk_root)}">Recognised as ${esc(scan.disk_tag.drive)}</span>` : ""}</div>
      ${isRescan ? `<div class="chips" style="margin-top:8px">
          <span class="chip status-new">${counts.new} new</span><span class="chip warn">${counts.changed} changed</span>
          <span class="chip">${counts.same} unchanged</span><a href="#" class="chip status-missing" id="toMissing" title="Show them">${missing.length} no longer on the drive</a></div>
        <div class="sub faint">Titles found again keep their IMDb info, poster, collection, action plan and notes; their size and file details are refreshed.</div>`
      : `<div class="sub faint">Check the titles guessed from the folder names, untick anything you don't want, choose the drive, then record.</div>`}</div>
      <div class="inline"><button class="btn" id="rescan">${isRescan ? "Scan again" : "Scan another folder"}</button></div></div>
    <div class="scan-bar card-panel">
      <div class="field" style="margin:0"><label>${isRescan ? "Drive" : "Record on drive"}</label>
        <input type="text" id="confDrive" list="confDrives" placeholder="Drive label" style="width:200px" value="${esc(scan.drive)}" ${isRescan ? "readonly" : ""}>
        <datalist id="confDrives">${drives.map(d => `<option value="${esc(d.label)}">`).join("")}</datalist></div>
      <div id="driveInfo" class="muted"></div>
      <label class="inline mark-disk" title="A small hidden file with this drive's id, so later scans and Open folder recognise the disk whatever its letter">
        <input type="checkbox" id="markDisk"> <span id="markDiskText"></span></label>
      <span style="flex:1"></span>
      <button class="btn small" data-tick="all">Tick all</button>
      <button class="btn small" data-tick="none">Untick all</button>
      ${isRescan ? "" : `<button class="btn small" data-tick="new" title="Untick titles you already have anywhere">Only titles not in the catalogue</button>`}
    </div>
    <div class="table-wrap sheet scan-table"><table>
      <thead><tr><th><input type="checkbox" id="tickAll"></th><th>Folder / file</th><th>Title</th><th>Year</th><th>Edition</th><th>Quality</th><th title="Film language, from the code after the year (KR, CN, JP...)">Lang</th><th title="EN: English subtitles found inside the video or next to it. NoSub: written in the folder name">Subs</th><th>Season</th><th>Episodes</th><th>Size</th><th>${isRescan ? "Status" : "Already in catalogue"}</th>
        <th>Kind</th><th>Type</th><th>Collection</th></tr></thead>
      <tbody>${scan.entries.map(e => `
        <tr data-i="${e.i}">
          <td><input type="checkbox" data-tick-row ${scan.ticked.has(e.i) ? "checked" : ""}></td>
          <td class="folder" title="${esc(e.path)}">${e.is_dir ? "📁" : "🎞"} ${esc(e.name)}${e.videos > 1 ? ` <span class="faint">(${e.videos} videos)</span>` : ""}</td>
          <td><input class="cell-in" data-k="title" value="${esc(e.title)}" style="min-width:200px;width:100%"></td>
          <td><input class="cell-in" data-k="year" value="${esc(e.year ?? "")}" style="width:64px"></td>
          <td><input class="cell-in" data-k="remark" list="dl-r" value="${esc(e.remark ?? "")}" style="width:118px" placeholder="—"></td>
          <td><input class="cell-in" data-k="quality" list="dl-q" value="${esc(e.quality ?? "")}" style="width:76px"></td>
          <td><input class="cell-in" data-k="audio" value="${esc(e.audio ?? "")}" style="width:46px" placeholder="—" title="${esc(langName(e.audio))}"></td>
          <td><input class="cell-in" data-k="subtitle" value="${esc(e.subtitle ?? "")}" style="width:64px" placeholder="—"
            title="${esc(e.sub_status === "skipped" ? "Unchanged since the last scan: subtitles not checked again (as recorded)" : e.sub_status === "english" ? "English subtitles found" : e.sub_status === "partly" ? "English subtitles for some videos" : e.sub_langs?.length ? `Subtitles found: ${e.sub_langs.join(", ")} (no English)` : e.sub_status === "none" ? "No subtitles found" : "")}"></td>
          <td><input class="cell-in" data-k="season" value="${esc(e.season ?? "")}" style="width:70px" placeholder="—"></td>
          <td><input class="cell-in" data-k="episodes" value="${esc(e.episodes ?? "")}" style="width:96px" placeholder="—"></td>
          <td class="num">${fmtBytes(e.size_bytes)}</td>
          <td class="existing"></td>
          <td><select class="cell-in" data-k="kind">${facets.kinds.map(k => `<option value="${k}" ${k === e.kind ? "selected" : ""}>${KIND_LABEL[k]}</option>`).join("")}</select></td>
          <td><input class="cell-in" data-k="container" list="dl-c" value="${esc(e.container ?? "")}" style="width:72px"></td>
          <td><input class="cell-in" data-k="collection" list="dl-col" value="${esc(e.collection ?? "")}" style="width:140px"></td>
        </tr>`).join("")}</tbody></table></div>
    ${isRescan && missing.length ? `
    <div class="card-panel missing-panel">
      <div class="row" style="justify-content:space-between"><h2>No longer on ${esc(scan.drive)} (${missing.length})</h2>
        <div class="inline"><button class="btn small" data-rm="all">Remove all</button><button class="btn small" data-rm="none">Keep all</button></div></div>
      <p class="faint">These are recorded on ${esc(scan.drive)} but were not found in this scan. Ticked ones are removed from the catalogue
        (nothing on disk is touched). Untick any that are still there, for example in a folder you did not scan, or that you moved and will record elsewhere.
        Titles found earlier in another folder of the disk are not listed.</p>
      ${missing.some(m => m.unknown_place) ? `<p class="faint"><span class="chip">Folder unknown</span> titles were recorded before CineVault kept folder paths, so
        they may be in a folder you did not scan: they are kept unless you tick them. Rescanning the whole disk once records every path.</p>` : ""}
      <div class="table-wrap"><table><thead><tr><th></th><th>Title</th><th>Year</th><th>Season</th><th>Size</th><th>Info</th></tr></thead>
        <tbody>${missing.map(m => `<tr data-mid="${m.id}">
          <td><input type="checkbox" data-rm-row ${scan.removeIds.has(m.id) ? "checked" : ""}></td>
          <td>${esc(m.title)}${m.action_plan ? ` <span class="chip warn">${esc(m.action_plan)}</span>` : ""}${m.unknown_place ? ` <span class="chip" title="Recorded before folder paths were kept: it may be in a folder you did not scan">Folder unknown</span>` : ""}</td>
          <td class="num">${esc(m.year ?? "")}</td><td>${esc(seasonText(m))}</td>
          <td class="num">${fmtBytes(m.size_bytes)}</td>
          <td>${m.imdb_id ? `<span class="chip" title="Its IMDb info and poster go with it">IMDb matched</span>` : ""}${m.collection ? ` <span class="faint">${esc(m.collection)}</span>` : ""}</td>
        </tr>`).join("")}</tbody></table></div>
    </div>` : ""}
    <datalist id="dl-q">${facets.qualities.map(v => `<option value="${esc(v)}">`).join("")}</datalist>
    <datalist id="dl-c">${facets.containers.map(v => `<option value="${esc(v)}">`).join("")}</datalist>
    <datalist id="dl-r">${facets.remarks.map(v => `<option value="${esc(v)}">`).join("")}</datalist>
    <datalist id="dl-col">${facets.collections.map(v => `<option value="${esc(v)}">`).join("")}</datalist>
    <div class="bulkbar scan-foot"><b id="tickCount"></b>
      <select id="bulkKind" title="Set the kind of every ticked title"><option value="">Set kind of ticked…</option>${facets.kinds.map(k => `<option value="${k}">${KIND_LABEL[k]}</option>`).join("")}</select>
      <span class="spacer" style="flex:1"></span>
      <button class="btn" id="scanCancel">Discard scan</button>
      <button class="btn primary" id="scanSave"></button></div>`;

  const body = $(".scan-table tbody");
  const entry = tr => scan.entries[Number(tr.dataset.i)];
  $("#bulkKind").onchange = e => {
    const k = e.target.value;
    if (!k) return;
    let n = 0;
    for (const tr of body.querySelectorAll("tr[data-i]")) {
      const en = entry(tr);
      if (!en || !scan.ticked.has(en.i)) continue;
      en.kind = k;
      const sel = tr.querySelector("[data-k=kind]");
      if (sel) sel.value = k;
      n++;
    }
    e.target.value = "";
    toast(`${n} ${n === 1 ? "title" : "titles"} set to ${KIND_LABEL[k]}${isRescan ? ". Titles already recorded keep their kind: change those in the library" : ""}`, "ok");
  };
  const refresh = () => {
    const label = scan.drive;
    const d = drives.find(x => x.label.toLowerCase() === label.toLowerCase());
    const sel = scan.entries.filter(e => scan.ticked.has(e.i));
    let bytes = sel.reduce((a, e) => a + (e.size_bytes || 0), 0);
    if (isRescan) {
      const add = sel.filter(e => !e.match).length, rm = scan.removeIds.size;
      const chg = sel.filter(e => e.status === "changed").length, same = sel.filter(e => e.status === "same").length;
      // what the drive will hold: ticked rows, unticked rows already recorded, and missing titles kept
      const used = bytes + scan.entries.filter(e => !scan.ticked.has(e.i) && e.match).reduce((a, e) => a + (e.match.size_bytes || 0), 0)
        + missing.filter(m => !scan.removeIds.has(m.id)).reduce((a, m) => a + (m.size_bytes || 0), 0);
      $("#tickCount").textContent = `${add} new · ${chg} changed · ${same} unchanged · ${rm} to remove`;
      $("#scanSave").textContent = `Update ${label}`;
      $("#scanSave").disabled = !sel.length && !rm;
      $("#driveInfo").innerHTML = d ? `Now ${fmtInt(d.items)} titles · ${fmtBytes(d.used_bytes)}. After: ${fmtInt(d.items + add - rm)} titles · ${fmtBytes(used)}${
        d.capacity_bytes ? ` of ${fmtBytes(d.capacity_bytes, 1)}` : ""}` : "";
    } else {
    $("#tickCount").textContent = `${sel.length} of ${scan.entries.length} ticked · ${fmtBytes(bytes)}`;
    $("#scanSave").textContent = label ? `Record ${sel.length} ${sel.length === 1 ? "title" : "titles"} on ${label}` : "Choose a drive";
    $("#scanSave").disabled = !label || !sel.length;
    $("#driveInfo").innerHTML = !label ? "" : !d ? `<span class="chip warn">New drive</span> ${esc(label)} will be added to your drive list`
      : `${esc(d.label)} has ${fmtInt(d.items)} titles · ${fmtBytes(d.used_bytes)} used${d.capacity_bytes ? ` of ${fmtBytes(d.capacity_bytes, 1)} · after this: ${
          d.capacity_bytes - d.used_bytes - bytes < 0 ? `<span class="over-note">${fmtBytes(bytes - (d.capacity_bytes - d.used_bytes))} over capacity</span>` : `${fmtBytes(d.capacity_bytes - d.used_bytes - bytes)} free`}` : ""}`;
    }
    const tagFor = scan.disk_tag?.drive || scan.disk_tag?.label;
    if (scan.markDisk === undefined) scan.markDisk = !scan.disk_is_system && (!tagFor || !label || tagFor.toLowerCase() === label.toLowerCase());
    $("#markDisk").checked = scan.markDisk;
    $("#markDiskText").innerHTML = !label ? `Mark the disk` : tagFor && tagFor.toLowerCase() !== label.toLowerCase()
      ? `<span class="over-note">This disk is marked as ${esc(tagFor)}.</span> Mark it as ${esc(label)} instead`
      : tagFor ? `Disk marked as ${esc(label)} <span class="faint">(${esc(driveTagName())})</span>`
      : `Mark this disk as ${esc(label)} <span class="faint">(writes ${esc(driveTagName())} to ${esc(scan.disk_root || "its root")})</span>${
        scan.disk_is_system ? ` <span class="over-note">This is the Windows disk</span>` : ""}`;
    $$("tr", body).forEach(tr => {
      const e = entry(tr);
      tr.classList.toggle("sel", scan.ticked.has(e.i));
      if (isRescan) {
        const m = e.match;
        const what = { size_bytes: () => `size ${fmtBytes(m.size_bytes)} → ${fmtBytes(e.size_bytes)}`, quality: () => `${m.quality || "?"} → ${e.quality}`,
          container: () => `${m.container || "?"} → ${e.container}`, remark: () => `${m.remark || "none"} → ${e.remark}`, episodes: () => `ep ${m.episodes || "?"} → ${e.episodes}`,
          season: () => `season ${m.season || "none"} → ${e.season || "none"}`,
          title: () => `title “${m.title}” → “${e.title}”`, kind: () => `${KIND_LABEL[m.kind] || m.kind} → ${KIND_LABEL[e.kind] || e.kind}` };
        const others = e.existing.filter(x => (x.drive || "").toLowerCase() !== label.toLowerCase());
        $(".existing", tr).innerHTML = (e.status === "new" ? `<span class="chip status-new">New</span>`
          : e.status === "changed" ? `<span class="chip warn" title="${esc((e.changes || []).map(k => what[k]?.()).filter(Boolean).join(" · "))}">Changed</span> <span class="faint">${esc((e.changes || []).map(k => what[k]?.()).filter(Boolean).join(" · "))}</span>`
          : `<span class="faint">Unchanged</span>`) + others.map(x => ` <span class="chip">On ${esc(x.drive || "?")}</span>`).join("");
        return;
      }
      $(".existing", tr).innerHTML = e.existing.map(x => {
        const same = label && (x.drive || "").toLowerCase() === label.toLowerCase();
        return `<span class="chip ${same ? "warn" : ""}" title="${esc([x.title, x.year, seasonText(x), x.quality, x.remark, fmtBytes(x.size_bytes)].filter(Boolean).join(" · "))}">${same ? "Already on this drive" : `On ${esc(x.drive || "?")}`}</span>`;
      }).join(" ") || `<span class="faint">New</span>`;
    });
    $("#tickAll").checked = sel.length === scan.entries.length;
  };
  refresh();

  body.addEventListener("change", e => {
    const tr = e.target.closest("tr");
    if (e.target.matches("[data-tick-row]")) {
      e.target.checked ? scan.ticked.add(entry(tr).i) : scan.ticked.delete(entry(tr).i);
      refresh();
    }
  });
  body.addEventListener("input", e => {   // keep edits in the scan, so they survive leaving the page
    const k = e.target.dataset.k;
    if (k) entry(e.target.closest("tr"))[k] = e.target.value;
  });
  const mp = $(".missing-panel");
  const tm = $("#toMissing");
  if (tm) tm.onclick = e => { e.preventDefault(); mp ? mp.scrollIntoView({ behavior: "smooth" }) : toast("Nothing to remove"); };
  if (mp) {
    mp.addEventListener("change", e => {
      if (!e.target.matches("[data-rm-row]")) return;
      const id = Number(e.target.closest("tr").dataset.mid);
      e.target.checked ? scan.removeIds.add(id) : scan.removeIds.delete(id);
      refresh();
    });
    $$("[data-rm]", mp).forEach(b => b.onclick = () => {
      scan.removeIds = new Set(b.dataset.rm === "all" ? missing.filter(m => !m.unknown_place).map(m => m.id) : []);
      $$("[data-rm-row]", mp).forEach(c => c.checked = b.dataset.rm === "all");
      refresh();
    });
  }
  $("#tickAll").onchange = e => { scan.ticked = new Set(e.target.checked ? scan.entries.map(x => x.i) : []); $$("[data-tick-row]", body).forEach(c => c.checked = e.target.checked); refresh(); };
  $$("[data-tick]", view).forEach(b => b.onclick = () => {
    const how = b.dataset.tick;
    scan.ticked = new Set(scan.entries.filter(e => how === "all" || (how === "new" && !e.existing.length)).map(e => e.i));
    $$("tr", body).forEach(tr => { $("[data-tick-row]", tr).checked = scan.ticked.has(entry(tr).i); });
    refresh();
  });
  $("#markDisk").onchange = e => { scan.markDisk = e.target.checked; };
  if (!isRescan) $("#confDrive").oninput = e => {
    const before = scan.drive;
    scan.drive = e.target.value.trim();
    // untick titles already on the newly chosen drive, re-tick those that were only unticked for the old one
    for (const en of scan.entries) {
      if (scan.drive && onDrive(en, scan.drive).length) scan.ticked.delete(en.i);
      else if (before && onDrive(en, before).length) scan.ticked.add(en.i);
    }
    $$("tr", body).forEach(tr => { $("[data-tick-row]", tr).checked = scan.ticked.has(entry(tr).i); });
    refresh();
  };
  $("#rescan").onclick = () => { if (isRescan) lastScan = null; go("scan", new URLSearchParams(isRescan ? { new: "1", rescan: scan.drive } : { new: "1", drive: scan.drive })); };
  $("#scanCancel").onclick = () => {
    if (!confirm("Discard this scan? Nothing has been recorded.")) return;
    lastScan = null;
    go("scan", new URLSearchParams({ new: "1" }));
  };
  $("#scanSave").onclick = async () => {
    const sel = scan.entries.filter(e => scan.ticked.has(e.i));
    if (sel.some(e => !String(e.title || "").trim())) return toast("Every ticked row needs a title", "err");
    const rm = isRescan ? [...scan.removeIds] : [];
    if (rm.length && !confirm(`Remove ${rm.length} ${rm.length === 1 ? "title" : "titles"} no longer on ${scan.drive} from the catalogue?\n\nNothing on disk is touched.`)) return;
    const btn = $("#scanSave");
    btn.disabled = true;
    try {
      const { job } = await api("/api/scan/import", { method: "POST", body: {
        background: true,
        drive: scan.drive,
        entries: sel.map(e => ({ title: e.title, year: e.year || null, kind: e.kind, quality: e.quality || null,
          container: e.container || null, remark: e.remark || null, collection: e.collection || null,
          size_bytes: e.size_bytes, season: e.season || null, episodes: e.episodes || null,
          audio: e.audio || null, subtitle: e.subtitle || null, note: e.note || null,
          path: e.path, name: e.name, main_file: e.main_file || null, files: e.files || null,
          match_id: isRescan && e.match ? e.match.id : undefined, retitle: e.retitle || undefined,
          rekind: (e.changes || []).includes("kind") || undefined })),
        remove_ids: rm,
        path: scan.path, mark_disk: !!scan.markDisk,
      } });
      const r = await importWithProgress(job, isRescan ? `Updating ${scan.drive}` : `Recording on ${scan.drive}`,
        { record: !!sel.length, remove: rm.length > 0, disk: !!(scan.markDisk && scan.path) });
      lastScan = null;
      if (r.tag?.error) toast(r.tag.error, "err");
      toast(isRescan ? `${r.drive} updated: ${r.added} added, ${r.updated} updated, ${r.removed} removed` : `Recorded ${r.added} titles on ${r.drive}`, "ok");
      toastCollections(r.collections_set);
      if (r.wish_found?.length) toast(`Found from your wish list: ${r.wish_found.map(w => `${w.title}${w.year ? ` (${w.year})` : ""}`).join(", ")}. Taken off the wish list.`, "ok");
      refreshAfterChange();
      go(`drive/${encodeURIComponent(r.drive)}`);
    } catch (e) { toast(e.message, "err"); btn.disabled = false; }
  };
}

// Folder picker. With forDrive (a function giving the drive label the folder is for), the top says which drive
// you are choosing for, and whether the disk you are browsing is marked as that drive.
function browseFolders(start, onPick, forDrive) {
  const m = modal(`<div class="modal-body">
      <h2>Choose a folder</h2>
      <div id="fsFor" class="fs-for" hidden></div>
      <div class="inline" style="margin:10px 0"><button class="btn small" id="fsUp">↑ Up</button><code id="fsPath" class="fs-path"></code></div>
      <div id="fsList" class="fs-list"><div class="loading">Loading…</div></div>
    </div>
    <div class="modal-foot"><button class="btn" data-act="cancel">Cancel</button><button class="btn primary" id="fsUse">Use this folder</button></div>`, { narrow: true });
  const el = m.el;
  let cur = "", parent = null;
  const load = async path => {
    try {
      const r = await api(`/api/fs?path=${encodeURIComponent(path)}`);
      cur = r.path; parent = r.parent;
      $("#fsPath", el).textContent = cur ? `${cur}${r.label ? `   (${r.label})` : ""}` : "This computer";
      const want = (forDrive && forDrive() || "").trim();
      const box = $("#fsFor", el);
      box.hidden = !want;
      if (want) {
        const same = r.disk_drive && r.disk_drive.toLowerCase() === want.toLowerCase();
        box.className = `fs-for ${!cur || !r.disk_drive ? "" : same ? "ok" : "bad"}`;
        box.innerHTML = `Choosing the folder for drive <b>${esc(want)}</b>${(state.mounted || {})[want] ? ` <span class="faint">(connected at ${esc(state.mounted[want])})</span>` : ""}
          ${!cur ? "" : !r.disk_drive ? `<div class="faint">This disk is not marked as any drive yet.</div>`
            : same ? `<div>✓ This disk is marked as ${esc(want)}.</div>`
            : `<div><b>This disk is marked as ${esc(r.disk_drive)}, not ${esc(want)}.</b> Check you are on the right disk.</div>`}`;
      }
      $("#fsUp", el).disabled = parent === null;
      $("#fsUse", el).disabled = !cur;
      $("#fsList", el).innerHTML = r.folders.map(f => `<div class="fs-item" data-p="${esc(f.path)}">📁 ${esc(f.name)}</div>`).join("") || `<div class="faint" style="padding:10px">No sub-folders</div>`;
      $$(".fs-item", el).forEach(it => it.onclick = () => load(it.dataset.p));
    } catch (e) {
      if (path) load(""); else $("#fsList", el).innerHTML = `<div class="faint">${esc(e.message)}</div>`;
    }
  };
  $("#fsUp", el).onclick = () => load(parent || "");
  $("#fsUse", el).onclick = () => { onPick(cur); m.close(); };
  $("[data-act=cancel]", el).onclick = () => m.close();
  load(start || "");
}

/* ---------------------------------------------------------------- server update / restart */

// "3 hours", "2 days" ... for a duration in milliseconds.
function humanSpan(ms) {
  const m = Math.round(ms / 60000);
  if (m < 1) return "less than a minute";
  if (m < 60) return `${m} minute${m === 1 ? "" : "s"}`;
  const h = Math.round(m / 60);
  if (h < 24) return `${h} hour${h === 1 ? "" : "s"}`;
  const d = Math.round(h / 24);
  if (d < 45) return `${d} day${d === 1 ? "" : "s"}`;
  const mo = Math.round(d / 30);
  if (mo < 12) return `${mo} month${mo === 1 ? "" : "s"}`;
  const y = Math.round(d / 365);
  return `${y} year${y === 1 ? "" : "s"}`;
}

// "today, 14:32" / "yesterday, 09:10" / "3 days ago" next to a full date.
function friendlyDate(iso) {
  if (!iso) return "";
  const d = new Date(iso), now = new Date();
  const day = x => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diffDays = Math.round((day(now) - day(d)) / 86400000);
  const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const date = d.toLocaleDateString([], { day: "numeric", month: "long", year: "numeric" });
  if (diffDays === 0) return `today at ${time}`;
  if (diffDays === 1) return `yesterday at ${time}`;
  if (diffDays < 7) return `${date} (${diffDays} days ago)`;
  return date;
}

/* Change log: the running version's changes by day, plus (after a git fetch) what an update would bring. */
function showChangelog(sys) {
  const m = modal(`<div class="modal-body">
      <h2>Change log</h2>
      <p class="faint">Running build ${esc(sys.build ?? sys.commit ?? "?")}. Newest changes first.</p>
      <div id="clPending" class="cl-pending"><span class="faint">Checking GitHub for changes not installed yet…</span></div>
      <div id="clList" class="cl-list"><div class="loading">Loading…</div></div>
    </div>
    <div class="modal-foot"><button class="btn primary" data-act="close">Close</button></div>`);
  m.on("close", m.close);
  const day = iso => new Date(iso).toLocaleDateString([], { weekday: "short", day: "numeric", month: "long", year: "numeric" });
  const list = commits => {
    let html = "", last = "";
    for (const c of commits) {
      const d = day(c.date);
      if (d !== last) { if (last) html += "</ul>"; html += `<div class="cl-day">${esc(d)}</div><ul>`; last = d; }
      html += `<li><span>${esc(c.subject)}</span> <span class="faint" title="git commit ${esc(c.commit)}">${c.build ? `build ${c.build}` : esc(c.commit)}</span></li>`;
    }
    return html + (last ? "</ul>" : "");
  };
  api("/api/system/changelog").then(r => { $("#clList").innerHTML = list(r.commits); })
    .catch(e => { $("#clList").innerHTML = `<p style="color:#ff8b8b">${esc(e.message)}</p>`; });
  api("/api/system/changelog?check=1").then(r => {
    const box = $("#clPending");
    if (!box) return;
    if (r.fetch_error) box.innerHTML = `<span class="faint">Could not check GitHub: ${esc(r.fetch_error)}</span>`;
    else if (!r.pending.length) box.innerHTML = `<span class="faint">✓ This is the latest version: there is nothing new on GitHub.</span>`;
    else box.innerHTML = `<div class="cl-new"><b>${r.pending.length} ${r.pending.length === 1 ? "change" : "changes"} not installed yet</b>
        <span class="faint">· “Update and restart server” brings ${r.pending.length === 1 ? "it" : "them"}</span>${list(r.pending)}</div>`;
  }).catch(e => { const box = $("#clPending"); if (box) box.innerHTML = `<span class="faint">Could not check GitHub: ${esc(e.message)}</span>`; });
}

/* Settings → Backup and export: make a backup (database, or a zip with the posters too) with a progress bar while
   it runs, and list, download or delete the backups in data/backups/ (also the copies Sync from server keeps). */
const BACKUP_KINDS = { database: "Database only", full: "Database + posters", sync: "Database (made before a sync)",
  restore: "Database (made before a restore)" };
async function setupBackups() {
  const panel = $("#backupPanel");
  if (!panel) return;
  let timer = null, busy = false, restoring = false;
  const fmtWhen = iso => new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
  // A full backup's progress: the posters being added fly into an archive box (real poster images, a few per poll);
  // the box hums while the database is copied and closes with a tick when the backup is saved.
  const shown = new Set();
  const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const flyPosters = (names, stage, out) => {
    if (reduced || !stage) return;
    names.filter(n => !shown.has(n)).slice(-5).forEach((n, k) => {
      shown.add(n);
      setTimeout(() => {
        if (!document.body.contains(stage)) return;
        const card = document.createElement("img");
        card.className = `bk-card${out ? " out" : ""}`;
        card.src = vaultUrl(`/posters/${encodeURIComponent(n)}`);
        card.style.setProperty("--tilt", `${(Math.random() * 30 - 15).toFixed(0)}deg`);
        card.style.setProperty("--lift", `${(Math.random() * 26 - 13).toFixed(0)}px`);
        card.onerror = () => card.remove();
        card.addEventListener("animationend", () => card.remove());
        stage.appendChild(card);
      }, k * 140);
    });
  };
  const drawJob = j => {
    const box = $("#bkProgress");
    if (!j) { box.hidden = true; return; }
    const pages = j.total ? ` ${fmtInt(j.done)} of ${fmtInt(j.total)} pages` : "";
    const res = j.result || {};
    const step = j.error ? j.error
      : !j.running ? (j.mode === "restore"
          ? `Restored ${res.restored}: ${fmtInt(res.drives)} drives, ${fmtInt(res.items)} titles${res.posters ? (res.posters.written ? `, ${fmtInt(res.posters.written)} posters put back` : ", posters already in place") : ""}. The catalogue before it is saved as ${res.safety}. Reloading…`
          : `Backup saved: ${res.name} (${fmtBytes(res.size)})`)
      : j.mode === "restore" ? (
          j.phase === "check" ? `Checking ${j.source}…`
          : j.phase === "safety" ? `Backing up the current catalogue first…${pages}`
          : j.phase === "database" ? `Putting the backup in place…${pages}`
          : j.phase === "upgrade" ? "Updating it to this version…"
          : `Putting posters back… ${fmtInt(j.done)} of ${fmtInt(j.total)}`)
      : j.phase === "database" ? `Copying the database…${pages}`
      : j.phase === "check" ? "Checking the copy…"
      : `Adding posters… ${fmtInt(j.done)} of ${fmtInt(j.total)}`;
    const state = j.error ? "err" : !j.running ? "ok" : "";
    const anim = j.posters && !reduced;
    box.hidden = false;
    if (!$(".srv-step", box) || box.dataset.anim !== String(anim)) {
      box.dataset.anim = String(anim);
      box.innerHTML = `${anim ? `<div class="bk-stage"><div class="bk-box"><div class="bk-lid"></div><div class="bk-body">
          <svg viewBox="0 0 24 24" class="bk-tick"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg></div></div></div>` : ""}
        <div class="srv-step"><span></span><b></b></div><div class="bar progress"><i></i></div><div class="bk-actions"></div>`;
    }
    box.className = `srv-progress bk-progress ${state} ${j.running ? `running phase-${j.phase}` : ""}`;
    $(".srv-step span", box).textContent = step;
    $(".srv-step b", box).textContent = j.running ? `${Math.floor(j.percent || 0)}%` : j.error ? "" : "100%";
    $(".bar > i", box).style.width = `${Math.max(2, j.error ? 100 : j.percent || 0).toFixed(1)}%`;
    const acts = $(".bk-actions", box);
    if (j.running && j.stoppable === false) acts.innerHTML = `<span class="faint">Do not close CineVault until this is done.</span>`;
    else if (j.running && !$("#bkStop", acts)) {
      acts.innerHTML = `<button class="btn small" id="bkStop">Stop</button>`;
      const stop = $("#bkStop");
      stop.onclick = async () => { stop.disabled = true; await api("/api/backups/job", { method: "DELETE" }).catch(() => {}); };
    } else if (!j.running) acts.innerHTML = "";
    if (anim && j.running && j.phase === "posters") flyPosters(j.recent || [], $(".bk-stage", box), j.mode === "restore");
    box.classList.toggle("restore", j.mode === "restore");
  };
  const drawList = r => {
    const rows = r.backups;
    $("#bkList").innerHTML = rows.length ? `
      <div class="muted" style="margin-bottom:8px">${rows.length} backup${rows.length === 1 ? "" : "s"}, ${fmtBytes(r.total)} in <code>${esc(r.folder)}</code>.
        The database itself is ${fmtBytes(r.db_size)}.</div>
      <div class="table-wrap"><table class="bk-table"><thead><tr><th>Made</th><th>What</th><th class="num">Size</th><th></th></tr></thead><tbody>
      ${rows.map(b => `<tr><td>${esc(fmtWhen(b.created))}<div class="faint">${esc(b.name)}</div></td>
        <td>${esc(BACKUP_KINDS[b.kind] || b.kind)}</td><td class="num">${fmtBytes(b.size)}</td>
        <td class="num" style="white-space:nowrap"><a class="btn small" href="${esc(vaultUrl(`/api/backups/${encodeURIComponent(b.name)}`))}" download>Download</a>
          <button class="btn small" data-restore="${esc(b.name)}" title="Put this backup back as the catalogue">Restore…</button>
          <button class="btn small danger" data-del="${esc(b.name)}">Delete</button></td></tr>`).join("")}
      </tbody></table></div>` : `<span class="muted">No backups yet. They are saved in <code>${esc(r.folder)}</code>.</span>`;
    $("#bkList").querySelectorAll("[data-restore]").forEach(btn => btn.onclick = async () => {
      const b = rows.find(x => x.name === btn.dataset.restore);
      if (!confirm(`Restore the catalogue to the backup made ${fmtWhen(b.created)}?\n\n` +
        `Everything changed since then (drives, titles, matches, scans, collections, settings) is replaced by the backup.` +
        (b.kind === "full" ? ` Its posters are put back too; posters downloaded since are kept.` : "") +
        `\n\nThe current catalogue is backed up first ("made before a restore"), so you can undo this by restoring that one.`)) return;
      try {
        const r = await api(`/api/backups/${encodeURIComponent(b.name)}/restore`, { method: "POST" });
        restoring = true;
        drawJob(r.job);
        $("#bkProgress").scrollIntoView({ block: "center", behavior: "smooth" });
        setTimeout(refresh, 300);
      } catch (e) { toast(e.message, "err"); }
    });
    $("#bkList").querySelectorAll("[data-restore], [data-del]").forEach(x => x.disabled = busy);
    $("#bkList").querySelectorAll("[data-del]").forEach(btn => btn.onclick = async () => {
      const b = rows.find(x => x.name === btn.dataset.del);
      if (!confirm(`Delete the backup made ${fmtWhen(b.created)}?\n\n${b.name} (${fmtBytes(b.size)}) is deleted for good.`)) return;
      btn.disabled = true;
      try { await api(`/api/backups/${encodeURIComponent(b.name)}`, { method: "DELETE" }); toast("Backup deleted", "ok"); refresh(); }
      catch (e) { toast(e.message, "err"); btn.disabled = false; }
    });
  };
  const refresh = async () => {
    if (!document.body.contains(panel)) { clearTimeout(timer); return; }
    let r;
    try { r = await api("/api/backups"); }
    catch (e) { $("#bkList").innerHTML = `<span class="muted">${esc(e.message)}</span>`; $("#bkStart").disabled = true; return; }
    const j = r.job;
    busy = !!(j && j.running);
    drawList(r);
    $("#bkStart").disabled = !!(j && j.running);
    if (j && (j.running || Date.now() / 1000 - j.started < 600)) drawJob(j);
    clearTimeout(timer);
    if (j && j.running) timer = setTimeout(refresh, 700);
    else if (restoring && j && j.mode === "restore") {
      restoring = false;
      if (!j.error) setTimeout(() => location.reload(), 3500);     // drives, sidebar and counts all changed
    }
  };
  $("#bkStart").onclick = async () => {
    $("#bkStart").disabled = true;
    try {
      const r = await api("/api/backups", { method: "POST", body: { posters: $("#bkPosters").checked } });
      drawJob(r.job);
      setTimeout(refresh, 300);
    } catch (e) { toast(e.message, "err"); $("#bkStart").disabled = false; }
  };
  refresh();
}

async function setupServerPanel() {
  const info = $("#serverInfo"), out = $("#srvOutput"), prog = $("#srvProgress");
  const btns = [$("#srvUpdate"), $("#srvRestart")];
  let sys;
  try { sys = await api("/api/system"); } catch (e) { info.textContent = e.message; return; }
  info.innerHTML = sys.git
    ? `<div class="ver-line"><b>CineVault ${sys.build ? `build ${sys.build}` : esc(sys.commit)}</b>
         <span class="muted">· updated ${esc(friendlyDate(sys.date))}</span></div>
       <div class="ver-sub">Latest change: ${esc(sys.subject)}</div>
       <div class="ver-sub faint">Server running for ${esc(humanSpan(Date.now() - new Date(sys.started)))}
         · Python ${esc(sys.python)} · <span title="git commit on branch ${esc(sys.branch)}">${esc(sys.commit)}</span></div>`
    : `<span class="over-note">Not a git checkout: updating is unavailable.</span> <span class="faint">${esc(sys.error || "")}</span>`;
  $("#srvUpdate").disabled = !sys.git;
  if (!sys.supervised) {
    btns.forEach(b => { b.title = "Start CineVault with “py app.py” so it can restart itself"; });
    $("#srvRestart").disabled = true;
  }
  const enable = () => btns.forEach(b => b.disabled = (b.id === "srvRestart" && !sys.supervised) || (b.id === "srvUpdate" && !sys.git));

  // progress bar + step label + optional "what's new" list and technical details
  const setProgress = (pct, label, cls = "") => {
    prog.hidden = false;
    prog.className = `srv-progress ${cls}`;
    prog.innerHTML = `<div class="srv-step"><span>${esc(label)}</span><b>${Math.round(pct)}%</b></div>
      <div class="bar progress"><i style="width:${Math.max(2, pct).toFixed(1)}%"></i></div>`;
  };
  // "New in this update" list plus every command that ran and its output, updated while it runs.
  const showResult = (r) => {
    const items = (r.changes || []).map(c => `<li>${esc(c)}</li>`).join("");
    if (!items && !r.output) { out.hidden = true; return; }
    const old = $("pre", out), atEnd = !old || old.scrollTop + old.clientHeight >= old.scrollHeight - 8;
    out.hidden = false;
    out.innerHTML = (items ? `<div class="srv-new"><b>New in this update</b><ul>${items}</ul></div>` : "")
      + (r.output ? `<pre class="srv-output">${esc(r.output)}</pre>` : "");
    const pre = $("pre", out);
    if (pre) pre.scrollTop = atEnd ? pre.scrollHeight : old.scrollTop;
  };

  // After a restart: creep the bar from 85% toward 99% until the new server answers, then reload.
  const waitForRestart = () => {
    const t0 = Date.now();
    const poll = async () => {
      const secs = (Date.now() - t0) / 1000;
      setProgress(85 + 14 * (1 - Math.exp(-secs / 6)), "Restarting the server");
      try {
        const now = await api("/api/system");
        if (now.started !== sys.started) {
          setProgress(100, `Done · now running build ${now.build || now.commit || ""}`, "ok");
          toast("Server updated and restarted", "ok");
          setTimeout(() => location.reload(), 1200);
          return;
        }
      } catch (e) { /* still restarting */ }
      if (secs > 90) { setProgress(100, "The server has not come back after 90 seconds. Check the computer it runs on.", "err"); enable(); return; }
      setTimeout(poll, 1000);
    };
    setTimeout(poll, 1500);
  };

  const followUpdate = async () => {
    let r;
    try { r = await api("/api/system/update"); } catch (e) { setTimeout(followUpdate, 1000); return; }
    setProgress(r.percent || 0, r.label || "Updating", r.done && r.ok === false ? "err" : (r.done && !r.restarting ? "ok" : ""));
    showResult(r);
    if (!r.done) { setTimeout(followUpdate, 400); return; }
    if (r.ok === false) { toast("Update failed. See the details below.", "err"); enable(); return; }
    if (!r.updated) { toast("CineVault is up to date", "ok"); enable(); return; }
    if (r.restarting) waitForRestart();
  };

  // A restart stops Organize → Move files: the server answers 409 with the move, and the user decides.
  const moveGuard = async (path, what, verb) => {
    try { return await api(path, { method: "POST" }); }
    catch (e) {
      const m = e.status === 409 && e.data?.move;
      if (!m) throw e;
      const ok = await new Promise(res => {
        const d = modal(`<div class="modal-body">
            <h2>Files are being moved</h2>
            <p>Organize → Move files is copying <b>${esc(m.title || "a title")}</b>${m.percent != null ? ` (${m.percent}% of the job done)` : ""}${m.queued ? `, with ${m.queued} more title${m.queued === 1 ? "" : "s"} waiting` : ""}.</p>
            <p>${esc(what)} stops it. Nothing is lost: the original is only deleted after its copy checks out, and pressing Move files
              again afterwards carries on where the copy stopped. The waiting titles have to be queued again.</p>
            <p class="faint">Best to wait until the move has finished (see the move chip in the top bar).</p></div>
          <div class="modal-foot"><button class="btn" data-act="no">Wait</button>
            <button class="btn danger" data-act="yes">${esc(verb)} anyway</button></div>`,
          { narrow: true, onClose: () => res(false) });
        d.el.classList.add("danger-modal");
        d.on("no", () => d.close());
        d.on("yes", () => { res(true); d.close(); });
      });
      if (!ok) return null;
      return api(path, { method: "POST", body: { force: true } });
    }
  };
  $("#srvUpdate").onclick = async () => {
    btns.forEach(b => b.disabled = true);
    out.hidden = true;
    setProgress(0, "Starting the update");
    try {
      if (!await moveGuard("/api/system/update", "Updating", "Update")) { setProgress(0, "Not updated: files are being moved."); return enable(); }
      followUpdate();
    }
    catch (e) { setProgress(100, e.message, "err"); toast(e.message, "err"); enable(); }
  };
  $("#srvRestart").onclick = async () => {
    if (!confirm("Restart the CineVault server now?")) return;
    btns.forEach(b => b.disabled = true);
    out.hidden = true;
    try {
      if (!await moveGuard("/api/system/restart", "Restarting", "Restart")) return enable();
      waitForRestart();
    }
    catch (e) { setProgress(100, e.message, "err"); toast(e.message, "err"); enable(); }
  };

  $("#srvLog").disabled = !sys.git;
  $("#srvLog").onclick = () => showChangelog(sys);

  // An update already running (page reloaded mid-way): keep following it.
  try { const r = await api("/api/system/update"); if (r.running) { btns.forEach(b => b.disabled = true); followUpdate(); } } catch (e) { /* ignore */ }
}

/* ---------------------------------------------------------------- settings */

let bulkTimer = null;

async function renderSettings() {
  view.innerHTML = `<div class="loading">Loading…</div>`;
  const [settings, stats, bulk] = await Promise.all([api("/api/settings"), api("/api/stats"), api("/api/metadata/bulk")]);
  await loadDrives();
  view.innerHTML = `
    <div class="page-head"><div><h1>Settings</h1></div></div>

    <div class="card-panel lookup">
      <h2>OMDb API key</h2>
      <p>Movie information comes from IMDb through <a href="https://www.omdbapi.com/apikey.aspx" target="_blank" rel="noopener" style="color:var(--accent)">OMDb</a>.
      One lookup returns the plot, cast, poster, IMDb rating, Rotten Tomatoes score and Metascore. A free key allows 1,000 lookups a day; a paid (Patreon) key far more. Six titles are looked up at a time.
      A paid Patreon key raises that to 100,000.</p>
      ${settings.omdb_from_env ? `<p><span class="chip accent">Using the key from the OMDB_API_KEY environment variable</span></p>` : `
      <div class="inline">
        <input type="password" id="apiKey" placeholder="${settings.omdb_api_key_set ? `Saved key ${esc(settings.omdb_api_key_hint)}. Paste a new one to replace it.` : "Paste your OMDb key"}" style="width:340px">
        <button class="btn primary" id="saveKey">Save and test</button>
        ${settings.omdb_api_key_set ? `<span class="chip accent">Key saved</span>` : ""}
      </div>`}
    </div>

    <div class="card-panel lookup">
      <h2>Posters</h2>
      <p>Posters are downloaded with the movie information and saved on this computer. Some of OMDb's poster links point at images IMDb has since replaced.
      For those, CineVault can look the poster up on <a href="https://www.themoviedb.org/settings/api" target="_blank" rel="noopener" style="color:var(--accent)">TMDB</a> by its IMDb ID.
      That needs a free TMDB API key, which is optional. You can also set any poster by hand with <b>Change poster</b> on a title's page.</p>
      ${settings.tmdb_from_env ? `<p><span class="chip accent">Using the key from the TMDB_API_KEY environment variable</span></p>` : `
      <div class="inline" style="margin-bottom:14px">
        <input type="password" id="tmdbKey" placeholder="${settings.tmdb_api_key_set ? `Saved key ${esc(settings.tmdb_api_key_hint)}. Paste a new one to replace it.` : "TMDB API key or read access token"}" style="width:340px">
        <button class="btn" id="saveTmdb">Save and test</button>
        ${settings.tmdb_api_key_set ? `<span class="chip accent">Key saved</span>` : ""}
      </div>`}
      <div class="inline">
        <span class="muted"><b style="color:var(--text)">${fmtInt(stats.missing_posters)}</b> matched titles have no poster saved.</span>
        <button class="btn primary" id="posterStart" ${stats.missing_posters ? "" : "disabled"}>Download missing posters</button>
      </div>
    </div>

    <div class="card-panel">
      <h2>Subtitles</h2>
      <p><b>Find subtitles</b> in a title's window searches <a href="https://www.opensubtitles.com/en/consumers" target="_blank" rel="noopener" style="color:var(--accent)">OpenSubtitles.com</a>
      and saves the one you pick next to the video, with the video's name and <code>.srt</code>. It needs a free API key: create an “API consumer” on that page.
      Searching is free. Downloads have a daily limit: a few without an account, more with a free OpenSubtitles account (user name and password below).</p>
      ${settings.opensubtitles_from_env ? `<p><span class="chip accent">Using the key from the OPENSUBTITLES_API_KEY environment variable</span></p>` : `
      <div class="inline" style="margin-bottom:10px">
        <input type="password" id="osKey" placeholder="${settings.opensubtitles_key_set ? `Saved key ${esc(settings.opensubtitles_key_hint)}. Paste a new one to replace it.` : "OpenSubtitles API key"}" style="width:340px">
        <button class="btn" id="saveOsKey">Save and test</button>
        ${settings.opensubtitles_key_set ? `<span class="chip accent">Key saved</span>` : ""}
      </div>`}
      <div class="inline">
        <input id="osUser" placeholder="OpenSubtitles user name (optional)" value="${esc(settings.opensubtitles_user || "")}" style="width:220px" autocomplete="off">
        <input type="password" id="osPass" placeholder="${settings.opensubtitles_user ? "Password saved. Type to change it." : "Password"}" style="width:200px" autocomplete="new-password">
        <button class="btn" id="saveOsUser">Save and log in</button>
        ${settings.opensubtitles_user ? `<span class="chip accent">Logged in as ${esc(settings.opensubtitles_user)}</span>` : ""}
      </div>
    </div>

    <div class="card-panel lookup">
      <h2>Phone app</h2>
      <p>A simple page for Android phones lists the titles on drives connected now. It plays them in the phone, hands them to VLC (which plays every format),
      or casts them to a Chromecast. On the phone, open <a href="${esc(settings.phone_url)}" style="color:var(--accent)">${esc(settings.phone_url)}</a>
      in Chrome (Tailscale on) and tap Install. Use that address at home too: casting only works from it.</p>
      <p>That secure address comes from Tailscale (tailnet <b>${esc(settings.tailnet)}</b>). Set up once:</p>
      <ol class="muted" style="margin:0 0 8px 18px;padding:0;line-height:1.7">
        <li>Install Tailscale on the server and on the phone, signed in to the same account.</li>
        <li>In the Tailscale admin console, under DNS, turn on MagicDNS and HTTPS certificates.</li>
        <li>On the server, run <code>tailscale serve --bg ${esc(settings.port)}</code> once.</li>
        <li>On the phone, open the address above in Chrome and tap Install.</li>
      </ol>
      <p class="faint">Away from home, videos come over your home internet upload: fine for 720p and 1080p rips, too much for remuxes and 4K.
      The Chromecast gets videos from the server's home address, so CineVault must run with <code>--host 0.0.0.0 --allow-remote</code>.</p>
    </div>

    <div class="card-panel lookup">
      <h2>Fetch movie information</h2>
      <p>Matches each title in the catalogue with IMDb by name and year, then saves the details and poster locally.
      Copies of the same title share one lookup. Music, demo and other non-film items are skipped. You can match those by hand from the title's page.
      Progress is saved as it goes, so you can stop at any time and pick up where you left off.</p>
      <div class="tiles" style="margin-bottom:14px">
        <div class="tile"><div class="k">Matched</div><div class="v" id="stMatched">${fmtInt(stats.matched)}</div></div>
        <div class="tile"><div class="k">Not fetched</div><div class="v" id="stPending">${fmtInt(stats.pending)}</div>
          ${stats.pending ? `<div class="s"><a href="#/library?meta=pending&view=table" style="color:var(--accent)">See which titles</a></div>` : ""}</div>
        <div class="tile"><div class="k">No match found</div><div class="v">${fmtInt(stats.not_found)}</div>
          <div class="s"><a href="#/library?meta=not_found&view=table" style="color:var(--accent)">Review and match by hand</a></div></div>
        <div class="tile"><div class="k">Doubtful matches</div><div class="v">${fmtInt(stats.suspect)}</div>
          <div class="s">${stats.suspect ? `<a href="#/review" style="color:var(--accent)">Review</a> · <a href="#" id="recheck" style="color:var(--accent)">Re-check automatically</a>` : "Few votes, wrong year or not a film"}</div></div>
        <div class="tile"><div class="k">Ignored</div><div class="v">${fmtInt(stats.ignored)}</div>
          ${stats.ignored ? `<div class="s"><a href="#/library?meta=ignored&view=table" style="color:var(--accent)">See which titles</a></div>` : ""}</div>
      </div>
      <div class="inline">
        <select id="bulkDriveSel"><option value="">All drives</option>${state.drives.map(d => `<option>${esc(d.label)}</option>`).join("")}</select>
        <label class="inline muted" title="Titles with no match are tried again by every fetch once a month has passed since the last try. Tick this to try them all now."><input type="checkbox" id="retryNF"> Retry titles with no match now</label>
        <button class="btn primary" id="bulkStart">Start fetching</button>
        <button class="btn" id="bulkStop">Stop</button>
      </div>
      <div id="bulkStatus"></div>
      <div class="imdbr" id="imdbRatings">
        <div><b>IMDb ratings</b> <span class="faint">come from IMDb's own ratings file, published daily
          (OMDb often has none for newer films). Checked every day and after every fetch.</span></div>
        <div class="inline" style="margin-top:6px"><span id="imdbrInfo" class="muted">…</span>
          <button class="btn small" id="imdbrStart">Update IMDb ratings now</button></div>
      </div>
    </div>

    <div class="card-panel" id="backupPanel">
      <h2>Backup and export</h2>
      <p>A backup is a complete copy of the catalogue database: drives, titles, movie information, collections, settings and API keys.
      It is made while CineVault keeps running and checked before it is kept. Without the tick it backs up the database only, which is small and quick
      (posters can be downloaded again); with it, one zip also holds every saved poster image.</p>
      <div class="inline">
        <button class="btn primary" id="bkStart">Back up now</button>
        <label class="inline muted"><input type="checkbox" id="bkPosters"> Include the poster images</label>
        <a class="btn ghost" href="${esc(vaultUrl("/api/export.xlsx"))}" title="The whole catalogue as an Excel file, in the column layout of your HDD sheet">Export to Excel</a>
      </div>
      <div id="bkProgress" class="srv-progress" hidden></div>
      <div id="bkList" style="margin-top:16px"><span class="muted">Loading the backups…</span></div>
    </div>

    <div class="card-panel" id="serverPanel">
      <h2>Server</h2>
      <div id="serverInfo" class="muted">Checking the version…</div>
      <div class="inline" style="margin-top:12px">
        <button class="btn primary" id="srvUpdate">Update and restart server</button>
        <button class="btn" id="srvRestart">Restart server</button>
        <button class="btn ghost" id="srvLog" title="What changed in each version, and what an update would bring">Change log</button>
      </div>
      <p class="faint" style="margin-top:8px">Update downloads the latest version from GitHub, installs any new libraries, and restarts CineVault if anything changed.
        A running movie-info fetch stops on restart; start it again afterwards. Your catalogue is not touched.</p>
      <div id="srvProgress" class="srv-progress" hidden></div>
      <div id="srvOutput" hidden></div>
    </div>`;

  const saveKey = $("#saveKey");
  if (saveKey) saveKey.onclick = async () => {
    const key = $("#apiKey").value.trim();
    if (!key) return toast("Paste a key first", "err");
    saveKey.disabled = true;
    try { await api("/api/settings", { method: "PUT", body: { omdb_api_key: key } }); toast("Key saved and working", "ok"); renderSettings(); }
    catch (e) { toast(e.message, "err"); }
    finally { saveKey.disabled = false; }
  };
  const saveTmdb = $("#saveTmdb");
  if (saveTmdb) saveTmdb.onclick = async () => {
    const key = $("#tmdbKey").value.trim();
    if (!key) return toast("Paste a key first", "err");
    saveTmdb.disabled = true;
    try { await api("/api/settings", { method: "PUT", body: { tmdb_api_key: key } }); toast("TMDB key saved and working", "ok"); renderSettings(); }
    catch (e) { toast(e.message, "err"); }
    finally { saveTmdb.disabled = false; }
  };
  const saveOsKey = $("#saveOsKey");
  if (saveOsKey) saveOsKey.onclick = async () => {
    const key = $("#osKey").value.trim();
    if (!key) return toast("Paste a key first", "err");
    saveOsKey.disabled = true;
    try { await api("/api/settings", { method: "PUT", body: { opensubtitles_api_key: key } }); toast("OpenSubtitles key saved and working", "ok"); renderSettings(); }
    catch (e) { toast(e.message, "err"); }
    finally { saveOsKey.disabled = false; }
  };
  $("#saveOsUser").onclick = async e => {
    const user = $("#osUser").value.trim(), pass = $("#osPass").value;
    if (user && !pass && user !== settings.opensubtitles_user) return toast("Type the password too", "err");
    e.target.disabled = true;
    try {
      await api("/api/settings", { method: "PUT", body: { opensubtitles_user: user, opensubtitles_password: pass } });
      toast(user ? `Logged in to OpenSubtitles as ${user}` : "OpenSubtitles account removed", "ok"); renderSettings();
    } catch (err) { toast(err.message, "err"); }
    finally { e.target.disabled = false; }
  };
  const recheck = $("#recheck");
  if (recheck) recheck.onclick = async e => {
    e.preventDefault();
    if (!confirm(`Match ${stats.suspect} doubtful titles again with stricter rules?

Titles you matched by hand are not touched. This uses up to a few OMDb lookups per title.`)) return;
    try {
      const r = await api("/api/metadata/recheck", { method: "POST" });
      toast(`Re-checking ${r.reset} titles`, "ok");
      pollBulk();
    } catch (err) { toast(err.message, "err"); }
  };
  $("#posterStart").onclick = async () => {
    try {
      const r = await api("/api/posters/missing", { method: "POST" });
      if (!r.started) toast("Another job is running. Wait for it to finish.", "err");
      pollBulk();
    } catch (e) { toast(e.message, "err"); }
  };
  $("#bulkStart").onclick = async () => {
    try {
      await startFetch({ drive: $("#bulkDriveSel").value, retry_not_found: $("#retryNF").checked }, $("#bulkDriveSel").value);
      pollBulk();
    } catch (e) { toast(e.message, "err"); }
  };
  $("#bulkStop").onclick = async () => { await api("/api/metadata/bulk", { method: "DELETE" }); toast("Stopping after the current title"); };
  showBulk(bulk);
  setupServerPanel();
  setupBackups();
  setupImdbRatings();
  if (bulk.running) pollBulk();
}

// Settings → Fetch movie information: IMDb's ratings file (imdbratings.py)
async function setupImdbRatings() {
  const info = $("#imdbrInfo"), btn = $("#imdbrStart");
  if (!info) return;
  const show = r => {
    if (!$("#imdbrInfo")) return;
    btn.disabled = r.running;
    const l = r.last, parts = [];
    if (r.running) parts.push(esc(r.message || "Updating…"));
    else if (r.message) parts.push(`<span class="danger-text">${esc(r.message)}</span>`);
    if (r.modified) parts.push(`IMDb's file of ${esc(new Date(r.modified).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }))}`);
    if (l) parts.push(`last update ${esc(l.at.replace("T", " ").slice(0, 16))}: ${fmtInt(l.filled)} filled, ${fmtInt(l.updated)} refreshed${l.episodes_filled ? `, ${fmtInt(l.episodes_filled)} episodes filled` : ""} · ${fmtInt(l.unrated)} titles IMDb has no rating for`);
    if (!r.running && !r.modified && !l && !r.message) parts.push("Not downloaded yet.");
    info.innerHTML = parts.join(" · ");
  };
  const poll = async () => {
    const r = await api("/api/imdb_ratings").catch(() => null);
    if (!r) return;
    show(r);
    if (r.running && $("#imdbrInfo")) setTimeout(poll, 1500);
  };
  btn.onclick = async () => {
    btn.disabled = true;
    try { show(await api("/api/imdb_ratings", { method: "POST" })); } catch (e) { toast(e.message, "err"); }
    setTimeout(poll, 800);
  };
  poll();
}

function showBulk(b) {
  const el = $("#bulkStatus");
  if (!el) return false;
  if (!b.total && !b.running && !b.message) { el.innerHTML = ""; return false; }
  const pct = b.total ? (b.done / b.total) * 100 : 0;
  el.innerHTML = `<div class="bar progress"><i style="width:${pct.toFixed(1)}%"></i></div>
    <div class="muted">${b.job === "posters" ? "Posters: " : ""}${b.running ? "Running" : "Idle"} · ${fmtInt(b.done)} / ${fmtInt(b.total)} titles · ${fmtInt(b.matched)} ${b.job === "posters" ? "downloaded" : "matched"} · ${fmtInt(b.not_found)} ${b.job === "posters" ? "not found" : "no match"}
    ${b.current ? ` · <span style="color:var(--text)">${esc(b.current)}</span>` : ""}</div>
    ${b.message ? `<div class="faint" style="margin-top:4px">${esc(b.message)}</div>` : ""}`;
  $("#bulkStart").disabled = b.running;
  if ($("#posterStart")) $("#posterStart").disabled = b.running;
  return true;
}

// The movie info / poster fetch in the top bar on every page: progress while it runs, the outcome for a while
// after it ends. Checked every 3 s while a fetch runs, every 15 s otherwise (only while the page is visible).
let jobLast = null, jobTimer = null, jobDoneUntil = 0;
async function watchJobs() {
  clearTimeout(jobTimer);
  const b = document.hidden ? jobLast : await api("/api/metadata/bulk").catch(() => null);
  const chip = $("#jobChip");
  if (b && chip) {
    const posters = b.job === "posters";
    if (jobLast?.running && !b.running) {           // just finished: show the outcome for 20 s, refresh what is shown
      jobDoneUntil = Date.now() + 20000;
      refreshAfterChange();
    }
    const what = posters ? "Posters" : b.job === "jav" ? "JAV info" : "Movie info";
    if (b.running) {
      const pct = b.total ? (b.done / b.total) * 100 : 0;
      chip.hidden = false;
      chip.className = "job-chip running";
      chip.innerHTML = `<a href="#/settings" title="${esc(b.current ? `Now: ${b.current}` : "")}"><span class="job-dot"></span>
          <span>${what} <b>${fmtInt(b.done)}</b> / ${fmtInt(b.total)}</span>
          <span class="job-bar"><i style="width:${Math.max(2, pct).toFixed(1)}%"></i></span>
          <span class="faint">${fmtInt(b.matched)} ${posters ? "got" : "matched"}</span></a>
        <button class="job-stop" title="Stop after the current title" aria-label="Stop">✕</button>`;
      $(".job-stop", chip).onclick = async e => {
        e.target.disabled = true;
        await api("/api/metadata/bulk", { method: "DELETE" }).catch(() => {});
        toast("Stopping after the current title");
      };
    } else if (Date.now() < jobDoneUntil && b.total) {
      chip.hidden = false;
      chip.className = "job-chip done";
      chip.innerHTML = `<a href="#/settings" title="${esc(b.message || "")}"><span>${what}: ${fmtInt(b.matched)} ${posters ? "downloaded" : "matched"}, ${fmtInt(b.not_found)} ${posters ? "not found" : "no match"}</span></a>
        <button class="job-stop" aria-label="Hide">✕</button>`;
      $(".job-stop", chip).onclick = () => { jobDoneUntil = 0; chip.hidden = true; };
    } else chip.hidden = true;
  }
  jobLast = b || jobLast;
  jobTimer = setTimeout(watchJobs, jobLast?.running ? 3000 : Date.now() < jobDoneUntil ? 5000 : 15000);
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) watchJobs(); });

// Organize → Move files: the server copies each title to its new drive, spot-checks the copy by hash, records it there
// and deletes the original for good. Progress in the top bar on every page (#moveChip).
let moveTimer = null, moveLast = null, moveDoneUntil = 0;
async function watchMoves() {
  clearTimeout(moveTimer);
  let s = null;
  // keeps asking while hidden during a move, so the finish sound plays even when another tab is in front
  try { s = document.hidden && !moveLast?.running ? moveLast : await api("/api/organize/move"); } catch { /* another computer: not offered */ }
  const chip = $("#moveChip");
  if (s && chip) {
    if (moveLast?.running && !s.running) {            // just finished
      moveDoneUntil = Date.now() + 30000;
      refreshAfterChange();
      for (const r of s.results.filter(r => r.error)) toast(`${r.name}: ${r.error}`, "err");
      for (const r of s.results.filter(r => r.warning)) toast(`${r.name}: ${r.warning}`, "err");
      if (location.hash.startsWith("#/organize")) renderOrganize();
      if (location.hash.startsWith("#/moves")) renderMoves();
      if (!/^Stopped/.test(s.message || "")) sfxDone(s.results.some(r => r.error || r.warning));
    }
    const all = s.results.length + s.queue.length + (s.current ? 1 : 0);
    if (s.running) {
      const pct = s.total_bytes ? s.done_bytes / s.total_bytes * 100 : 0;
      const left = s.speed ? (s.total_bytes - s.done_bytes) / s.speed : null;
      chip.hidden = false;
      chip.className = "job-chip running move";
      chip.innerHTML = `<a href="#/moves" title="${esc(s.current ? `${s.current.name}: ${s.current.from} → ${s.current.to}` : "")}"><span class="job-dot"></span>
          <span>Moving <b>${Math.min(s.results.length + 1, all)}</b> / ${all}${s.current ? ` · ${esc(s.current.name)}` : ""}</span>
          <span class="job-bar"><i style="width:${Math.max(2, pct).toFixed(1)}%"></i></span>
          <span class="faint">${s.phase === "check" ? "checking · " : ""}${s.speed ? `${fmtBytes(s.speed)}/s` : ""}${left != null ? ` · ${left < 90 ? `${Math.max(1, Math.round(left))} s` : left < 5400 ? `${Math.round(left / 60)} min` : `${(left / 3600).toFixed(1)} h`} left` : ""}</span></a>
        <button class="job-stop" title="Stop: the title being copied keeps its original, and continues next time" aria-label="Stop">✕</button>`;
      $(".job-stop", chip).onclick = async e => {
        e.target.disabled = true;
        await api("/api/organize/move", { method: "DELETE" }).catch(() => {});
        toast("Stopping. The original of the title being copied stays where it is.");
      };
    } else if (Date.now() < moveDoneUntil && s.results.length) {
      const bad = s.results.filter(r => r.error || r.warning);
      chip.hidden = false;
      chip.className = `job-chip ${bad.length ? "move-bad" : "done"}`;
      chip.innerHTML = `<a href="#/moves" title="${esc(bad.map(r => `${r.name}: ${r.error || r.warning}`).join("\n"))}"><span>Move files: ${esc(s.message || "")}</span></a>
        <button class="job-stop" aria-label="Hide">✕</button>`;
      $(".job-stop", chip).onclick = () => { moveDoneUntil = 0; chip.hidden = true; };
    } else chip.hidden = true;
  }
  moveLast = s || moveLast;
  if (s) document.dispatchEvent(new CustomEvent("cv:moves", { detail: s }));     // the Organize page marks what is moving
  moveTimer = setTimeout(watchMoves, moveLast?.running ? 1500 : Date.now() < moveDoneUntil ? 5000 : 60000);
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) watchMoves(); });

// The Move files page (#/moves, opened from the top-bar chip): the title being copied, the waiting ones (each can be
// cancelled) and what has been done in this job. Redrawn every 1.5 s while open.
let movesPageTimer = null;
async function renderMoves() {
  clearTimeout(movesPageTimer);
  view.innerHTML = `
    <a class="back-link" href="#/organize"><svg viewBox="0 0 24 24"><path d="M15 18l-6-6 6-6"/></svg>Organize</a>
    <div class="page-head"><div><h1>Moving files</h1>
      <div class="sub">Titles are moved one at a time: copied to their new drive, spot-checked against the original, recorded there,
        and then the original is deleted for good. Waiting titles can be cancelled; they stay where they are.</div></div></div>
    <div id="mvBody"><div class="loading">Loading…</div></div>`;
  const body = $("#mvBody");
  const left = (bytes, speed) => {
    if (!speed) return "";
    const t = bytes / speed;
    return t < 90 ? `${Math.max(1, Math.round(t))} s` : t < 5400 ? `${Math.round(t / 60)} min` : `${(t / 3600).toFixed(1)} h`;
  };
  const draw = async () => {
    if (!location.hash.startsWith("#/moves") || !body.isConnected) return;
    let s;
    try { s = await api("/api/organize/move"); }
    catch (e) { body.innerHTML = `<div class="empty"><h2>Not available</h2><p>${esc(e.message)}</p></div>`; return; }
    const c = s.current, waiting = s.queue, res = s.results;
    const waitBytes = waiting.reduce((n, q) => n + q.size, 0);
    const row = (q, extra = "") => `<td><b>${esc(q.name)}</b>${q.along?.length ? ` <span class="faint">with ${q.along.length} more season${q.along.length === 1 ? "" : "s"} in its folder</span>` : ""}${extra}</td>
        <td class="drive-cell">${esc(q.from)} → ${esc(q.to)}</td><td class="num">${fmtBytes(q.size)}</td>`;
    body.innerHTML = !s.running && !res.length ? `<div class="empty"><h2>Nothing is being moved</h2>
        <p>Start moving titles with Move files on the <a href="#/organize" style="color:var(--accent)">Organize page</a>.</p></div>` : `
      ${s.running ? `<div class="toolbar rv-tools"><span class="faint">${fmtBytes(s.done_bytes)} of ${fmtBytes(s.total_bytes)} done${s.speed ? ` · ${fmtBytes(s.speed)}/s · ${left(s.total_bytes - s.done_bytes, s.speed)} left in all` : ""}</span>
        <span class="spacer" style="flex:1"></span>
        ${waiting.length ? `<button class="btn small" id="mvDropAll">Cancel all ${waiting.length} waiting</button>` : ""}
        <button class="btn small danger-ghost" id="mvStop">Stop moving</button></div>` : `<div class="org-note" style="margin-bottom:12px">Finished: ${esc(s.message || "")}</div>`}
      ${c ? `<h3 class="mv-h">Now</h3><table class="org-moves mv-plan"><tbody><tr>${row(c, `
          <div class="job-bar mv-bar"><i style="width:${Math.max(2, Math.min(100, (s.current_done || 0) / (c.size || 1) * 100)).toFixed(1)}%"></i></div>
          <div class="faint">${s.phase === "check" ? "Checking the copy" : "Copying"} · ${fmtBytes(Math.min(s.current_done || 0, c.size))} of ${fmtBytes(c.size)}${s.speed && s.phase !== "check" ? ` · ${left(c.size - (s.current_done || 0), s.speed)} left` : ""}</div>`)}
          <td></td></tr></tbody></table>` : ""}
      ${waiting.length ? `<h3 class="mv-h">Waiting <span class="faint">${waiting.length} title${waiting.length === 1 ? "" : "s"} · ${fmtBytes(waitBytes)}</span></h3>
        <table class="org-moves mv-plan"><tbody>${waiting.map((q, i) => `<tr>${row(q, ` <span class="faint">#${i + 1}</span>`)}
          <td><button class="btn small" data-drop="${q.id}" title="Take it out of the queue; its files stay where they are">Cancel</button></td></tr>`).join("")}</tbody></table>` : ""}
      ${res.length ? `<h3 class="mv-h">Done in this job</h3><table class="org-moves mv-plan"><tbody>${res.slice().reverse().map(r => `<tr>
          ${row(r, `<div class="${r.error || r.warning ? "danger-text" : "faint"}">${r.ok ? `✓ Moved${r.path ? ` to <code>${esc(r.path)}</code>` : ""}` : r.stopped ? "Stopped: the original stays; it carries on next time" : ""}${r.error ? esc(r.error) : ""}${r.warning ? ` ${esc(r.warning)}` : ""}</div>`)}
          <td></td></tr>`).join("")}</tbody></table>` : ""}`;
    $$("[data-drop]", body).forEach(b => b.onclick = async () => {
      b.disabled = true;
      try { await api(`/api/organize/move/${b.dataset.drop}`, { method: "DELETE" }); watchMoves(); draw(); }
      catch (e) { toast(e.message, "err"); draw(); }
    });
    const all = $("#mvDropAll");
    if (all) all.onclick = async () => {
      if (!confirm(`Take all ${waiting.length} waiting titles out of the queue? The title being copied now carries on.`)) return;
      all.disabled = true;
      for (const q of waiting) await api(`/api/organize/move/${q.id}`, { method: "DELETE" }).catch(() => {});
      watchMoves(); draw();
    };
    const stop = $("#mvStop");
    if (stop) stop.onclick = async () => {
      if (!confirm("Stop moving? The title being copied keeps its original (the copy carries on next time) and the waiting titles are dropped.")) return;
      stop.disabled = true;
      await api("/api/organize/move", { method: "DELETE" }).catch(() => {});
      toast("Stopping. The original of the title being copied stays where it is.");
      draw();
    };
    clearTimeout(movesPageTimer);
    if (s.running) movesPageTimer = setTimeout(draw, 1500);
  };
  await draw();
}

// Confirm moving these titles' files (checked by the server first), in a pulsing red window.
async function moveFilesDialog(moves, label) {
  const m = modal(`<div class="modal-body"><div class="loading">Checking the folders on both drives…</div></div>`,
    { onClose: () => document.body.classList.remove("sensitive") });
  document.body.classList.add("sensitive");
  m.el.classList.add("danger-modal");
  let r;
  try { r = await api("/api/organize/move", { method: "POST", body: { check: true, moves: moves.map(x => ({ id: x.id, to: x.to, members: x.members })) } }); }
  catch (e) { r = { plans: [], errors: [{ error: e.message }], size: 0 }; }
  const n = r.plans.length;
  m.set(`<div class="modal-body">
      <h2 class="danger-text">Move the files of ${esc(label)}?</h2>
      ${n ? `<table class="org-moves mv-plan"><tbody>${r.plans.map(p => `<tr>
          <td><b>${esc(p.name)}</b>${p.along.length ? ` <span class="faint">with ${p.along.length} more season${p.along.length === 1 ? "" : "s"} in its folder</span>` : ""}
            ${p.resume ? ` <span class="chip">continues an unfinished copy</span>` : ""}
            <div class="mv-path"><code>${esc(p.src_show)}</code><span class="faint"> → </span><code>${esc(p.dst_show)}</code>${p.with_group ? ` <span class="faint">(beside the others there)</span>` : ""}</div></td>
          <td class="drive-cell">${esc(p.from)} → ${esc(p.to)}</td>
          <td class="num">${fmtBytes(p.size)}<div class="faint">${fmtInt(p.files)} file${p.files === 1 ? "" : "s"}</div></td></tr>`).join("")}</tbody></table>` : ""}
      ${r.errors.length ? `<div class="mv-errors"><div class="faint">${n ? "Left out" : "Nothing can be moved"}:</div>
          ${r.errors.map(e => `<div class="danger-text">${esc(e.error)}</div>`).join("")}</div>` : ""}
      ${n ? `<p style="margin-top:12px">Each title is copied into the folder where the rest of its group already is on the new drive (else to the same
          place as on its old drive), and the copy is spot-checked
          against the original: its size, and the hashes of its start, its end and a hundred pieces spread through it (small
          files in full). When it matches, the catalogue records the title on the new drive and
          <b class="danger-text">the original is deleted for good</b> (not to the Recycle Bin).
          ${moves.some(x => x.collection) ? `Titles of a franchise brought together get its name as their collection, unless they have one.` : ""}</p>
        <p class="faint">${fmtBytes(r.size)} to copy, on the server in the background; progress shows at the top of every page.
          Stop at any time: an original is only deleted once its whole copy checked out, and a stopped copy carries on next time.</p>` : ""}
    </div>
    <div class="modal-foot"><button class="btn" data-act="cancel">${n ? "Cancel" : "Close"}</button>
      ${n ? `<button class="btn danger" data-act="go">Move ${n} title${n === 1 ? "" : "s"} and delete the originals</button>` : ""}</div>`);
  m.on("cancel", m.close);
  m.on("go", async b => {
    b.disabled = true;
    b.textContent = "Starting…";
    try {
      const failed = new Set(r.errors.map(e => e.id));
      const s = await api("/api/organize/move", { method: "POST", body: { moves: moves.filter(x => !failed.has(x.id)).map(x => ({ id: x.id, to: x.to, collection: x.collection, members: x.members })) } });
      for (const e of s.errors || []) toast(e.error, "err");
      toast(`Moving ${s.queued} title${s.queued === 1 ? "" : "s"}. Progress shows at the top.`, "ok");
      m.close();
      watchMoves();
    } catch (e) { toast(e.message, "err"); b.disabled = false; b.textContent = "Try again"; }
  });
}

// Start a movie info fetch and say what it is doing; a fetch with nothing to do says so instead of vanishing.
async function startFetch(body, driveLabel) {
  const r = await api("/api/metadata/bulk", { method: "POST", body });
  if (r.started === false) { toast("Another fetch is running. Wait for it to finish.", "err"); return; }
  const where = driveLabel ? ` on ${driveLabel}` : "";
  await new Promise(res => setTimeout(res, 800));
  const b = await api("/api/metadata/bulk").catch(() => null);
  if (b && !b.running && b.message) { toast(b.message, "err"); watchJobs(); return; }
  if (VAULT && b && !b.running && !b.total) { toast(`Nothing to look up${where}: every JAV title has been looked up (titles not found are tried again from the drive page).`, "ok"); return; }
  if (VAULT) { toast(`Looking up ${fmtInt(b?.total || 0)} JAV titles${where} on jav.guru. Progress shows at the top.`, "ok"); watchJobs(); return; }
  if (b && !b.running && !b.total)
    toast(`Nothing to fetch${where}: every title is matched${body.retry_not_found ? "" : `, or was tried in the last month (tick "Retry titles with no match now" to try those again)`}.`, "ok");
  else toast(`Fetching movie info${where}${b?.total ? ` for ${fmtInt(b.total)} titles` : ""}. Progress shows at the top.`, "ok");
  watchJobs();
}

function pollBulk() {
  watchJobs();
  clearInterval(bulkTimer);
  bulkTimer = setInterval(async () => {
    const b = await api("/api/metadata/bulk").catch(() => null);
    if (!b || !showBulk(b) || !b.running) {
      clearInterval(bulkTimer);
      if (b && !b.running && $("#bulkStatus")) { refreshAfterChange(); setTimeout(renderSettings, 400); }
    }
  }, 1500);
}

/* ---------------------------------------------------------------- modal */

function modal(html, { narrow = false, onClose } = {}) {
  const wrap = document.createElement("div");
  wrap.className = "overlay";
  wrap.innerHTML = `<div class="modal ${narrow ? "narrow" : ""}">
    <button class="close" aria-label="Close"><svg viewBox="0 0 24 24"><path d="M6 6l12 12M18 6L6 18"/></svg></button>${html}</div>`;
  $("#modalRoot").appendChild(wrap);
  const el = $(".modal", wrap);
  const handlers = {};
  const close = () => { wrap.remove(); document.removeEventListener("keydown", onKey); onClose && onClose(); };
  const onKey = e => { if (e.key === "Escape" && $("#modalRoot").lastElementChild === wrap) close(); };
  document.addEventListener("keydown", onKey);
  wrap.addEventListener("mousedown", e => { if (e.target === wrap) close(); });
  $(".close", el).onclick = close;
  el.addEventListener("click", e => {
    const b = e.target.closest("[data-act]");
    if (b && handlers[b.dataset.act]) handlers[b.dataset.act](b);
  });
  return { el, close, on: (act, fn) => { handlers[act] = fn; }, set: h => { el.innerHTML = `<button class="close" aria-label="Close"><svg viewBox="0 0 24 24"><path d="M6 6l12 12M18 6L6 18"/></svg></button>${h}`; $(".close", el).onclick = close; } };
}

/* ---------------------------------------------------------------- item detail */

// A title's detail (from /api/items/<id>) in the shape the list views use.
function listShape(it) {
  const meta = it.meta || {};
  return { ...it, imdb_title: meta.title, imdb_rating: meta.imdb_rating, rt_rating: meta.rt_rating,
           genre: meta.genre, director: meta.director, runtime: meta.runtime, metascore: meta.metascore,
           other_copies: (it.copies || []).length };
}

// Redraw a title's tile or table row in the current page after it changed in its window.
function refreshItemInView(it) {
  const els = $$(`[data-id="${it.id}"]`, view);
  let handled = 0;
  for (const el of els) {
    const tmp = document.createElement(el.tagName === "TR" ? "tbody" : "div");
    if (el.classList.contains("card")) tmp.innerHTML = cardHtml(listShape(it));
    else if (el.tagName === "TR" && state.sheetRow && el.closest(".sheet")) tmp.innerHTML = state.sheetRow(listShape(it));
    else continue;
    el.replaceWith(tmp.firstElementChild);
    handled++;
  }
  if (els.length && !handled) route();   // other lists (duplicates, drive tables): just draw the page again
}

let itemModal = null;

async function openItem(id) {
  if (itemModal) itemModal.close();   // opening another copy: close (and apply) the current one first
  $("#modalRoot").innerHTML = "";
  const m = modal(`<div class="loading">Loading…</div>`, {
    onClose: () => { if (itemModal === m) itemModal = null; if (m.changed) refreshItemInView(m.changed); },
  });
  itemModal = m;
  let item;
  try { item = await api(`/api/items/${id}`); }
  catch (e) { m.set(`<div class="modal-body">${esc(e.message)}</div>`); return; }
  renderItem(m, item);
}

// Find subtitles: search OpenSubtitles for one of the title's videos and save the chosen one next to it, then
// compare its length with the video's and offer to remove it when it does not fit.
async function openSubtitleSearch(it, onChange) {
  const m = modal(`<div class="modal-body"><h2>Subtitles for ${esc(it.title)}</h2><p class="muted">Looking for the video files…</p></div>`);
  let langs = { en: "English" };
  try { langs = (await api("/api/settings")).subtitle_langs || langs; } catch { /* keep English */ }
  const st = { lang: "en", video: null, data: null, saved: {}, after: null, checks: {}, previous: it.subtitle };
  const clock = s => { s = Math.round(s); return `${Math.floor(s / 3600)}:${String(Math.floor(s / 60) % 60).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`; };
  const verdictChip = c => ({ ok: `<span class="chip ok">Length fits</span>`, doubt: `<span class="chip">Check it</span>`,
    bad: `<span class="chip warn">Does not fit</span>`, unknown: `<span class="chip">Not checked</span>` })[c.verdict] || "";
  const draw = body => m.set(`<div class="modal-body subs-find">
      <h2>Subtitles for ${esc(it.title)}${it.season ? ` <span class="muted">season ${esc(it.season)}</span>` : ""}</h2>
      ${body}</div>`);
  const changed = item => { if (item) { st.previous = st.previous ?? item.subtitle; onChange && onChange(item); } };
  const search = async () => {
    st.after = null;
    draw(`${controls()}<p class="muted">Searching OpenSubtitles…</p>`);
    try {
      const q = new URLSearchParams({ lang: st.lang });
      if (st.video) q.set("video", st.video);
      st.data = await api(`/api/items/${it.id}/subtitles/search?${q}`);
      st.video = st.data.video;
      show();
    } catch (e) {
      draw(`${st.data ? controls() : ""}<p class="err-text">${esc(e.message)}</p>
        ${/API key/.test(e.message) ? `<p><a href="#/settings" data-act="close" style="color:var(--accent)">Open Settings</a></p>` : ""}`);
      wire();
    }
  };
  const controls = () => {
    const vids = st.data?.videos || [];
    return `<div class="inline subs-ctl">
      <select id="subLang">${Object.entries(langs).map(([k, v]) => `<option value="${k}" ${k === st.lang ? "selected" : ""}>${esc(v)}</option>`).join("")}</select>
      ${vids.length > 1 ? `<select id="subVideo" style="max-width:460px">${vids.map(v => `<option value="${esc(v.file)}" ${v.file === st.video ? "selected" : ""}>${
        (st.saved[v.file] || v.subs.length) ? "✓ " : ""}${esc(v.file)}</option>`).join("")}</select>` : ""}
    </div>`;
  };
  const afterHtml = () => {
    const a = st.after;
    if (!a) return "";
    const next = nextVideo();
    return `<div class="subs-after ${a.check.verdict}">
      <div><b>Saved ${esc(a.file)}.</b> ${verdictChip(a.check)} ${esc(a.check.text)}
        ${a.remaining != null ? `<span class="faint">${a.remaining} downloads left today.</span>` : ""}</div>
      <div class="inline" style="margin-top:8px">
        <button class="btn small ${a.check.verdict === "ok" ? "" : "primary"}" data-act="remove-saved">Remove it${a.replaced ? " (put the old file back)" : ""}</button>
        ${next ? `<button class="btn small ${a.check.verdict === "ok" ? "primary" : ""}" data-act="next-video">Keep, next episode</button>` : ""}
        <span class="faint">${a.check.verdict === "ok" ? "" : "Removing it lets you pick another one from the list."}</span>
      </div></div>`;
  };
  const nextVideo = () => {
    const vids = st.data.videos, at = vids.findIndex(x => x.file === st.data.video);
    const n = vids.slice(at + 1).find(x => !x.subs.length && !st.saved[x.file]);
    return n && n.episode != null ? n : null;
  };
  const show = () => {
    const d = st.data, v = d.videos.find(x => x.file === d.video) || {}, vi = d.video_info || {};
    const rows = d.results.map((r, i) => `<tr>
        <td><div class="subs-rel">${esc(r.release)}</div>
          <div class="faint">${[r.uploader && `by ${esc(r.uploader)}`, r.uploaded, r.fps && `${esc(r.fps)} fps`, r.parts > 1 && `${r.parts} parts (saves part 1)`].filter(Boolean).join(" · ")}</div></td>
        <td>${r.hash_match ? `<span class="chip ok" title="Made for this exact file, so the timing fits">Fits this file</span>` : ""}
          ${r.name_match === "same" ? `<span class="chip ok" title="Same release name as your copy: very likely the same timing">${esc(r.name_note)}</span>` : ""}
          ${r.name_match === "source" ? `<span class="chip" title="Same kind of source as your copy: usually the same timing">${esc(r.name_note)}</span>` : ""}
          ${r.name_match === "differs" ? `<span class="chip warn" title="Another source or cut than your copy: the timing often differs">${esc(r.name_note)}</span>` : ""}
          ${r.fps_differs ? `<span class="chip warn" title="Made for another frame rate: it will drift out of sync">${esc(r.fps)} fps, video ${esc(vi.fps)}</span>` : ""}
          ${r.trusted ? `<span class="chip" title="Uploaded by a trusted OpenSubtitles member">Trusted</span>` : ""}
          ${r.hearing_impaired ? `<span class="chip" title="Includes sound descriptions for the hard of hearing">HI</span>` : ""}
          ${r.machine ? `<span class="chip warn" title="Machine or AI translated">Machine</span>` : ""}</td>
        <td class="num">${fmtInt(r.downloads)}</td>
        <td><button class="btn small primary" data-act="save" data-i="${i}">Save</button></td></tr>`).join("");
    const rel = d.release || {};
    const relText = [rel.source, ...(rel.cuts || []), rel.group && `group ${rel.group}`].filter(Boolean).join(", ");
    const existing = (v.subs || []).map(f => {
      const c = st.checks[f];
      return `<div class="subs-have"><span class="subs-rel">${esc(f)}</span>
        ${c ? `${verdictChip(c)} <span class="faint">${esc(c.text)}</span>` : `<button class="btn small ghost" data-act="check-file" data-f="${esc(f)}">Check length</button>`}
        <button class="btn small ghost danger-text" data-act="remove-file" data-f="${esc(f)}">Remove</button></div>`;
    }).join("");
    draw(`${controls()}
      ${afterHtml()}
      <p class="muted" style="margin:8px 0">Video: <b style="color:var(--text)">${esc(d.video)}</b>${v.size ? ` (${fmtBytes(v.size)}` : ""}${
        vi.duration ? `, ${clock(vi.duration)}` : ""}${vi.fps ? `, ${vi.fps} fps` : ""}${v.size ? ")" : ""}${relText ? `. Release: ${esc(relText)}` : ""}.
        Saves as <b style="color:var(--text)">${esc(d.target)}</b> next to it.</p>
      ${existing ? `<div class="subs-existing"><div class="k">Already next to this video</div>${existing}</div>` : ""}
      ${d.results.length ? `<div class="subs-table"><table class="sheet"><thead><tr><th>Release</th><th></th><th class="num">Downloads</th><th></th></tr></thead>
        <tbody>${rows}</tbody></table></div>
        <p class="faint">Best first: made for this exact file, then the same release name as your copy, then the same source.
          Red marks mean the timing probably differs. After saving, CineVault compares the subtitle's length with the video's.</p>`
      : `<p class="muted">OpenSubtitles has no ${esc(langs[st.lang] || st.lang)} subtitles for this ${isSeriesKind(it.kind) ? "episode" : "title"}${
          it.imdb_id ? "" : ". The title has no IMDb match, so the search went by name; matching it first gives better results"}.</p>`}`);
    wire();
  };
  const wire = () => {
    const l = $("#subLang", m.el), vs = $("#subVideo", m.el);
    if (l) l.onchange = () => { st.lang = l.value; search(); };
    if (vs) vs.onchange = () => { st.video = vs.value; search(); };
  };
  const save = async (b, overwrite = false) => {
    const r = st.data.results[Number(b.dataset.i)];
    b.disabled = true; b.textContent = "Saving…";
    try {
      const res = await api(`/api/items/${it.id}/subtitles/download`, { method: "POST",
        body: { file_id: r.file_id, video: st.data.video, lang: st.lang, overwrite } });
      st.saved[st.data.video] = res.file;
      if (st.previous === undefined) st.previous = res.previous_subtitle;
      const v = st.data.videos.find(x => x.file === st.data.video);
      if (v && !v.subs.includes(res.file)) v.subs.push(res.file);
      st.checks[res.file] = res.check;
      st.after = { ...res, video: st.data.video, lang: st.lang };
      changed(res.item);
      show();
    } catch (e) {
      if (e.status === 409 && confirm(`${e.message}. Replace it?`)) return save(b, true);
      toast(e.message, "err"); b.disabled = false; b.textContent = "Save";
    }
  };
  const removeFile = async (file, video, lang, b) => {
    if (b) b.disabled = true;
    try {
      const res = await api(`/api/items/${it.id}/subtitles/remove`, { method: "POST",
        body: { file, video, lang, previous: st.previous } });
      toast(res.restored ? `Removed; the earlier ${file} is back` : `Removed ${file}`, "ok");
      const v = st.data.videos.find(x => x.file === video);
      if (v && !res.restored) v.subs = v.subs.filter(f => f !== file);
      delete st.checks[file];
      if (!res.restored) delete st.saved[video];
      st.after = null;
      changed(res.item);
      show();
    } catch (e) { toast(e.message, "err"); if (b) b.disabled = false; }
  };
  const langOf = f => { const m2 = f.match(/\.([a-z]{2}(?:-[a-z]{2})?)\.[a-z]+$/i); return m2 && langs[m2[1].toLowerCase()] ? m2[1].toLowerCase() : "en"; };
  m.on("save", b => save(b));
  m.on("remove-saved", b => removeFile(st.after.file, st.after.video, st.after.lang, b));
  m.on("next-video", () => { st.video = nextVideo().file; search(); });
  m.on("check-file", async b => {
    b.disabled = true; b.textContent = "Checking…";
    try { st.checks[b.dataset.f] = await api(`/api/items/${it.id}/subtitles/check`, { method: "POST", body: { video: st.data.video, file: b.dataset.f } }); show(); }
    catch (e) { toast(e.message, "err"); b.disabled = false; b.textContent = "Check length"; }
  });
  m.on("remove-file", b => {
    if (!confirm(`Delete ${b.dataset.f} from the disk?`)) return;
    removeFile(b.dataset.f, st.data.video, langOf(b.dataset.f), b);
  });
  m.on("close", m.close);
  search();
}

function renderItem(m, it) {
  if (m.shown) m.changed = it;
  m.shown = true;
  const meta = it.meta;
  const poster = it.poster;
  const card = { ...it, poster, imdb_title: meta?.title };
  const facts = [];
  const year = meta?.year || it.year;
  if (year) facts.push(esc(year));
  if (meta?.rated && meta.rated !== "Not Rated") facts.push(esc(meta.rated));
  if (meta?.runtime) facts.push(esc(meta.runtime));
  if (meta?.genre) facts.push(esc(meta.genre));
  if (meta?.total_seasons) facts.push(`${esc(meta.total_seasons)} seasons`);
  if (!meta) facts.push(KIND_LABEL[it.kind]);
  const jv = it.jav;
  if (jv?.released && !meta) facts.splice(0, facts.length, esc(jv.released), KIND_LABEL[it.kind]);

  const rt = meta?.rt_rating;
  const ratings = meta ? `<div class="ratings">
      ${meta.imdb_rating != null ? `<a class="rating-box" href="https://www.imdb.com/title/${esc(meta.imdb_id)}/" target="_blank" rel="noopener">
        <span class="logo imdb">IMDb</span><span class="val">${meta.imdb_rating.toFixed(1)}<small>/10</small></span>
        ${meta.imdb_votes ? `<small class="muted">${fmtInt(meta.imdb_votes)} votes</small>` : ""}</a>` : ""}
      ${rt != null ? `<a class="rating-box" href="https://www.rottentomatoes.com/search?search=${encodeURIComponent(meta.title)}" target="_blank" rel="noopener">
        <span class="logo rt">RT</span><span class="val">${rt}%</span><small class="muted">${rt >= 60 ? "Fresh" : "Rotten"}</small></a>` : ""}
      ${meta.metascore != null ? `<div class="rating-box"><span class="logo mc">MC</span><span class="val">${meta.metascore}</span></div>` : ""}
      ${meta.imdb_rating == null && rt == null && meta.metascore == null ? `<span class="muted">No ratings published yet</span>` : ""}
    </div>` : "";

  const spec = (k, v) => v ? `<div><div class="k">${k}</div><div class="v">${v}</div></div>` : "";
  const location = `
    <div class="location">
      <div class="where ${it.drive && (state.mounted || {})[it.drive] ? "on" : ""}" ${it.drive && (state.mounted || {})[it.drive] ? `title="Connected at ${esc(state.mounted[it.drive])}"` : ""}><div class="k">Stored on</div><div class="drive">${esc(it.drive || "—")}</div>
        ${it.drive && (state.mounted || {})[it.drive] ? `<div class="conn">Connected at ${esc(state.mounted[it.drive])}</div>` : ""}
        <div class="inline">
          ${it.drive ? `<a class="btn small ghost" href="#/drive/${encodeURIComponent(it.drive)}" data-act="close">Open drive</a>` : ""}
          <button class="btn small" data-act="move" title="Plan a move to another drive, or record one you have made">Move to another drive…</button>
          ${it.scan_path && it.kind !== "other" ? `<button class="btn small" data-act="find-subs" title="Search OpenSubtitles.com and save a subtitle next to the video">Find subtitles</button>` : ""}
          ${it.scan_path && it.can_open ? `<button class="btn small" data-act="open-folder" title="Open the folder in Explorer, on whichever letter the drive is connected now">Open folder</button>` : ""}
        </div></div>
      <div class="specs">
        ${spec("Collection", it.collection ? `<a href="#/library?collection=${encodeURIComponent(it.collection)}" data-act="close" style="color:var(--accent)">${esc(it.collection)}</a>` : "")}
        ${spec("Quality", esc(it.quality))}
        ${spec("File type", esc(it.container))}
        ${spec("Edition", it.remark ? `<span class="chip ${it.remark.startsWith("3D") ? "three-d" : ""}">${esc(it.remark)}</span>` : "")}
        ${spec("Size", fmtBytes(it.size_bytes, 2))}
        ${spec("Language", it.audio ? `${esc(langName(it.audio))}${langName(it.audio) !== it.audio ? ` <span class="faint">${esc(it.audio)}</span>` : ""}` : "")}
        ${spec("Subtitles", esc(it.subtitle))}
        ${spec("Season", esc(it.season))}
        ${spec("Episodes", esc(it.episodes))}
        ${spec("Kind", KIND_LABEL[it.kind])}
        ${spec("Note", esc(it.note))}
      </div>
    </div>
    ${isSeriesKind(it.kind) && (it.season || it.episodes || it.has_files) ? `<div class="ep-box" id="epBox"><div class="faint">Loading episodes…</div></div>` : ""}
    ${it.scan_path ? `<details class="scan-origin"><summary>Found by folder scan${it.scanned_at ? `, ${esc(friendlyDate(it.scanned_at.replace(" ", "T") + "Z"))}` : ""}</summary>
      <dl>
        <dt>Name on disk</dt><dd>${esc(it.scan_name)}</dd>
        ${it.scan_file && it.scan_file !== it.scan_name ? `<dt>Main video</dt><dd>${esc(it.scan_file)}</dd>` : ""}
        <dt>Full path</dt><dd><span class="scan-path">${esc(it.scan_path)}</span>
          <button class="btn small ghost" data-act="copy-path">Copy</button></dd>
      </dl></details>` : ""}
    ${it.action_plan ? `<div class="action-plan"><b>Action plan:</b> ${esc(it.action_plan)}</div>` : ""}
    ${it.copies.length ? `<div class="copies-list"><h2 style="margin-bottom:6px">Other copies</h2>
      ${it.copies.map(c => `<div class="copy" data-copy="${c.id}"><span class="d">${esc(c.drive ?? "?")}</span>
        <span style="flex:1">${esc(c.title)}</span><span class="muted">${esc(c.quality ?? "")} ${esc(c.container ?? "")} ${esc(c.remark ?? "")}</span>
        <span class="num muted">${fmtBytes(c.size_bytes)}</span></div>`).join("")}</div>` : ""}`;

  const list = a => (a || []).map(esc).join(", ");
  const javBlock = !(VAULT || it.kind === "jav") ? "" : jv ? `
    ${jv.title ? `<p class="plot">${esc(jv.title)}</p>` : ""}
    <dl class="credits">
      ${jv.actresses?.length ? `<dt>Actress</dt><dd>${list(jv.actresses)}</dd>` : ""}
      ${jv.actors?.length ? `<dt>Actor</dt><dd>${list(jv.actors)}</dd>` : ""}
      ${jv.maker?.length ? `<dt>Studio</dt><dd>${list(jv.maker)}</dd>` : ""}
      ${jv.label?.length ? `<dt>Label</dt><dd>${list(jv.label)}</dd>` : ""}
      ${jv.series?.length ? `<dt>Series</dt><dd>${list(jv.series)}</dd>` : ""}
      ${jv.director?.length ? `<dt>Director</dt><dd>${list(jv.director)}</dd>` : ""}
      ${jv.tags?.length ? `<dt>Tags</dt><dd>${list(jv.tags)}</dd>` : ""}
    </dl>` : `
    <div class="meta-missing" style="margin-top:16px">
      <span>${it.meta_status === "not_found" ? "Neither jav.guru nor javmenu has this code." : "Not looked up on jav.guru yet."}</span>
      <span class="inline"><button class="btn small primary" data-act="jav">Look up on jav.guru</button></span>
    </div>`;
  const metaBlock = VAULT || it.kind === "jav" ? javBlock : meta ? `
    ${meta.plot ? `<p class="plot">${esc(meta.plot)}</p>` : ""}
    <dl class="credits">
      ${meta.director ? `<dt>Director</dt><dd>${esc(meta.director)}</dd>` : ""}
      ${meta.writer ? `<dt>Writers</dt><dd>${esc(meta.writer)}</dd>` : ""}
      ${meta.actors ? `<dt>Cast</dt><dd>${esc(meta.actors)}</dd>` : ""}
      ${meta.language ? `<dt>Language</dt><dd>${esc(meta.language)}</dd>` : ""}
      ${meta.country ? `<dt>Country</dt><dd>${esc(meta.country)}</dd>` : ""}
      ${meta.awards ? `<dt>Awards</dt><dd>${esc(meta.awards)}</dd>` : ""}
      ${meta.box_office ? `<dt>Box office</dt><dd>${esc(meta.box_office)}</dd>` : ""}
    </dl>` : `
    <div class="meta-missing lookup" style="margin-top:16px">
      <span>${it.meta_status === "not_found" ? "No IMDb match was found for this title." : it.meta_status === "ignored" ? "Movie info is turned off for this title." : "No movie information yet."}</span>
      <span class="inline">
        <button class="btn small primary" data-act="fetch">Fetch from IMDb</button>
        <button class="btn small" data-act="match">Find match</button>
        ${it.meta_status !== "ignored" ? `<button class="btn small ghost" data-act="ignore">Don't fetch</button>` : ""}
      </span>
    </div>`;

  m.set(`
    <div class="detail-hero">
      ${poster ? `<div class="bg" style="background-image:url('${esc(poster)}')"></div>` : ""}
      <div class="poster-col">
        <div class="poster-edit" data-act="poster" title="Change poster">${posterHtml(card, { tags: false, lazy: false })}<span>Change poster</span></div>
        ${it.scan_path && it.drive && (state.mounted || {})[it.drive] ? `<button class="btn vlc-btn" data-act="vlc" title="${it.can_open ? "Opens VLC on this computer" : "Downloads a playlist that VLC opens; the video streams from CineVault"}">
          <svg viewBox="0 0 24 24"><path d="M12 2l3 7.5H9zM8 12h8l1.5 4.5h-11zM4 18h16l1 3H3z"/></svg>Play in VLC</button>` : ""}
      </div>
      <div class="info">
        <h1>${esc(meta?.title || it.title)}</h1>
        ${meta?.original_title && db_norm(meta.original_title) !== db_norm(meta.title) ? `<div class="aka orig">Original title: <b>${esc(meta.original_title)}</b>${meta.original_language && meta.original_language !== "en" ? ` (${esc(languageOf(meta.original_language))})` : ""}</div>` : ""}
        ${meta && db_norm(meta.title) !== db_norm(it.title) && db_norm(meta.original_title || "") !== db_norm(it.title) ? `<div class="aka">Catalogued as “${esc(it.title)}”</div>` : ""}
        <div class="facts">${facts.map(f => `<span>${f}</span>`).join("")}</div>
        ${it.doubts?.length ? `<div class="doubt-bar">
          <span><b>Doubtful match:</b> ${esc(it.doubts.join(" · "))}. Check it is the right ${isSeriesKind(it.kind) ? "series" : "film"}.</span>
          <span class="inline">
            <button class="btn small primary" data-act="confirm">Match is correct</button>
            <button class="btn small" data-act="match">Wrong movie?</button>
          </span></div>` : ""}
        ${ratings}
        ${meta?.from_tmdb ? `<div class="faint tmdb-note">Details from TMDB: OMDb does not have this title yet (it is new), so there are no IMDb or Rotten Tomatoes ratings. “Refresh ratings” gets them once OMDb has it.</div>` : ""}
        ${metaBlock}
      </div>
    </div>
    <div class="modal-body">${location}</div>
    <div class="modal-foot">
      <button class="btn danger" data-act="delete" style="margin-right:auto">Delete</button>
      ${jv ? `<a class="btn" href="${esc(jv.url)}" target="_blank" rel="noopener noreferrer">Open on ${(jv.url || "").includes("javmenu") ? "javmenu" : "jav.guru"}</a>
        <button class="btn" data-act="jav" title="Look it up again">Look up again</button>` : ""}
      ${meta ? `<a class="btn" href="https://www.imdb.com/title/${esc(meta.imdb_id)}/" target="_blank" rel="noopener">Open on IMDb</a>
        <button class="btn" data-act="refresh" title="Fetch the latest ratings">Refresh ratings</button>
        <button class="btn" data-act="match">Wrong movie?</button>` : ""}
      <button class="btn primary" data-act="edit">Edit</button>
    </div>`);

  $$("[data-copy]", m.el).forEach(el => el.onclick = () => openItem(Number(el.dataset.copy)));
  if ($("#epBox", m.el)) loadEpisodes($("#epBox", m.el), it);

  const busy = async (btn, fn) => {
    if (btn) btn.disabled = true;
    try { await fn(); } catch (e) {
      toast(e.message, "err");
      if (e.data && e.data.item) renderItem(m, e.data.item);
    } finally { if (btn) btn.disabled = false; }
  };
  m.on("close", m.close);
  m.on("fetch", b => busy(b, async () => {
    b.textContent = "Fetching…";
    const fresh = await api(`/api/items/${it.id}/fetch`, { method: "POST" });
    renderItem(m, fresh);
    toast("Movie info saved", "ok");
    refreshAfterChange();
  }));
  m.on("jav", b => busy(b, async () => {
    b.textContent = "Looking up…";
    renderItem(m, await api(`/api/items/${it.id}/jav`, { method: "POST" }));
    toast("JAV info saved", "ok");
    refreshAfterChange();
  }));
  m.on("refresh", b => busy(b, async () => {
    renderItem(m, await api(`/api/items/${it.id}/refresh`, { method: "POST" }));
    toast("Ratings updated", "ok");
  }));
  m.on("ignore", b => busy(b, async () => renderItem(m, await api(`/api/items/${it.id}/meta_status`, { method: "POST", body: { status: "ignored" } }))));
  m.on("match", () => openMatch(it, fresh => renderItem(m, fresh)));
  m.on("find-subs", () => openSubtitleSearch(it, fresh => renderItem(m, fresh)));
  m.on("vlc", b => busy(b, async () => {
    try {
      const r = await api(`/api/items/${it.id}/vlc`, { method: "POST" });
      if (r.playlist) {
        // another computer: save the playlist (videos stream from CineVault); VLC opens .m3u files
        const a = document.createElement("a");
        // the links inside point at the address this page was opened at (behind Tailscale's https the server
        // itself only sees http://127.0.0.1 or an http name nothing answers on)
        a.href = `${r.playlist}&base=${encodeURIComponent(location.origin)}`; a.download = "";
        document.body.appendChild(a); a.click(); a.remove();
        toast("Playlist downloaded: open it to play in VLC", "ok");
      } else toast(r.played > 1 ? `VLC is playing ${r.played} videos` : "Playing in VLC", "ok");
    } catch (e) { toast(e.message, "err"); }
  }));
  m.on("open-folder", b => busy(b, async () => {
    try {
      const r = await api(`/api/items/${it.id}/open`, { method: "POST" });
      toast(`Opened ${r.path}`, "ok");
    } catch (e) { toast(e.message, "err"); }
  }));
  m.on("copy-path", async () => {
    try { await navigator.clipboard.writeText(it.scan_path); toast("Path copied", "ok"); }
    catch { toast("Copying is blocked here; select the path and copy it", "err"); }
  });
  m.on("confirm", b => busy(b, async () => {
    renderItem(m, await api(`/api/items/${it.id}/confirm`, { method: "POST" }));
    toast(`Match confirmed${it.copies.length ? " for every copy" : ""}`, "ok");
    refreshAfterChange();
  }));
  m.on("edit", () => openEdit(it, fresh => renderItem(m, fresh)));
  m.on("move", () => openMoveItem(it, fresh => { renderItem(m, fresh); refreshAfterChange(); }));
  m.on("poster", () => openPoster(it, fresh => renderItem(m, fresh)));
  m.on("delete", async () => {
    if (!confirm(`Delete “${it.title}” on ${it.drive || "no drive"} from the catalogue?\n\nThis removes the catalogue entry only. Nothing on the drive is touched.`)) return;
    try {
      await api(`/api/items/${it.id}`, { method: "DELETE" });
      m.close();
      toast("Deleted", "ok");
      refreshAfterChange();
      route();
    } catch (e) { toast(e.message, "err"); }
  });
}

// A season's episodes in the title window: each file the last scan found (quality from the file's header,
// size, subtitles) next to IMDb's episode title, air date and rating; IMDb episodes with no file are listed as
// missing. The ratings are looked up once (one OMDb request per season) when the season is first opened.
async function loadEpisodes(box, it, fetchNow = false) {
  let v;
  try {
    v = await api(`/api/items/${it.id}/episodes`);
    if (v.can_fetch && (fetchNow || !v.fetched)) {
      box.innerHTML = `<div class="faint">Looking up the episodes on IMDb…</div>`;
      v = await api(`/api/items/${it.id}/episodes/fetch`, { method: "POST" }).catch(e => { toast(e.message, "err"); return v; });
    }
  } catch (e) { box.innerHTML = `<div class="faint">Episodes could not be read: ${esc(e.message)}</div>`; return; }
  if (!box.isConnected) return;
  const rows = v.rows;
  if (!rows.length) {
    box.innerHTML = `<h2>Episodes</h2><div class="faint">No episode list yet.${it.scan_path ? ` Rescan ${esc(it.drive)} to record this season's files.` : ""}</div>`;
    return;
  }
  const files = rows.filter(r => r.file);
  const qmix = Object.entries(v.qualities).sort((a, b) => b[1] - a[1]);
  const best = Math.max(...rows.map(r => r.imdb?.rating ?? -1));
  const showImdb = v.has_imdb || v.can_fetch;
  const subName = s => s === "en" ? "EN" : (Object.entries(LANG_NAMES).find(([, n]) => n === s)?.[0] || s);
  const rating = r => r == null ? "" : `<span class="ep-rate ${r >= 8 ? "hi" : r < 6.5 ? "lo" : ""}">${r.toFixed(1)}</span>${r === best && best > 0 ? ` <span class="ep-best" title="Best rated episode of the season">★</span>` : ""}`;
  const summary = [
    files.length ? `${files.length} file${files.length === 1 ? "" : "s"}` : v.source === "range" ? `Episodes ${esc(it.episodes)}` : "",
    qmix.length > 1 ? `<span class="ep-mixed" title="Not every episode has the same quality">${qmix.map(([q, n]) => `${esc(q)} ×${n}`).join(", ")}</span>` : qmix.length ? esc(qmix[0][0]) : "",
    v.average != null ? `IMDb average ${v.average.toFixed(1)}` : "",
    v.missing ? `<span class="ep-miss">${v.missing} missing</span>` : "",
  ].filter(Boolean).join(" · ");
  box.innerHTML = `
    <div class="ep-head"><h2>Episodes</h2><span class="muted">${summary}</span>
      ${v.can_fetch ? `<button class="btn small ghost lookup" data-ep="fetch" title="Look up this season's episodes on IMDb again${v.fetched ? ` (last ${esc(friendlyDate(v.fetched.fetched_at.replace(" ", "T") + "Z"))})` : ""}">${v.fetched ? "Refresh episode ratings" : "Fetch episode ratings"}</button>` : ""}</div>
    ${v.source === "range" ? `<div class="faint ep-note">Only the episode range is recorded for this season. Rescan ${esc(it.drive)} to record each file with its quality, size and subtitles.</div>` : ""}
    ${v.fetched && !v.fetched.found ? `<div class="faint ep-note">OMDb has no episode list for season ${esc(v.season)} of this series.</div>` : ""}
    <div class="ep-scroll"><table class="ep-table"><thead><tr><th>Ep</th>${showImdb ? `<th>IMDb episode</th><th>Aired</th><th>IMDb</th>` : ""}
      ${v.source === "scan" ? `<th>File</th><th>Quality</th><th>Subs</th><th class="num">Size</th>` : ""}</tr></thead><tbody>
      ${rows.map(r => {
        const f = r.file, i = r.imdb;
        const odd = f?.quality && v.main_quality && f.quality !== v.main_quality;
        const dims = f?.width && f?.height ? `${f.width}×${f.height}` : "";
        return `<tr class="${r.missing ? "missing" : ""}">
          <td class="num">${r.episode ?? "?"}</td>
          ${showImdb ? `<td>${i ? (i.episode_imdb_id ? `<a href="https://www.imdb.com/title/${esc(i.episode_imdb_id)}/" target="_blank" rel="noopener">${esc(i.title || "")}</a>` : esc(i.title || "")) : ""}</td>
          <td class="faint">${esc(i?.released || "")}</td>
          <td>${rating(i?.rating)}</td>` : ""}
          ${v.source === "scan" ? (f ? `
          <td class="ep-file" title="${esc(f.path)}">${esc(f.path.split(/[\\/]/).pop())}</td>
          <td><span class="${odd ? "ep-odd" : ""}" title="${esc(dims ? `${dims}, from the file` : f.quality_from === "name" ? "From the file name" : "")}">${esc(f.quality || "?")}</span></td>
          <td>${f.subs?.length ? esc(f.subs.map(subName).join(", ")) : `<span class="faint">none</span>`}</td>
          <td class="num faint">${fmtBytes(f.size)}</td>` : `<td colspan="4" class="ep-miss">Not on ${esc(it.drive)}</td>`) : ""}
        </tr>`;
      }).join("")}</tbody></table></div>`;
  $("[data-ep=fetch]", box)?.addEventListener("click", e => { e.target.disabled = true; loadEpisodes(box, it, true); });
}

// Move one title to another drive: either write "Move to <drive>" in its action plan (nothing changes on
// disk), or, after the files were moved by hand, record the new drive in the catalogue.
async function openMoveItem(it, onDone) {
  const m = modal(`<div class="modal-body"><div class="loading">Loading drives…</div></div>`, { narrow: true });
  let drives;
  try { drives = await api("/api/drives"); }
  catch (e) { m.set(`<div class="modal-body">${esc(e.message)}</div>`); return; }
  const discMove = drives.find(d => d.label === it.drive)?.media === "disc";
  drives = drives.filter(d => d.label !== it.drive && (d.media === "hdd" || discMove));
  const size = it.size_bytes || 0;
  const planned = (it.action_plan || "").match(/^Move to (.+)$/)?.[1];
  const copyOn = new Set(it.copies.map(c => c.drive));
  const freeOf = d => d.capacity_bytes ? d.capacity_bytes - d.used_bytes : null;
  const rank = d => (d.status === "active" ? 0 : 1);
  drives.sort((a, b) => rank(a) - rank(b));
  const row = d => {
    const free = freeOf(d);
    const fits = free == null || free >= size;
    const notes = [
      d.status !== "active" ? statusChip(d.status) : "",
      copyOn.has(d.label) ? `<span class="chip">has a copy</span>` : "",
      d.label === planned ? `<span class="chip warn">in action plan</span>` : "",
      !fits ? `<span class="chip danger">not enough room</span>` : "",
    ].join(" ");
    return `<label class="move-drive ${fits ? "" : "full"}">
      <input type="radio" name="target" value="${esc(d.label)}" ${d.label === planned ? "checked" : ""}>
      <b>${esc(d.label)}</b>
      <span class="muted">${free == null ? "capacity unknown" : free < 0 ? "over capacity" : `${fmtBytes(free)} free`}</span>
      <span class="spacer" style="flex:1"></span>${notes}</label>`;
  };
  m.set(`
    <div class="modal-body">
      <h2>Move to another drive</h2>
      <p class="muted" style="margin:6px 0 14px">“${esc(it.title)}”${it.year ? ` (${esc(it.year)})` : ""}${it.season ? `, season ${esc(it.season)}` : ""}
        is on <b>${esc(it.drive || "no drive")}</b>${size ? ` and takes ${fmtBytes(size, 2)}` : ""}. Choose where it should go.</p>
      <div class="move-drives">${drives.length ? drives.map(row).join("") : `<div class="muted">There is no other drive.</div>`}</div>
      <div class="hint" style="margin-top:12px">CineVault does not copy files. <b>Add to action plan</b> only writes “Move to …”
        as a reminder; <b>Files are moved</b> changes the drive in the catalogue once you have moved them yourself.</div>
    </div>
    <div class="modal-foot">
      ${planned ? `<button class="btn ghost" data-act="unplan" style="margin-right:auto">Clear action plan</button>` : ""}
      <button class="btn" data-act="cancel">Cancel</button>
      <button class="btn" data-act="plan">Add to action plan</button>
      <button class="btn primary" data-act="moved">Files are moved</button>
    </div>`);
  const target = () => $("input[name=target]:checked", m.el)?.value;
  const save = async (body, msg) => {
    try {
      const fresh = await api(`/api/items/${it.id}`, { method: "PUT", body });
      m.close(); onDone(fresh); toast(msg, "ok"); route();
    } catch (e) { toast(e.message, "err"); }
  };
  m.on("cancel", m.close);
  m.on("unplan", () => save({ action_plan: null }, "Action plan cleared"));
  m.on("plan", () => {
    const t = target();
    if (!t) return toast("Choose a drive first", "err");
    save({ action_plan: `Move to ${t}` }, `Action plan: Move to ${t}`);
  });
  m.on("moved", () => {
    const t = target();
    if (!t) return toast("Choose a drive first", "err");
    const free = freeOf(drives.find(d => d.label === t));
    const warn = free != null && free < size ? `\n\n${t} has only ${fmtBytes(Math.max(free, 0))} free in the catalogue.` : "";
    if (!confirm(`Record that “${it.title}” is now on ${t}?\n\nThis changes the drive in the catalogue from ${it.drive || "no drive"} to ${t} and clears its action plan. Do this after the files are on ${t}.${warn}`)) return;
    save({ drive: t, action_plan: null }, `Now on ${t}`);
  });
}

// Mirror of db.norm on the server, used to decide whether to show "Catalogued as".
function db_norm(s) {
  return String(s || "").normalize("NFKD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/[^\p{L}\p{N}\s]/gu, " ").replace(/\s+/g, " ").trim();
}

function openPoster(it, onDone) {
  const custom = it.poster && (it.poster.includes("/posters/item-") ||
    (it.meta && it.meta.poster_url && !/^https?:\/\/(m\.media-amazon|image\.tmdb)/.test(it.meta.poster_url)));
  const m = modal(`
    <div class="modal-body">
      <h2>Change poster</h2>
      <p class="muted" style="margin:6px 0 16px">${it.meta ? `Applies to every copy of ${esc(it.meta.title)}.` : "Applies to this item only, because it has no IMDb match."}
      The image is saved on this computer.</p>
      <div class="poster-pick">
        <div class="poster-preview">${posterHtml({ ...it, imdb_title: it.meta?.title }, { tags: false, lazy: false })}</div>
        <div style="flex:1;display:flex;flex-direction:column;gap:14px">
          <div class="field"><label>Image link</label>
            <div class="inline" style="flex-wrap:nowrap"><input type="text" id="purl" placeholder="https://…/poster.jpg" style="flex:1">
            <button class="btn" data-act="url">Use link</button></div>
            <div class="hint">Right-click a poster on any website and choose "Copy image address".</div></div>
          <div class="field"><label>Or upload a file</label>
            <input type="file" id="pfile" accept="image/*"></div>
          <div class="drop" id="pdrop">or drop an image here</div>
        </div>
      </div>
    </div>
    <div class="modal-foot">
      ${it.meta ? `<button class="btn" data-act="reset" style="margin-right:auto" title="Delete the saved poster and download the official one again">Download official poster again</button>`
        : custom ? `<button class="btn danger" data-act="reset" style="margin-right:auto">Remove poster</button>` : ""}
      <button class="btn" data-act="cancel">Close</button>
    </div>`, { narrow: true });
  const done = (fresh, msg) => { m.close(); onDone(fresh); toast(msg, "ok"); route(); };
  const upload = async file => {
    if (!file) return;
    if (!file.type.startsWith("image/")) return toast("Choose an image file", "err");
    const fd = new FormData();
    fd.append("file", file);
    try {
      const res = await fetch(`/api/items/${it.id}/poster`, { method: "POST", body: fd, headers: VAULT ? { "X-CineVaultX": VAULT } : {} });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || res.statusText);
      done(data, "Poster saved");
    } catch (e) { toast(e.message, "err"); }
  };
  m.on("cancel", m.close);
  m.on("url", async b => {
    const url = $("#purl", m.el).value.trim();
    if (!url) return toast("Paste an image link first", "err");
    b.disabled = true;
    try { done(await api(`/api/items/${it.id}/poster`, { method: "POST", body: { url } }), "Poster saved"); }
    catch (e) { toast(e.message, "err"); b.disabled = false; }
  });
  m.on("reset", async b => {
    b.disabled = true;
    try {
      const fresh = await api(`/api/items/${it.id}/poster`, { method: "DELETE" });
      done(fresh, fresh.poster && fresh.poster.startsWith("/posters/") ? "Official poster downloaded" : "Poster removed");
    } catch (e) { toast(e.message, "err"); b.disabled = false; }
  });
  $("#pfile", m.el).onchange = e => upload(e.target.files[0]);
  const drop = $("#pdrop", m.el);
  drop.ondragover = e => { e.preventDefault(); drop.classList.add("over"); };
  drop.ondragleave = () => drop.classList.remove("over");
  drop.ondrop = e => { e.preventDefault(); drop.classList.remove("over"); upload(e.dataTransfer.files[0]); };
}

// After a match: if the catalogue's title or year differs from IMDb's, ask whether to take IMDb's.
// Resolves with the (possibly updated) item. Differences in capitals only are not worth asking about.
function offerImdbNames(it) {
  const meta = it.meta || {};
  let imdbTitle = (meta.title || "").trim();
  // one disc of a film split over discs keeps its number ("Arisan - Disc 2")
  const disc = /(?:^|[\s._-])(?:disc|disk|cd|dvd)[\s._-]?(\d{1,2})$/i.exec(it.title || "");
  if (disc && imdbTitle && !/(?:disc|disk|cd)[\s._-]?\d{1,2}$/i.test(imdbTitle)) imdbTitle = `${imdbTitle} - Disc ${Number(disc[1])}`;
  const imdbYear = /^\d{4}$/.test(String(meta.year || "").trim()) ? Number(meta.year) : null;   // not "2008–2013"
  const titleDiff = imdbTitle && imdbTitle.toLowerCase() !== (it.title || "").trim().toLowerCase();
  const yearDiff = imdbYear && imdbYear !== it.year && !isSeriesKind(it.kind);
  if (!titleDiff && !yearDiff) return Promise.resolve(it);
  const same = c => c.title === it.title && c.year === it.year;    // copies named like this one
  const copies = (it.copies || []).filter(same);
  return new Promise(resolve => {
    let settled = false;
    const finish = v => { if (!settled) { settled = true; resolve(v); } };
    const row = (key, label, mine, theirs) => `
      <label class="name-fix">
        <input type="checkbox" data-fix="${key}" checked>
        <span class="nf-label">${label}</span>
        <span class="nf-old">${esc(mine ?? "—")}</span>
        <span class="nf-arrow">→</span>
        <span class="nf-new">${esc(theirs)}</span>
      </label>`;
    const c = modal(`
      <div class="modal-body">
        <h2>Use IMDb's ${titleDiff && yearDiff ? "title and year" : titleDiff ? "title" : "year"}?</h2>
        <p class="muted" style="margin:6px 0 14px">This copy is catalogued differently from its IMDb entry. Tick what to correct.</p>
        ${titleDiff ? row("title", "Title", it.title, imdbTitle) : ""}
        ${yearDiff ? row("year", "Year", it.year, imdbYear) : ""}
        ${copies.length ? `<label class="inline muted" style="margin-top:12px"><input type="checkbox" id="nfCopies" checked>
          Also correct ${copies.length} other cop${copies.length === 1 ? "y" : "ies"} named the same (${esc(copies.map(x => x.drive).join(", "))})</label>` : ""}
      </div>
      <div class="modal-foot">
        <button class="btn" data-act="keep">Keep mine</button>
        <button class="btn primary" data-act="apply">Update</button>
      </div>`, { narrow: true, onClose: () => finish(it) });
    c.on("keep", () => c.close());
    c.on("apply", async b => {
      const body = {};
      if ($('[data-fix="title"]', c.el)?.checked) body.title = imdbTitle;
      if ($('[data-fix="year"]', c.el)?.checked) body.year = imdbYear;
      if (!Object.keys(body).length) { c.close(); return; }
      b.disabled = true;
      try {
        const ids = [...($("#nfCopies", c.el)?.checked ? copies.map(x => x.id) : [])];
        for (const id of ids) await api(`/api/items/${id}`, { method: "PUT", body });
        const updated = await api(`/api/items/${it.id}`, { method: "PUT", body });
        toast(`Updated to IMDb's ${Object.keys(body).join(" and ")}${ids.length ? ` on ${ids.length + 1} copies` : ""}`, "ok");
        finish(updated);
        c.close();
      } catch (e) { toast(e.message, "err"); b.disabled = false; }
    });
  });
}

function openMatch(it, onDone) {
  const m = modal(`
    <div class="modal-body">
      <h2>Find the right movie</h2>
      <p class="muted" style="margin:6px 0 14px">Search IMDb by title, or paste an IMDb ID such as tt0111161.</p>
      <div class="inline">
        <input type="text" id="mq" value="${esc(it.title)}" style="flex:1;min-width:220px">
        <input type="number" id="my" value="${esc(it.year ?? "")}" placeholder="Year" style="width:90px">
        <select id="mt"><option value="">Any type</option><option value="movie">Movie</option><option value="series">Series</option><option value="episode">Episode</option></select>
        <button class="btn primary" data-act="search">Search</button>
      </div>
      <label class="inline muted" style="margin-top:10px"><input type="checkbox" id="mcopies" checked> Also apply to the other copies${isSeriesKind(it.kind) ? " and seasons" : ""} with the same title${isSeriesKind(it.kind) ? "" : " and year"} that are unmatched or share the current match</label>
      <div class="match-results" id="mres"></div>
      ${it.imdb_id ? `<div class="match-none">
        <div><b>Not on IMDb at all?</b> Remove the match: the title keeps its name, drive and details, but loses the
          IMDb poster, plot and ratings, and is not looked up again. You can still add a poster yourself with Change poster.</div>
        <button class="btn" data-act="unmatch">Remove the match</button></div>` : ""}
    </div>`, { narrow: true });
  m.on("unmatch", async b => {
    const name = it.meta?.title || it.imdb_title || "the IMDb entry";
    if (!confirm(`Remove the match with “${name}”?\n\n“${it.title}”${it.year ? ` (${it.year})` : ""} keeps its catalogue details, and its other copies${isSeriesKind(it.kind) ? " and seasons" : ""} with this match lose it too. It will not be looked up again; you can still match it by hand later.`)) return;
    b.disabled = true;
    try {
      const fresh = await api(`/api/items/${it.id}/meta_status`, { method: "POST", body: { status: "ignored", apply_to_copies: true } });
      m.close();
      toast(fresh.unmatched > 1 ? `Match removed from ${fresh.unmatched} copies` : "Match removed", "ok");
      onDone(fresh);
      refreshAfterChange();
    } catch (e) { toast(e.message, "err"); b.disabled = false; }
  });
  const search = async () => {
    const res = $("#mres", m.el);
    res.innerHTML = `<div class="loading">Searching…</div>`;
    try {
      const q = new URLSearchParams({ q: $("#mq", m.el).value, year: $("#my", m.el).value, type: $("#mt", m.el).value, title: it.title });
      const list = await api(`/api/omdb/search?${q}`);
      const paired = list.some(r => r.pair);
      res.innerHTML = (paired ? `<div class="match-pair-note">Neither OMDb nor TMDB knows <b>${esc(list[0].imdb_id)}</b> yet (a new IMDb page).
          TMDB has these titles called “${esc(it.title)}” without an IMDb ID: pick the right one to use its details under ${esc(list[0].imdb_id)}.
          IMDb ratings follow once OMDb has the page (Refresh ratings).</div>` : "")
        + (list.length ? list.map(r => `
        <div class="match-row" data-imdb="${esc(r.imdb_id)}" ${r.tmdb_id ? `data-tmdb="${r.tmdb_id}" data-tmdb-type="${esc(r.tmdb_type)}"` : ""}>
          ${r.poster ? `<img src="${esc(r.poster)}" alt="" onerror="this.onerror=null;this.src='/noposter.jpeg'">` : `<div class="noimg"></div>`}
          <div style="flex:1"><b>${esc(r.title)}</b><div class="muted">${esc(r.year)} · ${esc(r.type)} · ${esc(r.imdb_id)}${r.via ? ` · <span title="Found on TMDB, which also knows original and alternative titles. IMDb may list it under another name.">via ${esc(r.via)}</span>` : ""}</div></div>
          <span class="btn small">Use this</span></div>`).join("")
        : `<div class="empty" style="padding:30px">No results. Try a shorter title, or remove the year.${/^\s*tt\d+\s*$/.test($("#mq", m.el).value) ? " Neither OMDb nor TMDB knows this IMDb ID, and TMDB has nothing called “" + esc(it.title) + "”." : ""}</div>`);
    } catch (e) { res.innerHTML = `<div class="empty" style="padding:30px">${esc(e.message)}</div>`; }
  };
  m.on("search", search);
  $("#mq", m.el).addEventListener("keydown", e => e.key === "Enter" && search());
  $("#mres", m.el).addEventListener("click", async e => {
    const row = e.target.closest("[data-imdb]");
    if (!row) return;
    row.style.opacity = .5;
    try {
      let fresh = await api(`/api/items/${it.id}/match`, { method: "POST", body: { imdb_id: row.dataset.imdb, apply_to_copies: $("#mcopies", m.el).checked,
        tmdb_id: row.dataset.tmdb ? Number(row.dataset.tmdb) : undefined, tmdb_type: row.dataset.tmdbType } });
      m.close();
      toast("Matched", "ok");
      fresh = await offerImdbNames(fresh);
      onDone(fresh);
      refreshAfterChange();
    } catch (err) { toast(err.message, "err"); row.style.opacity = 1; }
  });
  search();
}

async function openEdit(it, onDone) {
  const facets = await loadFacets();
  const isNew = !it;
  it = it || { kind: "movie" };
  const f = (name, label, type = "text", extra = "") =>
    `<div class="field ${extra}"><label>${label}</label><input type="${type}" name="${name}" value="${esc(it[name] ?? "")}" ${name === "drive" ? 'list="dl-drives"' : name === "collection" ? 'list="dl-colls"' : name === "quality" ? 'list="dl-q"' : name === "container" ? 'list="dl-c"' : name === "remark" ? 'list="dl-r"' : ""}></div>`;
  const m = modal(`
    <div class="modal-body">
      <h2 style="margin-bottom:16px">${isNew ? "Add a title" : "Edit title"}</h2>
      <div class="form-grid">
        ${f("title", "Title", "text", "full")}
        ${f("year", "Year", "number")}
        <div class="field"><label>Kind</label><select name="kind">${facets.kinds.map(k => `<option value="${k}" ${k === it.kind ? "selected" : ""}>${KIND_LABEL[k]}</option>`).join("")}</select></div>
        ${f("drive", "Drive")}
        ${f("collection", "Collection")}
        ${f("quality", "Quality")}
        ${f("container", "File type")}
        ${f("remark", "Edition / remark")}
        <div class="field"><label>Size (GB)</label><input type="number" step="0.01" name="size_gb" value="${it.size_bytes ? (it.size_bytes / 1e9).toFixed(2) : ""}"></div>
        ${f("audio", "Audio language")}
        ${f("subtitle", "Subtitles")}
        ${f("season", "Season")}
        ${f("episodes", "Episodes")}
        ${f("note", "Note", "text", "full")}
        ${f("action_plan", "Action plan", "text", "full")}
      </div>
      <datalist id="dl-drives">${facets.drives.map(v => `<option value="${esc(v)}">`).join("")}</datalist>
      <datalist id="dl-colls">${facets.collections.map(v => `<option value="${esc(v)}">`).join("")}</datalist>
      <datalist id="dl-q">${facets.qualities.map(v => `<option value="${esc(v)}">`).join("")}</datalist>
      <datalist id="dl-c">${facets.containers.map(v => `<option value="${esc(v)}">`).join("")}</datalist>
      <datalist id="dl-r">${facets.remarks.map(v => `<option value="${esc(v)}">`).join("")}</datalist>
    </div>
    <div class="modal-foot"><button class="btn" data-act="cancel">Cancel</button><button class="btn primary" data-act="save">${isNew ? "Add" : "Save"}</button></div>`, { narrow: true });
  $("[name=title]", m.el).focus();
  m.on("cancel", m.close);
  m.on("save", async b => {
    const body = {};
    $$("input[name], select[name]", m.el).forEach(i => { body[i.name] = i.value; });
    body.size_bytes = body.size_gb ? Math.round(parseFloat(body.size_gb) * 1e9) : null;
    delete body.size_gb;
    if (!body.title.trim()) return toast("A title is required", "err");
    b.disabled = true;
    try {
      const fresh = isNew ? await api("/api/items", { method: "POST", body }) : await api(`/api/items/${it.id}`, { method: "PUT", body });
      m.close();
      toast(isNew ? "Added" : "Saved", "ok");
      refreshAfterChange();
      if (isNew) { route(); openItem(fresh.id); } else onDone(fresh);
    } catch (e) { toast(e.message, "err"); b.disabled = false; }
  });
}

/* ---------------------------------------------------------------- router */

async function route() {
  const { parts, params } = parseHash();
  const name = parts[0] || "home";
  $$(".nav a").forEach(a => a.classList.toggle("active", a.dataset.route === name || ((name === "drive" || name === "discs") && a.dataset.route === "drives") || ((name === "organize" || name === "moves" || name === "duplicates") && a.dataset.route === "tools")));
  renderSideDrives();
  state.libAvail = false;
  // the renamer changes real folders: a pulsing red frame shows that this page is not just a catalogue view
  document.body.classList.toggle("sensitive", name === "tools" && ["renamer", "foldernames", "sync"].includes(parts[1]));
  try {
    if (name === "home") await renderHome();
    else if (name === "library") await renderLibrary(view, params);
    else if (name === "drives") await renderDrives();
    else if (name === "discs") await renderDiscs();
    else if (name === "drive") await renderDrive(parts[1]);
    else if (name === "duplicates") await renderDuplicates(params);
    else if (name === "organize") await renderOrganize();
    else if (name === "moves") await renderMoves();
    else if (name === "tools") await renderTools(parts, params);
    else if (name === "review") await renderReview();
    else if (name === "scan") await renderScan(params);
    else if (name === "settings") await renderSettings();
    else view.innerHTML = `<div class="empty"><h2>Page not found</h2></div>`;
  } catch (e) {
    view.innerHTML = `<div class="empty"><h2>Something went wrong</h2><p>${esc(e.message)}</p></div>`;
  }
}

const search = $("#globalSearch");
// The search box spins and shows a sliding bar from the first key until the library has the results.
let searchBusyTimer = null;
function searchBusy(on) {
  clearTimeout(searchBusyTimer);
  search.parentElement.classList.toggle("searching", on);
  if (on) searchBusyTimer = setTimeout(() => searchBusy(false), 20000);    // never spin forever
}
search.addEventListener("input", () => searchBusy(true));
search.addEventListener("input", debounce(() => {
  const { parts, params } = parseHash();
  const p = parts[0] === "library" ? new URLSearchParams(params) : new URLSearchParams();
  const q = search.value.trim();
  q ? p.set("q", q) : p.delete("q");
  const hash = `#/library${[...p].length ? `?${p}` : ""}`;
  if (parts[0] === "library") history.replaceState(null, "", hash), route();
  else location.hash = hash;
}, 250));
document.addEventListener("keydown", e => {
  if (e.key === "/" && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) {
    e.preventDefault();
    search.focus();
    search.select();
  }
});
$("#addBtn").onclick = () => openEdit(null);

window.addEventListener("hashchange", route);
loadDrives().then(route);
loadMounted();
watchJobs();
watchMoves();

/* ---------------------------------------------------------------- CineVaultX
   Double-click the logo: a small terminal opens in the corner. The right phrase unlocks CineVaultX, a separate
   catalogue (its own database on the server) in crimson. Double-click its logo, or reload the site, to go back. */

function resetForCatalogue() {
  Object.assign(state, { facets: null, drives: [], settings: null, mounted: {} });
  lastSubCheck = lastRename = lastScan = jobLast = null;
  $("#modalRoot").innerHTML = "";
  search.value = "";
}

function enterVault(token) {
  VAULT = token;
  resetForCatalogue();
  document.body.classList.add("vaultx");
  document.title = "CineVaultX";
  $(".brand img").src = "/logox.jpeg";
  $(".brand img").alt = "CineVaultX";
  $(".brand").title = "CineVaultX home (double-click to go back to CineVault)";
  history.replaceState(null, "", "#/");
  loadDrives().then(route);
  loadMounted();
  watchJobs();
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
// the whole Move files queue is done: a bright rising three-note chime, or two falling notes when some failed
function sfxDone(bad = false) {
  const ac = sfx();
  if (!ac) return;
  const t = ac.currentTime + 0.05, out = ac.createGain();
  out.gain.value = 0.5;
  out.connect(ac.destination);
  const notes = bad ? [587.3, 415.3] : [659.3, 830.6, 987.8];
  notes.forEach((f, i) => {
    sfxTone(ac, out, "sine", f, f, t + i * 0.16, bad ? 0.5 : 0.7, 0.35);
    sfxTone(ac, out, "sine", f * 2, f * 2, t + i * 0.16, 0.3, 0.06);
  });
}
// Browsers allow sound only after the user acted on the page: the first click or key opens the audio, so a move
// that finishes later (started from another page load, or after a reload) can still be heard.
for (const ev of ["pointerdown", "keydown"]) document.addEventListener(ev, () => { if (!SFX_AC) sfx(); }, { once: true, capture: true });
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
  fetch("/api/vault/lock", { method: "POST", headers: { "X-CineVaultX": token } }).catch(() => {});
  if (why) sessionStorage.setItem("cvxNote", why);
  const go = () => location.replace(location.pathname);      // a fresh page: nothing of the vault stays in memory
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

function openVaultPrompt() {
  if ($("#cvxTerm")) return $("#cvxTerm input").focus();
  const box = document.createElement("div");
  box.id = "cvxTerm";
  box.className = "cvx-term";
  box.innerHTML = `<div class="cvx-bar"><span></span><span></span><span></span><b>cmd</b><button aria-label="Close">✕</button></div>
    <div class="cvx-out"></div>
    <label class="cvx-line"><span class="cvx-ps">&gt;</span><input type="text" autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false" data-1p-ignore data-lpignore="true" data-bwignore data-form-type="other" class="masked" aria-label="Command"></label>`;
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
  box.addEventListener("keydown", e => { if (e.key === "Escape") close(); });
  input.addEventListener("keydown", async e => {
    if (e.key !== "Enter") return;
    sfx();                                          // sound is allowed from here on
    const phrase = input.value;
    input.value = "";
    if (!phrase.trim()) return;
    say("> " + "•".repeat(Math.min(phrase.length, 24)), "cvx-echo");
    input.disabled = true;
    try {
      const r = await api("/api/vault/unlock", { method: "POST", body: { phrase } });
      say("I solemnly swear…", "cvx-ok");
      setTimeout(() => { close(); vaultTransition(() => enterVault(r.token)).then(() => toast("Welcome to CineVaultX", "ok")); }, 700);
    } catch (err) {
      say(err.message, "cvx-err");
      input.disabled = false;
      input.focus();
    }
  });
  input.focus();
}

$(".brand").addEventListener("dblclick", e => {
  e.preventDefault();
  getSelection()?.removeAllRanges();
  VAULT ? leaveVault() : openVaultPrompt();
});
if (sessionStorage.getItem("cvxNote")) {
  toast(sessionStorage.getItem("cvxNote"));
  sessionStorage.removeItem("cvxNote");
}
