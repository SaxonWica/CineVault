"""CineVault: a catalogue of the movies, series and shorts on your hard drives.

Run:  python app.py   then open http://127.0.0.1:5000
"""
import contextvars
import hashlib
import hmac
import io
import json
import re
import os
import secrets
import subprocess
import sys
import threading
import time
from datetime import datetime

from flask import Flask, abort, g, jsonify, request, send_file, send_from_directory

import backup
import db
import diskspace
import drivetag
import episodes
import filedelete
import health
import imdbratings
import jav
import metadata
import mover
import wishlist
import organize
import renamer
import subtitles
import subsearch
import sync
import stream
import scanner

app = Flask(__name__, static_folder="static", static_url_path="/static")


# ---------------------------------------------------------------- CineVaultX
# A second catalogue with its own database (data/vault/), posters and drive tags. The page unlocks it with the
# phrase (only its hash is kept here) and then sends the token it gets with every request (X-CineVaultX header,
# or ?x= for links and images); without a valid token every request uses the normal catalogue. Tokens live in
# memory: a restart, Lock, or 8 hours unused locks it again. Online look-ups (OMDb/IMDb, TMDB) are off in it.

VAULT_PHRASE_SHA256 = "6b15c175f3d3c40f0f4ff4e3d44b122820f8677bfc132e5e4ebf2157bf9b5ba0"
VAULT_IDLE = 8 * 3600
VAULT_TOKENS = {}                 # token -> time it expires
VAULT_FAILS = {}                  # remote address -> [times of wrong phrases]
VAULT_LOCK = threading.Lock()
VAULT_READY = set()               # vault databases created / upgraded since start

# Requests that look titles up online: refused in CineVaultX (its titles are not on IMDb). Its own look-up is
# jav.guru (jav.py): /api/metadata/bulk runs that one there, and /api/items/<id>/jav looks one title up.
VAULT_OFFLINE = re.compile(r"^/api/(omdb/|items/\d+/(fetch|match|refresh|episodes/fetch)$|metadata/recheck$|posters/missing$|"
                           r"organize/tmdb$|tools/(rename/tmdb|imdbtitles|foldernames)|items/confirm_bulk$|imdb_ratings$)")


def vault_phrase_ok(phrase):
    said = " ".join((phrase or "").lower().split())
    return hmac.compare_digest(hashlib.sha256(said.encode("utf-8")).hexdigest(), VAULT_PHRASE_SHA256)


def vault_token():
    return request.headers.get("X-CineVaultX") or request.args.get("x") or None


@app.before_request
def choose_catalogue():
    tok = vault_token()
    if not tok:
        return None
    now = time.time()
    with VAULT_LOCK:
        if VAULT_TOKENS.get(tok, 0) < now:
            VAULT_TOKENS.pop(tok, None)
            return jsonify({"error": "CineVaultX is locked. Unlock it again.", "vault_locked": True}), 401
        VAULT_TOKENS[tok] = now + VAULT_IDLE
    g.vault_reset = db.set_vault(True)
    if db.VAULT_DIR not in VAULT_READY:
        db.init_db()
        VAULT_READY.add(db.VAULT_DIR)
    if request.method != "GET" or request.path.startswith(("/api/omdb/", "/api/m/", "/api/tools/imdbtitles",
                                                            "/api/tools/foldernames")):
        if VAULT_OFFLINE.match(request.path):
            return jsonify({"error": "Online look-up (IMDb, TMDB) is off in CineVaultX."}), 403
    return None


@app.teardown_request
def leave_catalogue(_exc):
    reset = g.pop("vault_reset", None)
    if reset is not None:
        db.reset_vault(reset)


@app.post("/api/vault/unlock")
def vault_unlock():
    """{phrase} -> {token}. Five wrong phrases from one address within 10 minutes lock it out for 10 minutes."""
    data = request.get_json(silent=True) or {}
    addr = request.remote_addr or "?"
    now = time.time()
    with VAULT_LOCK:
        fails = [t for t in VAULT_FAILS.get(addr, []) if now - t < 600]
        VAULT_FAILS[addr] = fails
        if len(fails) >= 5:
            return jsonify({"error": "Too many wrong tries. Wait ten minutes."}), 429
    if not vault_phrase_ok(data.get("phrase")):
        with VAULT_LOCK:
            VAULT_FAILS.setdefault(addr, []).append(now)
        time.sleep(0.6)
        return jsonify({"error": "Nothing happens."}), 403
    tok = secrets.token_urlsafe(24)
    with VAULT_LOCK:
        VAULT_FAILS.pop(addr, None)
        for k in [k for k, exp in VAULT_TOKENS.items() if exp < now]:
            VAULT_TOKENS.pop(k)
        VAULT_TOKENS[tok] = now + VAULT_IDLE
    reset = db.set_vault(True)
    try:
        db.init_db()
        VAULT_READY.add(db.VAULT_DIR)
    finally:
        db.reset_vault(reset)
    return jsonify({"token": tok})


@app.post("/api/vault/lock")
def vault_lock():
    with VAULT_LOCK:
        VAULT_TOKENS.pop(vault_token() or "", None)
    return jsonify({"ok": True})

ITEM_FIELDS = ["title", "year", "kind", "quality", "container", "remark", "size_bytes", "audio",
               "subtitle", "collection", "note", "drive", "action_plan", "season", "episodes"]
KINDS = ["movie", "series", "anime", "short", "documentary", "music", "other", "jav"]   # jav: CineVaultX only

SORTS = {
    "title": "i.title COLLATE NOCASE",
    "year": "i.year",
    "size": "i.size_bytes",
    "drive": "i.drive COLLATE NOCASE, i.title COLLATE NOCASE",
    "imdb": "t.imdb_rating",
    "rt": "t.rt_rating",
    "added": "i.id",
    # numbered seasons in order, then Specials / Extras
    "season": "CASE WHEN i.season GLOB '[0-9]*' THEN CAST(i.season AS INTEGER) ELSE 9999 END, i.season, "
              "CAST(i.episodes AS INTEGER), i.drive",
    # extra columns sortable from the table view
    "kind": "i.kind, i.title COLLATE NOCASE",
    "quality": "i.quality, i.title COLLATE NOCASE",
    "container": "i.container COLLATE NOCASE, i.title COLLATE NOCASE",
    "remark": "i.remark COLLATE NOCASE, i.title COLLATE NOCASE",
    "subtitle": "i.subtitle COLLATE NOCASE, i.title COLLATE NOCASE",
    "audio": "i.audio COLLATE NOCASE, i.title COLLATE NOCASE",
    "collection": "i.collection COLLATE NOCASE, i.title COLLATE NOCASE",
    "action_plan": "i.action_plan COLLATE NOCASE, i.title COLLATE NOCASE",
}

# Columns returned in list views.
LIST_COLS = """
    i.id, i.title, i.year, i.kind, i.quality, i.container, i.remark, i.size_bytes, i.audio,
    i.subtitle, i.collection, i.note, i.drive, i.action_plan, i.season, i.episodes,
    i.imdb_id, i.meta_status, i.poster_file,
    t.title AS imdb_title, t.genre, t.imdb_rating, t.rt_rating, t.metascore, t.runtime,
    t.poster_url, t.poster_local, t.director,
    i.match_source, t.imdb_votes, t.type AS imdb_type, t.year AS imdb_year, t.original_title
"""


def rows(cur):
    return [dict(r) for r in cur]


def poster_src(d):
    x = f"?x={vault_token()}" if db.in_vault() else ""     # an <img> cannot send the header
    if d.get("poster_file"):
        return f"/posters/{d['poster_file']}{x}"
    if d.get("poster_local") and d.get("imdb_id"):
        return f"/posters/{d['imdb_id']}.jpg{x}"
    return d.get("poster_url")


def shape_item(d):
    d["doubts"] = metadata.doubt_reasons(d.get("meta_status"), d.pop("match_source", None), d.get("year"),
                                         d.pop("imdb_votes", None), d.pop("imdb_type", None), d.pop("imdb_year", None))
    d["poster"] = poster_src(d)
    d.pop("poster_url", None)
    d.pop("poster_local", None)
    d.pop("poster_file", None)
    return d


# ---------------------------------------------------------------- pages


@app.route("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.route("/logo.jpeg")
def logo():
    # logo.jpeg sits in the project folder, so it can be swapped without touching the code.
    return send_from_directory(db.BASE_DIR, "logo.jpeg", max_age=60 * 60)


@app.route("/logox.jpeg")
def logo_x():
    return send_from_directory(db.BASE_DIR, "logox.jpeg", max_age=60 * 60)


@app.route("/noposter.jpeg")
def no_poster():
    # Shown for titles without a poster; like the logo, it can be swapped in the project folder.
    return send_from_directory(db.BASE_DIR, "noposter.jpeg", max_age=24 * 60 * 60)


@app.route("/posters/<path:name>")
def poster(name):
    return send_from_directory(db.poster_dir(), name, max_age=0)


# ---------------------------------------------------------------- stats & facets


@app.get("/api/stats")
def stats():
    with db.connect() as conn:
        totals = dict(conn.execute(
            "SELECT COUNT(*) AS items, COALESCE(SUM(size_bytes),0) AS bytes, "
            "COUNT(DISTINCT drive) AS drives, "
            "SUM(meta_status='matched') AS matched, SUM(meta_status='pending') AS pending, "
            "SUM(meta_status='not_found') AS not_found, SUM(meta_status='ignored') AS ignored "
            "FROM items").fetchone())
        totals["by_kind"] = rows(conn.execute(
            "SELECT kind, COUNT(*) AS n FROM items GROUP BY kind ORDER BY n DESC"))
        totals["by_quality"] = rows(conn.execute(
            "SELECT COALESCE(quality,'?') AS quality, COUNT(*) AS n FROM items GROUP BY quality ORDER BY n DESC"))
        totals["top_rated"] = [shape_item(d) for d in rows(conn.execute(
            f"SELECT {LIST_COLS} FROM items i JOIN titles t ON t.imdb_id = i.imdb_id "
            "WHERE t.imdb_rating IS NOT NULL AND t.imdb_votes > 25000 "
            "GROUP BY i.imdb_id ORDER BY t.imdb_rating DESC LIMIT 20"))]
        totals["recent"] = [shape_item(d) for d in rows(conn.execute(
            f"SELECT {LIST_COLS} FROM items i LEFT JOIN titles t ON t.imdb_id = i.imdb_id "
            "ORDER BY i.id DESC LIMIT 20"))]
        totals["missing_posters"] = len(metadata.missing_posters(conn))
        totals["suspect"] = conn.execute(
            "SELECT COUNT(*) FROM items i JOIN titles t ON t.imdb_id = i.imdb_id WHERE "
            + metadata.suspicious_sql()).fetchone()[0]
        totals["action_plans"] = conn.execute(
            "SELECT COUNT(*) FROM items WHERE action_plan IS NOT NULL").fetchone()[0]
    return jsonify(totals)


@app.get("/api/facets")
def facets():
    with db.connect() as conn:
        def distinct(col):
            return [r[0] for r in conn.execute(
                f"SELECT DISTINCT {col} FROM items WHERE {col} IS NOT NULL ORDER BY {col} COLLATE NOCASE")]
        genres = set()
        for (g,) in conn.execute(
                "SELECT DISTINCT t.genre FROM titles t JOIN items i ON i.imdb_id = t.imdb_id WHERE t.genre IS NOT NULL"):
            genres.update(x.strip() for x in g.split(",") if x.strip())
        return jsonify({
            "drives": [r[0] for r in conn.execute("SELECT label FROM drives ORDER BY label")],
            "kinds": KINDS if db.in_vault() else [k for k in KINDS if k != "jav"],
            "qualities": distinct("quality"),
            "containers": distinct("container"),
            "remarks": distinct("remark"),
            "collections": distinct("collection"),
            "subtitles": distinct("subtitle"),
            "audios": distinct("audio"),
            "genres": sorted(genres),
        })


# ---------------------------------------------------------------- drives


def drive_rows(conn, label=None):
    sql = (
        "SELECT d.label, d.capacity_bytes, d.notes, d.brand, d.model, d.serial, d.purchased, "
        "d.status, d.location, d.media, COUNT(i.id) AS items, "
        "COALESCE(SUM(i.size_bytes),0) AS used_bytes, "
        "SUM(i.kind='movie') AS movies, SUM(i.kind='series') AS series, SUM(i.kind='anime') AS anime, SUM(i.kind='short') AS shorts, "
        "SUM(i.kind='documentary') AS documentaries, SUM(i.kind IN ('music','other')) AS others, "
        "SUM(i.action_plan IS NOT NULL) AS action_plans, "
        "COUNT(DISTINCT i.collection) AS collections "
        "FROM drives d LEFT JOIN items i ON i.drive = d.label "
    )
    params = []
    if label:
        sql += "WHERE d.label = ? "
        params.append(label)
    sql += "GROUP BY d.label"
    out = rows(conn.execute(sql, params))
    # Natural order: hard drives 1.5TB-A, 2TB-A ... 4TB-F, then discs S001, S002 ...
    out.sort(key=lambda d: (d["media"] == "disc", db.capacity_from_label(d["label"]) or 0, d["label"]))
    return out


@app.get("/api/drives")
def list_drives():
    with db.connect() as conn:
        out = drive_rows(conn)
        # Discs hold a few items each: include them, so a disc tile can say what is on it.
        contents = {}
        for r in conn.execute(
                "SELECT i.id, i.drive, i.title, i.season, i.episodes FROM items i JOIN drives d ON d.label = i.drive "
                "WHERE d.media = 'disc' ORDER BY i.title COLLATE NOCASE, CAST(i.season AS INTEGER), i.id"):
            contents.setdefault(r["drive"], []).append(
                {"id": r["id"], "title": r["title"], "season": r["season"], "episodes": r["episodes"]})
        for d in out:
            if d["media"] == "disc":
                d["contents"] = contents.get(d["label"], [])
        return jsonify(out)


@app.get("/api/drives/<label>")
def get_drive(label):
    with db.connect() as conn:
        found = drive_rows(conn, label)
        if not found:
            abort(404)
        d = found[0]
        d["by_collection"] = rows(conn.execute(
            "SELECT collection, COUNT(*) AS n, SUM(size_bytes) AS bytes FROM items "
            "WHERE drive = ? AND collection IS NOT NULL GROUP BY collection ORDER BY collection COLLATE NOCASE",
            (label,)))
        d["by_quality"] = rows(conn.execute(
            "SELECT COALESCE(quality,'?') AS quality, COUNT(*) AS n FROM items WHERE drive = ? "
            "GROUP BY quality ORDER BY n DESC", (label,)))
        return jsonify(d)


@app.get("/api/drives/mounted")
def mounted_drives():
    """Drives connected to the computer running CineVault now: {label: root}."""
    with db.connect() as conn:
        drives = [dict(r) for r in conn.execute(
            "SELECT label, disk_id, last_root FROM drives WHERE media = 'hdd'")]
    return jsonify(drivetag.mounted_drives(drives))


@app.get("/api/drives/<path:label>/last_scan")
def drive_last_scan(label):
    """The folder the last scan of this drive read, on the letter or share the drive has now: {path, recorded,
    mounted, root, scan_folder, scan_path}. path is the recorded one when the drive is not connected (or was never
    scanned: null); root is the drive's root now, or null when it is not connected; scan_path is what Scan drive reads:
    the drive's scan_folder below the root, else the whole drive."""
    with db.connect() as conn:
        d = conn.execute("SELECT label, disk_id, last_root, last_scan_path, scan_folder FROM drives WHERE label = ?",
                         (label,)).fetchone()
        if not d:
            abort(404, f"Unknown drive {label}")
        sample = d["last_scan_path"] or (conn.execute(
            "SELECT scan_path FROM items WHERE drive = ? AND scan_path IS NOT NULL AND scan_path != '' "
            "ORDER BY scanned_at DESC LIMIT 1", (label,)).fetchone() or {"scan_path": None})["scan_path"]
    recorded = d["last_scan_path"]
    root, _ = drivetag.root_now(label, d["disk_id"], d["last_root"], sample)
    folder = (d["scan_folder"] or "").strip("\\/")
    out = {"root": root, "mounted": bool(root), "scan_folder": folder or None,
           "scan_path": (os.path.join(root, folder) if folder else root) if root else None}
    if not recorded:
        return jsonify({**out, "path": None, "recorded": None})
    if not root:
        return jsonify({**out, "path": recorded, "recorded": recorded})
    return jsonify({**out, "path": os.path.join(root, drivetag.rel_to_root(recorded)), "recorded": recorded})


@app.post("/api/drives/<path:label>/scan_folder")
def drive_scan_folder(label):
    """{folder}: Scan drive reads only this folder of the drive from now on (a path on the drive as it is mounted
    now, or below its root); empty: the whole drive again."""
    data = request.get_json(force=True) or {}
    folder = str(data.get("folder") or "").strip()
    with db.connect() as conn:
        d = conn.execute("SELECT disk_id, last_root, last_scan_path FROM drives WHERE label = ?", (label,)).fetchone()
        if not d:
            abort(404, f"Unknown drive {label}")
        rel = ""
        if folder:
            root, _ = drivetag.root_now(label, d["disk_id"], d["last_root"], d["last_scan_path"])
            if root and os.path.normcase(folder).startswith(os.path.normcase(root.rstrip("\\/"))):
                rel = folder[len(root.rstrip("\\/")):]
            elif os.path.isabs(folder) or folder.startswith("\\\\"):
                abort(400, f"{folder} is not on {label}" + (f" (it is at {root})" if root else " (it is not connected)") + ".")
            else:
                rel = folder
            rel = rel.strip("\\/")
            if root and rel and not os.path.isdir(os.path.join(root, rel)):
                abort(400, f"There is no folder {rel} on {label}.")
        conn.execute("UPDATE drives SET scan_folder = ? WHERE label = ?", (rel or None, label))
        conn.commit()
    return jsonify({"scan_folder": rel or None})


@app.get("/api/drives/<path:label>/health")
def drive_health(label):
    """The last disk health check of this drive (health.check), or null if it was never checked."""
    with db.connect() as conn:
        d = conn.execute("SELECT health FROM drives WHERE label = ?", (label,)).fetchone()
    if not d:
        abort(404, f"Unknown drive {label}")
    return jsonify(health.relevel(json.loads(d["health"])) if d["health"] else None)


@app.get("/api/drives/<path:label>/space")
def drive_space(label):
    """Where the drive's space goes: the disk's own numbers, the catalogued titles, and everything else on it."""
    local_only()
    with db.connect() as conn:
        try:
            return jsonify(diskspace.check(conn, label))
        except ValueError as e:
            abort(400, str(e))


@app.post("/api/drives/<path:label>/recycle_bin")
def drive_empty_recycle_bin(label):
    """Empty the drive's $RECYCLE.BIN for good (every account's part)."""
    local_only("Emptying a Recycle Bin")
    with db.connect() as conn:
        try:
            return jsonify(diskspace.empty_recycle_bin(conn, label))
        except (ValueError, OSError) as e:
            abort(400, str(e))


@app.get("/api/tools/health")
def all_drive_health():
    """Extra tools → Drive Health Check: every hard drive with its last health check (the page checks the
    connected ones again, one at a time, with POST /api/drives/<label>/health)."""
    with db.connect() as conn:
        out = [{"label": r["label"], "status": r["status"], "brand": r["brand"], "model": r["model"],
                "capacity_bytes": r["capacity_bytes"], "purchased": r["purchased"], "health_at": r["health_at"],
                "health": health.relevel(json.loads(r["health"])) if r["health"] else None}
               for r in conn.execute("SELECT label, status, brand, model, capacity_bytes, purchased, health, health_at "
                                     "FROM drives WHERE media = 'hdd' ORDER BY label COLLATE NOCASE")]
    return jsonify({"drives": out})


@app.post("/api/drives/<path:label>/health")
def check_drive_health(label):
    """Read the health of the disk holding this drive now (Windows storage API, plus SMART when smartctl is
    installed) and keep it. A drive that is not connected answers with its last check and connected: false."""
    with db.connect() as conn:
        d = conn.execute("SELECT label, disk_id, last_root, last_scan_path, health, media FROM drives WHERE label = ?",
                         (label,)).fetchone()
        if not d:
            abort(404, f"Unknown drive {label}")
        smartctl_path = db.get_setting(conn, "smartctl_path")
    previous = json.loads(d["health"]) if d["health"] else None
    root, _ = drivetag.root_now(label, d["disk_id"], d["last_root"], d["last_scan_path"])
    if not root:
        return jsonify({"connected": False, "last": health.relevel(previous)})
    result = health.check(root, smartctl_path, previous)
    filled = {}
    if result.get("windows") or result.get("smart"):      # keep checks that reached the disk
        with db.connect() as conn:
            conn.execute("UPDATE drives SET health = ?, health_at = ? WHERE label = ?",
                         (json.dumps(result), result["checked_at"], label))
            # Brand, model, serial and purchase date from the disk, only where the drive has none yet.
            have = conn.execute("SELECT brand, model, serial, purchased FROM drives WHERE label = ?", (label,)).fetchone()
            for field, value in health.disk_facts(result).items():
                if not (have[field] or "").strip():
                    conn.execute(f"UPDATE drives SET {field} = ? WHERE label = ?", (value, label))
                    filled[field] = value
    with db.connect() as conn:      # what the drive has now, so an Edit window opened before shows it (and Save keeps it)
        now = conn.execute("SELECT brand, model, serial, purchased FROM drives WHERE label = ?", (label,)).fetchone()
    return jsonify({"connected": True, "result": result, "last": previous, "filled": filled,
                    "drive": dict(now) if now else {}})


@app.post("/api/drives")
def create_drive():
    data = request.get_json(force=True)
    label = (data.get("label") or "").strip()
    if not label:
        abort(400, "label is required")
    with db.connect() as conn:
        db.ensure_drive(conn, label)
        _update_drive(conn, label, data)
        return jsonify(drive_rows(conn, label)[0]), 201


@app.put("/api/drives/<label>")
def update_drive(label):
    data = request.get_json(force=True)
    with db.connect() as conn:
        if not conn.execute("SELECT 1 FROM drives WHERE label = ?", (label,)).fetchone():
            abort(404)
        _update_drive(conn, label, data)
        new_label = (data.get("new_label") or "").strip()
        if new_label and new_label != label:
            if conn.execute("SELECT 1 FROM drives WHERE label = ?", (new_label,)).fetchone():
                abort(409, f"A drive named {new_label} already exists")
            conn.execute("UPDATE drives SET label = ? WHERE label = ?", (new_label, label))
            conn.execute("UPDATE items SET drive = ? WHERE drive = ?", (new_label, label))
            conn.execute("UPDATE items SET action_plan = ? WHERE action_plan = ?",
                         (f"Move to {new_label}", f"Move to {label}"))
            label = new_label
        return jsonify(drive_rows(conn, label)[0])


def _update_drive(conn, label, data):
    if "capacity_bytes" in data:
        cap = data["capacity_bytes"]
        try:
            cap = int(float(cap)) if cap not in (None, "") else None
        except (TypeError, ValueError):
            abort(400, "capacity_bytes must be a number")
        conn.execute("UPDATE drives SET capacity_bytes = ? WHERE label = ?", (cap, label))
    for field in db.DRIVE_TEXT_FIELDS:
        if field in data:
            v = (str(data[field]).strip() if data[field] is not None else "") or None
            conn.execute(f"UPDATE drives SET {field} = ? WHERE label = ?", (v, label))
    if "status" in data:
        if data["status"] not in db.DRIVE_STATUSES:
            abort(400, f"status must be one of {', '.join(db.DRIVE_STATUSES)}")
        conn.execute("UPDATE drives SET status = ? WHERE label = ?", (data["status"], label))
    if "media" in data:
        if data["media"] not in db.DRIVE_MEDIA:
            abort(400, f"media must be one of {', '.join(db.DRIVE_MEDIA)}")
        conn.execute("UPDATE drives SET media = ? WHERE label = ?", (data["media"], label))


def _move_contents(conn, source, target):
    """Move every item from one drive to another. Returns the number moved."""
    target = (target or "").strip()
    if not target:
        abort(400, "target drive is required")
    if target == source:
        abort(400, "Choose a different drive to move to")
    db.ensure_drive(conn, target)
    cur = conn.execute(
        "UPDATE items SET drive = ?, updated_at = datetime('now'), "
        "action_plan = CASE WHEN action_plan = 'Move to ' || ? THEN NULL ELSE action_plan END "
        "WHERE drive = ?", (target, target, source))
    return cur.rowcount


@app.post("/api/drives/<label>/move")
def move_drive_contents(label):
    """Move everything on a drive to another one, e.g. after copying an old drive to a new one."""
    data = request.get_json(force=True)
    with db.connect() as conn:
        if not conn.execute("SELECT 1 FROM drives WHERE label = ?", (label,)).fetchone():
            abort(404)
        moved = _move_contents(conn, label, data.get("target"))
        if data.get("retire"):
            conn.execute("UPDATE drives SET status = 'retired' WHERE label = ?", (label,))
    return jsonify({"moved": moved})


@app.delete("/api/drives/<label>")
def delete_drive(label):
    """Delete a drive. With ?move_to=X its items move to X; with ?with_items=1 its items are removed from the
    catalogue too (only the catalogue: nothing on the disk is touched); otherwise it must be empty."""
    move_to = request.args.get("move_to")
    with_items = request.args.get("with_items") == "1"
    removed = 0
    with db.connect() as conn:
        if not conn.execute("SELECT 1 FROM drives WHERE label = ?", (label,)).fetchone():
            abort(404)
        if move_to:
            _move_contents(conn, label, move_to)
        elif with_items:
            ids = [r["id"] for r in conn.execute("SELECT id FROM items WHERE drive = ?", (label,))]
            for k in range(0, len(ids), 500):
                removed += delete_items(conn, ids[k:k + 500])
        n = conn.execute("SELECT COUNT(*) FROM items WHERE drive = ?", (label,)).fetchone()[0]
        if n:
            abort(409, f"{label} still holds {n} items. Move them to another drive first, or delete them with it.")
        conn.execute("DELETE FROM drives WHERE label = ?", (label,))
    return jsonify({"deleted": label, "removed_items": removed})


@app.post("/api/discs/delete_all")
def delete_all_discs():
    """Remove every disc (media = 'disc') and the entries on them from the catalogue, and remember it so
    importer.py no longer brings the Series sheet back (unless run with --only series)."""
    with db.connect() as conn:
        labels = [r["label"] for r in conn.execute("SELECT label FROM drives WHERE media = 'disc'")]
        ids = [r["id"] for r in conn.execute(
            "SELECT i.id FROM items i JOIN drives d ON d.label = i.drive WHERE d.media = 'disc'")]
        removed = 0
        for k in range(0, len(ids), 500):
            removed += delete_items(conn, ids[k:k + 500])
        conn.execute("DELETE FROM drives WHERE media = 'disc'")
        db.set_setting(conn, importer_skip_key("series"), "1")
    return jsonify({"discs": len(labels), "entries": removed})


def importer_skip_key(sheet):
    return f"import_skip_{sheet}"


# ---------------------------------------------------------------- duplicates


# Copies of a different version are not duplicates: a 3D copy (remark 3D-HALFSBS, 3D-OVERUNDER...),
# an UltraHD copy (quality 2160p) and a TrueHD copy (remark TrueHD; older entries may say TrueHD Atmos) are each kept
# apart from the regular copy. Two copies of the same version (e.g. 1080p and 720p regular) still show up.
EDITION_SQL = ("CASE WHEN UPPER(COALESCE(i.remark,'')) LIKE '3D%' THEN '3D' "
               "WHEN i.quality = '2160p' THEN 'UHD' "
               "WHEN UPPER(COALESCE(i.remark,'')) LIKE 'TRUEHD%' THEN 'TrueHD' ELSE '' END")
# Series parts (season + episode range) are kept apart too: X Files season 1 and season 2 are not duplicates.
# A copy not matched yet takes the IMDb id of a matched copy with the same title and year (when that title
# and year point to one IMDb id only), so a newly scanned drive's copies pair with the matched ones.
GKEY_WITH = ("WITH title_ids AS (SELECT norm(title) AS n, year AS y, MIN(imdb_id) AS id FROM items "
             "WHERE imdb_id IS NOT NULL GROUP BY 1, 2 HAVING COUNT(DISTINCT imdb_id) = 1) ")
GKEY_JOIN = " LEFT JOIN title_ids ti ON i.imdb_id IS NULL AND ti.n = norm(i.title) AND ti.y IS i.year"
# The discs of a film split over several discs (Disc 1, Disc 2, or a VCD's "Title 1" / "Title 2") are parts:
# the disc number, from the scanned file name or the title, keeps them apart.
GKEY = (f"COALESCE(i.imdb_id, ti.id, norm(i.title) || '|' || COALESCE(i.year,'')) || '|' || {EDITION_SQL} || "
        "'|' || COALESCE(i.season,'') || '|' || COALESCE(i.episodes,'') || "
        "'|' || COALESCE(discno(COALESCE(i.scan_name, i.title), i.remark), discno(i.title, i.remark), '')")


@app.get("/api/duplicates")
def duplicates():
    """Titles you own more than one copy of (same IMDb id, or same title + year, same version)."""
    with db.connect() as conn:
        groups = rows(conn.execute(
            f"{GKEY_WITH}SELECT {GKEY} AS gkey, {EDITION_SQL} AS edition, "
            "COUNT(*) AS n, MIN(i.title) AS title, MIN(i.year) AS year, "
            "SUM(i.size_bytes) AS bytes "
            f"FROM items i{GKEY_JOIN} GROUP BY gkey HAVING COUNT(*) > 1 ORDER BY title COLLATE NOCASE"))
        keys = {g["gkey"]: g for g in groups}
        for g in groups:
            g["copies"] = []
        for d in rows(conn.execute(
                f"{GKEY_WITH}SELECT {LIST_COLS}, i.scan_path AS scan_path, {GKEY} AS gkey "
                f"FROM items i LEFT JOIN titles t ON t.imdb_id = i.imdb_id{GKEY_JOIN}")):
            if d["gkey"] in keys:
                keys[d["gkey"]]["copies"].append(shape_item(d))
        return jsonify(groups)


# ---------------------------------------------------------------- items


# The seasons of one series: its IMDb entry; a season not matched yet joins a matched season of the same
# name (series_ids), else seasons go by name. Queries using SERIES_KEY start with SERIES_WITH and join
# SERIES_JOIN.
SERIES_WITH = ("WITH series_ids AS (SELECT norm(title) AS n, MIN(imdb_id) AS id FROM items "
               f"WHERE kind IN {db.SERIES_SQL} AND imdb_id IS NOT NULL GROUP BY 1) ")
SERIES_JOIN = f" LEFT JOIN series_ids sk ON i.kind IN {db.SERIES_SQL} AND i.imdb_id IS NULL AND sk.n = norm(i.title)"
SERIES_KEY = "COALESCE(i.imdb_id, sk.id, norm(i.title))"


def build_filters(args):
    where, params = [], []
    q = args.get("q", "").strip()
    tokens = db.norm(re.sub(r"['’`]", "", q)).split()
    m = re.fullmatch(r"(?:https?://\S*?/title/)?(tt\d{6,10})\S*", q, re.I)
    if m:                                  # an IMDb ID (or IMDb link): the titles matched to it
        where.append("i.imdb_id = ?")
        params.append(m.group(1).lower())
        tokens = []
    if tokens:
        # Each word must be found in the title, collection, note, IMDb title (English or original), director,
        # cast or year, also
        # inside a word ("fellas" finds Goodfellas); short words and numbers must match a whole word
        # ("he man" finds He-Man, not every "the").
        # Apostrophes are dropped on both sides, so "schindler's" and "schindlers" find each other.
        hay = ("(' ' || norm(REPLACE(REPLACE(i.title || ' ' || COALESCE(i.collection,'') || ' ' || "
               "COALESCE(i.note,'') || ' ' || COALESCE(t.title,'') || ' ' || COALESCE(t.original_title,'') || ' ' || "
               "COALESCE(t.director,'') || ' ' || "
               "COALESCE(t.actors,'') || ' ' || COALESCE(i.year,''), '''', ''), '’', '')) || ' ')")
        conds = []
        for tok in tokens:
            conds.append(f"{hay} LIKE ?")
            params.append(f"% {tok} %" if len(tok) <= 2 or tok.isdigit() else f"%{tok}%")
        cond = " AND ".join(conds)
        if len(tokens) == 1 and len(tokens[0]) >= 4:
            # one word also matches a hyphenated name written without the hyphen: "heman", "spiderman"
            cond = (f"({cond} OR (' ' || norm(REPLACE(i.title || ' ' || COALESCE(t.title,''), '-', ''))) LIKE ?)")
            params.append(f"%{tokens[0]}%")
        where.append(f"({cond})")
    for arg, col in [("drive", "i.drive"), ("kind", "i.kind"), ("quality", "i.quality"),
                     ("container", "i.container"), ("collection", "i.collection"),
                     ("meta", "i.meta_status"), ("subtitle", "i.subtitle"), ("audio", "i.audio")]:
        v = args.get(arg)
        if arg == "meta" and v == "suspect":
            where.append(metadata.suspicious_sql())
            continue
        if v:
            if v == "__none__":
                where.append(f"{col} IS NULL")
            else:
                where.append(f"{col} = ?")
                params.append(v)
    remark = args.get("remark")
    if remark == "3D":
        where.append("i.remark LIKE '3D%'")
    elif remark:
        where.append("i.remark = ?")
        params.append(remark)
    if args.get("genre"):
        where.append("(',' || REPLACE(t.genre, ', ', ',') || ',') LIKE ?")
        params.append(f"%,{args['genre']},%")
    if args.get("min_imdb"):
        where.append("t.imdb_rating >= ?")
        params.append(float(args["min_imdb"]))
    if args.get("min_rt"):
        where.append("t.rt_rating >= ?")
        params.append(int(args["min_rt"]))
    if args.get("decade"):
        d = int(args["decade"])
        where.append("i.year BETWEEN ? AND ?")
        params += [d, d + 9]
    if args.get("series"):
        where.append(f"i.kind IN {db.SERIES_SQL} AND {SERIES_KEY} = ?")
        params.append(args["series"])
    if args.get("has_action") == "1":
        where.append("i.action_plan IS NOT NULL")
    return (" WHERE " + " AND ".join(where)) if where else "", params


@app.get("/api/items")
def list_items():
    args = request.args
    where, params = build_filters(args)
    sort = SORTS.get(args.get("sort", "title"), SORTS["title"])
    order = "DESC" if args.get("order") == "desc" else "ASC"
    nulls_last = sort.split(",")[0].replace(" COLLATE NOCASE", "").strip()
    order_sql = f"{nulls_last} IS NULL, " + ", ".join(f"{p.strip()} {order}" for p in sort.split(","))
    page = max(int(args.get("page", 1)), 1)
    per_page = min(max(int(args.get("per_page", 60)), 1), 500)
    with db.connect() as conn:
        base = f"FROM items i LEFT JOIN titles t ON t.imdb_id = i.imdb_id{SERIES_JOIN}{where}"
        # Copies are counted for the page's rows only (pg): SQLite would count them for skipped rows too.
        # A copy has the same IMDb id, or the same title and year. Counted as (same id) + (same title and year)
        # - (both), so each count uses an index instead of reading every item once per row of the page.
        same = "c.id != pg.id AND c.season IS pg.season AND c.episodes IS pg.episodes"
        by_title = "c.title = pg.title COLLATE NOCASE AND c.year IS pg.year"
        copies_sql = (f"((SELECT COUNT(*) FROM items c WHERE pg.imdb_id IS NOT NULL AND c.imdb_id = pg.imdb_id AND {same}) + "
                      f" (SELECT COUNT(*) FROM items c WHERE {by_title} AND {same}) - "
                      f" (SELECT COUNT(*) FROM items c WHERE {by_title} AND pg.imdb_id IS NOT NULL AND c.imdb_id = pg.imdb_id AND {same})"
                      ") AS other_copies")
        page_order = re.sub(r"\b[it]\.", "", order_sql)
        group = args.get("group")
        if group in ("series", "titles"):
            # All seasons of a series make one entry (its first season stands for it); open it with ?series=<key>.
            # With group=titles every copy of a film (1080p, 2160p, TrueHD, 3D, on any drive) makes one entry too.
            film_key = (f"'f:' || COALESCE(i.imdb_id, norm(i.title) || '|' || COALESCE(i.year, ''))"
                        if group == "titles" else "'#' || i.id")
            gkey = f"CASE WHEN i.kind IN {db.SERIES_SQL} THEN {SERIES_KEY} ELSE {film_key} END"
            total, total_bytes = conn.execute(
                f"{SERIES_WITH}SELECT COUNT(DISTINCT {gkey}), COALESCE(SUM(i.size_bytes),0) {base}", params).fetchone()
            outer_order = page_order.replace("size_bytes", "group_bytes")
            found = rows(conn.execute(
                f"{SERIES_WITH}, f AS (SELECT {LIST_COLS}, {gkey} AS gkey {base}), "
                "g AS (SELECT *, ROW_NUMBER() OVER w AS rn, COUNT(*) OVER p AS group_count, "
                "  SUM(size_bytes) OVER p AS group_bytes, MIN(drive) OVER p AS group_drive_min, "
                "  MAX(drive) OVER p AS group_drive_max, GROUP_CONCAT(drive, '|') OVER p AS group_drive_all, MIN(NULLIF(CAST(season AS INTEGER), 0)) OVER p AS group_season_min, "
                "  MAX(CAST(season AS INTEGER)) OVER p AS group_season_max FROM f "
                "  WINDOW p AS (PARTITION BY gkey), "
                "  w AS (PARTITION BY gkey ORDER BY CAST(season AS INTEGER), CAST(episodes AS INTEGER), id)), "
                f"pg AS (SELECT * FROM g WHERE rn = 1 ORDER BY {outer_order}, id LIMIT ? OFFSET ?) "
                f"SELECT pg.*, {copies_sql} FROM pg ORDER BY {outer_order}, id",
                params + [per_page, (page - 1) * per_page]))
            # the copies behind each film card on this page (only those the filters let through)
            film_keys = [d["gkey"] for d in found if d["group_count"] > 1 and d["gkey"].startswith("f:")]
            versions = {}
            if film_keys:
                for r in conn.execute(
                        f"{SERIES_WITH}, f AS (SELECT i.id, i.quality, i.remark, i.drive, i.size_bytes, {gkey} AS gkey {base}) "
                        f"SELECT * FROM f WHERE gkey IN ({','.join('?' * len(film_keys))}) "
                        "ORDER BY CASE quality WHEN '2160p' THEN 0 WHEN '1080p' THEN 1 WHEN '1080i' THEN 2 WHEN '720p' THEN 3 ELSE 4 END, id",
                        params + film_keys):
                    versions.setdefault(r["gkey"], []).append(
                        {"id": r["id"], "quality": r["quality"], "remark": r["remark"], "drive": r["drive"],
                         "size_bytes": r["size_bytes"]})
            items = []
            for d in found:
                d.pop("rn")
                key = d.pop("gkey")
                # every drive the entry's copies or seasons are on (the library marks those playable now)
                d["group_drives"] = sorted({x for x in (d.pop("group_drive_all") or "").split("|") if x})
                if d["group_count"] > 1 and key.startswith("f:"):
                    d["film_copies"] = versions.get(key, [])
                elif d["group_count"] > 1:
                    d["series_key"] = key
                else:
                    for k in [k for k in d if k.startswith("group_")]:
                        d.pop(k)
                items.append(shape_item(d))
        else:
            total, total_bytes = conn.execute(
                f"{SERIES_WITH}SELECT COUNT(*), COALESCE(SUM(i.size_bytes),0) {base}", params).fetchone()
            items = [shape_item(d) for d in rows(conn.execute(
                f"{SERIES_WITH}, pg AS (SELECT {LIST_COLS} {base} ORDER BY {order_sql}, i.id LIMIT ? OFFSET ?) "
                f"SELECT pg.*, {copies_sql} FROM pg ORDER BY {page_order}, id",
                params + [per_page, (page - 1) * per_page]))]
    return jsonify({"total": total, "total_bytes": total_bytes, "page": page,
                    "per_page": per_page, "items": items})


def load_item(conn, item_id):
    r = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    if not r:
        abort(404)
    item = dict(r)
    item["meta"] = None
    if item["imdb_id"]:
        t = conn.execute("SELECT * FROM titles WHERE imdb_id = ?", (item["imdb_id"],)).fetchone()
        if t:
            meta = dict(t)
            meta["from_tmdb"] = '"_source": "TMDB"' in (meta.get("raw_json") or "")
            meta.pop("raw_json", None)
            meta["poster"] = poster_src(meta)
            item["meta"] = meta
    item["poster"] = poster_src(item) if item["poster_file"] else (item["meta"] or {}).get("poster")
    meta = item["meta"] or {}
    item["doubts"] = metadata.doubt_reasons(item["meta_status"], item["match_source"], item["year"],
                                            meta.get("imdb_votes"), meta.get("type"), meta.get("year"))
    item["copies"] = rows(conn.execute(
        "SELECT id, title, year, drive, quality, container, remark, size_bytes, collection FROM items "
        "WHERE id != ? AND ((? IS NOT NULL AND imdb_id = ?) OR (norm(title) = ? AND year IS ?)) "
        "AND season IS ? AND episodes IS ? ORDER BY drive",
        (item_id, item["imdb_id"], item["imdb_id"], db.norm(item["title"]), item["year"],
         item["season"], item["episodes"])))
    from flask import has_request_context
    item["can_open"] = has_request_context() and request_from_this_computer()   # "Open folder" in Explorer
    if item["kind"] == "jav":
        item["jav"] = jav.record(conn, item["title"])
    item["has_files"] = bool(item.pop("files", None))      # the episode list: GET /api/items/<id>/episodes
    return item


@app.get("/api/items/<int:item_id>")
def get_item(item_id):
    with db.connect() as conn:
        return jsonify(load_item(conn, item_id))


@app.post("/api/items/<int:item_id>/jav")
def jav_lookup(item_id):
    """CineVaultX: look a JAV title up on jav.guru now (every copy of the code gets the result). A movie whose
    name is a code becomes kind jav."""
    if not db.in_vault():
        abort(404)
    try:
        with db.connect() as conn:
            found = jav.lookup_item(conn, item_id)
            item = load_item(conn, item_id)
    except jav.JavError as e:
        return jsonify({"error": str(e)}), 502
    if not found:
        return jsonify({"error": f"Neither jav.guru nor javmenu has {item['title']}.", "item": item}), 404
    return jsonify(item)


_own_addresses = None


def request_from_this_computer():
    """Does the browser run on the computer running CineVault (loopback, or one of its own network addresses, as
    when saxonnuc's own browser opens http://saxonnuc:5000)? Explorer can only be opened for such a browser."""
    global _own_addresses
    addr = (request.remote_addr or "").removeprefix("::ffff:")
    if addr in ("127.0.0.1", "::1"):
        return True
    if _own_addresses is None:
        import socket
        own = set()
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None):
                own.add(info[4][0])
        except OSError:
            pass
        _own_addresses = own
    return addr in _own_addresses


def item_location(conn, item_id):
    r = conn.execute("SELECT i.scan_path, i.drive, d.disk_id, d.last_root FROM items i "
                     "LEFT JOIN drives d ON d.label = i.drive WHERE i.id = ?", (item_id,)).fetchone()
    if not r:
        abort(404)
    return drivetag.locate(r["scan_path"], r["drive"], r["disk_id"], r["last_root"])


@app.get("/api/items/<int:item_id>/location")
def get_item_location(item_id):
    """Where the title's folder is now, on whichever letter or share its drive is mounted."""
    local_only("Finding folders")
    with db.connect() as conn:
        return jsonify(item_location(conn, item_id))


@app.post("/api/items/<int:item_id>/open")
def open_item_folder(item_id):
    """Open the title's folder (or show its video file) in Explorer on the computer running CineVault."""
    if not request_from_this_computer():
        abort(403, "Folders open in Explorer on the computer running CineVault, so this only works in a browser "
                   "on that computer. Copy the path instead.")
    with db.connect() as conn:
        loc = item_location(conn, item_id)
    if not loc.get("exists"):
        abort(404, loc.get("error") or "Folder not found")
    try:
        drivetag.open_in_explorer(loc["path"], select=os.path.isfile(loc["path"]))
    except OSError as e:
        abort(500, f"Could not open {loc['path']}: {e}")
    return jsonify(loc)


def find_vlc():
    """vlc.exe on this computer: the vlc_path setting, VideoLAN's registry entry, Program Files, then PATH."""
    import shutil
    with db.connect() as conn:
        r = conn.execute("SELECT value FROM settings WHERE key = 'vlc_path'").fetchone()
    cands = [r["value"]] if r and r["value"] else []
    if os.name == "nt":
        try:
            import winreg
            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\VideoLAN\VLC", 0,
                                        winreg.KEY_READ | view) as k:
                        cands.append(os.path.join(winreg.QueryValueEx(k, "InstallDir")[0], "vlc.exe"))
                except OSError:
                    pass
        except ImportError:
            pass
        for env in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
            if os.environ.get(env):
                cands.append(os.path.join(os.environ[env], "VideoLAN", "VLC", "vlc.exe"))
    cands.append(shutil.which("vlc") or "")
    return next((c for c in cands if c and os.path.isfile(c)), None)


def main_videos(item, path):
    """The videos to play for an item: a film's parts or a season's episodes, without trailers and extras."""
    videos = subsearch.item_videos(item, path)
    main = [v for v in videos if not v["extra"]] or videos
    if any(v["episode"] is not None for v in main) and len(main) > 1:
        main = [v for v in main if v["episode"] is not None]
    return videos, main


@app.post("/api/items/<int:item_id>/vlc")
def play_in_vlc(item_id):
    """Play the title in VLC on the computer running CineVault (a film's parts or a season's episodes in order;
    VLC picks up subtitle files next to the videos). Other computers get {playlist: url} to open instead."""
    if not request_from_this_computer():
        return jsonify({"playlist": f"/api/m/playlist/{item_id}.m3u?download=1"})
    with db.connect() as conn:
        item = load_item(conn, item_id)
        loc = item_location(conn, item_id)
    if not loc.get("exists"):
        abort(404, loc.get("error") or "The title's folder was not found: is the drive connected?")
    _, main = main_videos(item, loc["path"])
    if not main:
        abort(404, "No video files in the title's folder")
    vlc = find_vlc()
    if not vlc:
        abort(404, "VLC is not installed on this computer (videolan.org). If it is installed somewhere unusual, "
                   "set its path in the vlc_path setting.")
    files = [subsearch.video_path(loc["path"], v["file"]) for v in main]
    import subprocess
    try:
        subprocess.Popen([vlc, "--one-instance", "--no-playlist-enqueue", *files], close_fds=True,
                         creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
    except OSError as e:
        abort(500, f"Could not start VLC: {e}")
    return jsonify({"played": len(files), "files": [os.path.basename(f) for f in files]})


# ---------------------------------------------------------------- subtitle download (OpenSubtitles.com)


def _subs_context(item_id, need_key=True):
    """(item, cfg, folder or file of the item now) for the subtitle endpoints."""
    local_only("Saving subtitles")
    with db.connect() as conn:
        item = load_item(conn, item_id)
        cfg = subsearch.settings(conn)
        loc = item_location(conn, item_id)
    if need_key and not cfg.get("key"):
        abort(400, "Add your OpenSubtitles API key in Settings → Subtitles first.")
    if not loc.get("exists"):
        abort(404, loc.get("error") or "The title's folder was not found")
    return item, cfg, loc["path"]


def _subs_call(fn):
    try:
        return fn()
    except subsearch.SubtitleError as e:
        return jsonify({"error": str(e)}), e.status


@app.get("/api/items/<int:item_id>/subtitles/search")
def subtitle_search(item_id):
    """The item's videos, and OpenSubtitles' subtitles for one of them (?video=<file>, default the first)."""
    item, cfg, path = _subs_context(item_id)
    videos = subsearch.item_videos(item, path)
    if not videos:
        abort(404, f"No video files found in {path}")
    lang = (request.args.get("lang") or "en").lower()
    rel = request.args.get("video")
    info = next((v for v in videos if v["file"] == rel), None) or videos[0]

    def run():
        video = subsearch.video_path(path, info["file"])
        res = subsearch.search(cfg, item, video, lang, (item.get("meta") or {}).get("type"), info)
        return jsonify({"path": path, "videos": videos, "video": info["file"], "lang": lang,
                        "target": os.path.basename(subsearch.target_name(video, lang)), **res})
    return _subs_call(run)


@app.post("/api/items/<int:item_id>/subtitles/download")
def subtitle_download(item_id):
    """Save one subtitle next to the video ({file_id, video, lang, overwrite}) and add the language to the
    item's Subtitle field."""
    item, cfg, path = _subs_context(item_id)
    data = request.get_json(force=True)
    lang = (data.get("lang") or "en").lower()
    if not data.get("file_id"):
        abort(400, "file_id is required")

    def run():
        video = subsearch.video_path(path, data.get("video") or subsearch.item_videos(item, path)[0]["file"])
        res = subsearch.download(cfg, data["file_id"], video, lang, bool(data.get("overwrite")))
        with db.connect() as conn:
            new = subsearch.add_subtitle_code(item.get("subtitle"), lang)
            conn.execute("UPDATE items SET subtitle = ? WHERE id = ?", (new, item_id))
            res["item"] = load_item(conn, item_id)
        res["previous_subtitle"] = item.get("subtitle")
        return jsonify(res)
    return _subs_call(run)


@app.post("/api/items/<int:item_id>/subtitles/check")
def subtitle_check(item_id):
    """Compare a subtitle file next to the video with the video's running time ({video, file})."""
    item, cfg, path = _subs_context(item_id, need_key=False)
    data = request.get_json(force=True)
    return _subs_call(lambda: jsonify(subsearch.check_file(subsearch.video_path(path, data.get("video") or ""),
                                                           data.get("file") or "")))


@app.post("/api/items/<int:item_id>/subtitles/remove")
def subtitle_remove(item_id):
    """Delete a subtitle file next to the video ({video, file, lang, previous}). A file saved over an older one
    brings the older one back. The language leaves the item's Subtitle field when no subtitle in it is left."""
    item, cfg, path = _subs_context(item_id, need_key=False)
    data = request.get_json(force=True)

    def run():
        video = subsearch.video_path(path, data.get("video") or "")
        res = subsearch.remove(video, data.get("file") or "")
        lang = (data.get("lang") or "").lower()
        if lang and not res["restored"] and not subsearch.still_has(item, path, lang):
            new = subsearch.drop_subtitle_code(item.get("subtitle"), lang)
            if new is None and (data.get("previous") or "").lower() == "nosub":
                new = "NoSub"
            with db.connect() as conn:
                conn.execute("UPDATE items SET subtitle = ? WHERE id = ?", (new, item_id))
        with db.connect() as conn:
            res["item"] = load_item(conn, item_id)
        return jsonify(res)
    return _subs_call(run)


def clean_payload(data):
    out = {}
    for f in ITEM_FIELDS:
        if f in data:
            v = data[f]
            if isinstance(v, str):
                v = v.strip() or None
            if f in ("year", "size_bytes") and v is not None:
                try:
                    v = int(float(v))
                except (TypeError, ValueError):
                    abort(400, f"{f} must be a number")
            if f == "kind" and v not in KINDS:
                abort(400, f"kind must be one of {', '.join(KINDS)}")
            out[f] = v
    return out


@app.post("/api/items")
def create_item():
    data = clean_payload(request.get_json(force=True))
    if not data.get("title"):
        abort(400, "title is required")
    data.setdefault("kind", "movie")
    data["source"] = "app"
    with db.connect() as conn:
        db.ensure_drive(conn, data.get("drive"))
        cols = list(data)
        cur = conn.execute(f"INSERT INTO items({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})",
                           [data[c] for c in cols])
        return jsonify(load_item(conn, cur.lastrowid)), 201


@app.put("/api/items/<int:item_id>")
def update_item(item_id):
    data = clean_payload(request.get_json(force=True))
    if "title" in data and not data["title"]:
        abort(400, "title is required")
    with db.connect() as conn:
        if not conn.execute("SELECT 1 FROM items WHERE id = ?", (item_id,)).fetchone():
            abort(404)
        db.ensure_drive(conn, data.get("drive"))
        if data:
            conn.execute(
                f"UPDATE items SET {', '.join(f'{c} = ?' for c in data)}, updated_at = datetime('now') WHERE id = ?",
                list(data.values()) + [item_id])
        return jsonify(load_item(conn, item_id))


def delete_items(conn, ids):
    """Remove catalogue entries (the files on the drives are not touched) and their own custom posters."""
    marks = ",".join("?" * len(ids))
    for r in conn.execute(f"SELECT poster_file FROM items WHERE id IN ({marks}) AND poster_file IS NOT NULL", ids):
        try:
            os.remove(os.path.join(db.poster_dir(), r["poster_file"]))
        except OSError:
            pass
    return conn.execute(f"DELETE FROM items WHERE id IN ({marks})", ids).rowcount


@app.delete("/api/items/<int:item_id>")
def delete_item(item_id):
    with db.connect() as conn:
        delete_items(conn, [item_id])
    return "", 204


@app.post("/api/items/bulk_delete")
def bulk_delete():
    """Delete several catalogue entries at once: {ids: [...]}."""
    ids = [int(i) for i in (request.get_json(force=True) or {}).get("ids", [])]
    if not ids:
        abort(400, "ids are required")
    with db.connect() as conn:
        n = delete_items(conn, ids)
    return jsonify({"deleted": n})


@app.post("/api/items/bulk")
def bulk_update():
    """Move or retag several items at once: {ids: [...], set: {drive: '4TB-A'}}."""
    data = request.get_json(force=True)
    ids = [int(i) for i in data.get("ids", [])]
    changes = clean_payload(data.get("set", {}))
    if not ids or not changes:
        abort(400, "ids and set are required")
    with db.connect() as conn:
        db.ensure_drive(conn, changes.get("drive"))
        conn.execute(
            f"UPDATE items SET {', '.join(f'{c} = ?' for c in changes)}, updated_at = datetime('now') "
            f"WHERE id IN ({','.join('?' * len(ids))})", list(changes.values()) + ids)
    return jsonify({"updated": len(ids)})


@app.post("/api/items/bulk_meta")
def bulk_meta_status():
    """Movie info for several items at once: {ids, status}. 'ignored' = don't fetch (demos, home videos: nothing on
    IMDb; a match they had is dropped), 'pending' = fetch again on the next movie info fetch (keeps a match)."""
    data = request.get_json(force=True)
    ids = [int(i) for i in data.get("ids", [])]
    status = data.get("status")
    if not ids or status not in ("pending", "ignored"):
        abort(400, "ids and a status of pending or ignored are required")
    marks = ",".join("?" * len(ids))
    with db.connect() as conn:
        if status == "ignored":
            conn.execute(f"UPDATE items SET meta_status = 'ignored', imdb_id = NULL, match_source = NULL, "
                         f"updated_at = datetime('now') WHERE id IN ({marks})", ids)
        else:
            conn.execute(f"UPDATE items SET meta_status = 'pending', meta_tried_at = NULL, updated_at = datetime('now') "
                         f"WHERE id IN ({marks}) AND meta_status != 'matched'", ids)
    return jsonify({"updated": len(ids)})


# ---------------------------------------------------------------- organize (keep franchises together)


@app.get("/api/organize")
def organize_plan():
    kind = request.args.get("kind", "all")
    with db.connect() as conn:
        return jsonify(organize.analyze(conn, kind if kind in ("films", "series") else "all"))


@app.post("/api/organize/apply")
def organize_apply():
    """Act on proposed moves {action, moves: [{id, to}]}: 'plan' writes "Move to <drive>" in the action plan,
    'unplan' takes it out again, 'moved' records the titles on the new drive (after moving the files)."""
    data = request.get_json(force=True) or {}
    action = data.get("action")
    moves = [(int(m["id"]), str(m["to"]).strip()) for m in data.get("moves") or [] if m.get("id") and m.get("to")]
    groups = _move_groups(data)
    if action not in ("plan", "unplan", "moved") or not moves:
        abort(400, "Nothing to do")
    with db.connect() as conn:
        known = {r["label"] for r in conn.execute("SELECT label FROM drives")}
        for item_id, to in moves:
            if to not in known:
                abort(400, f"Drive {to} not found")
            if action == "plan":
                conn.execute("UPDATE items SET action_plan = ?, updated_at = datetime('now') WHERE id = ?",
                             (f"Move to {to}", item_id))
            elif action == "unplan":
                conn.execute("UPDATE items SET action_plan = NULL, updated_at = datetime('now') "
                             "WHERE id = ? AND action_plan = ?", (item_id, f"Move to {to}"))
            else:
                conn.execute("UPDATE items SET drive = ?, action_plan = NULL, updated_at = datetime('now') "
                             "WHERE id = ?", (to, item_id))
                if item_id in groups:          # a franchise brought together: its titles there get its name
                    organize.fill_collection(conn, groups[item_id][0], [item_id, *groups[item_id][1]], to)
    collections = organize.auto_collections_quietly() if action == "moved" else []
    return jsonify({"updated": len(moves), "collections_set": [{"name": n, "drive": d, "titles": c} for n, d, c in collections]})


def _move_members(data):
    """{item id: ids of its Organize group} from moves sent with "members" (where the group is on the new drive)."""
    return {int(m["id"]): [int(x) for x in m.get("members") or [] if str(x).isdigit()]
            for m in data.get("moves") or [] if m.get("id") and m.get("members")}


def _move_groups(data):
    """{item id: (franchise name, ids of its group)} from moves sent with "collection" and "members"."""
    out = {}
    for m in data.get("moves") or []:
        if m.get("id") and (m.get("collection") or "").strip():
            out[int(m["id"])] = (m["collection"].strip(), [int(x) for x in m.get("members") or [] if str(x).isdigit()])
    return out


@app.get("/api/organize/move")
def organize_move_status():
    """The Move files job: queue, results, bytes done of total, speed, current title and phase (copy / check)."""
    local_only("Moving files")
    return jsonify(mover.job.status())


@app.post("/api/organize/move")
def organize_move():
    """{moves: [{id, to}], check: true} says what moving them would do (nothing changes); without check the moves
    are queued: copied, checked by hash, recorded on the new drive and the originals deleted for good."""
    local_only("Moving files")
    data = request.get_json(force=True) or {}
    moves = [(int(m["id"]), str(m["to"]).strip()) for m in data.get("moves") or [] if m.get("id") and m.get("to")]
    if not moves:
        abort(400, "Nothing to move")
    with db.connect() as conn:
        members = _move_members(data)
        if data.get("check"):
            plans, errors, seen = [], [], set()
            for item_id, to in moves:
                if item_id in seen:
                    continue
                pl = mover.plan(conn, item_id, to, moving={i for i, t in moves if t == to}, members=members.get(item_id))
                if pl.get("error"):
                    errors.append({"id": item_id, "error": pl["error"]})
                    continue
                seen |= {pl["id"], *pl["along"]}
                plans.append({k: pl[k] for k in ("id", "name", "from", "to", "src_show", "dst_show", "is_dir",
                                                  "files", "size", "resume", "along", "with_group")})
            plans = [a for a in plans if not any(a["id"] in b["along"] for b in plans if b is not a)]
            return jsonify({"plans": plans, "errors": errors, "size": sum(pl["size"] for pl in plans)})
        r = mover.job.add(conn, moves, _move_groups(data), members)
    return jsonify({**r, **mover.job.status()})


@app.delete("/api/organize/move")
def organize_move_stop():
    """Stop after the piece being copied; the unfinished copy is resumed by the next move of that title."""
    local_only("Moving files")
    dropped = mover.job.stop()
    return jsonify({"dropped": dropped, **mover.job.status()})


@app.delete("/api/organize/move/<int:item_id>")
def organize_move_drop(item_id):
    """Cancel one waiting title of the Move files queue (not the one being copied: stop the job for that)."""
    local_only("Moving files")
    if not mover.job.drop(item_id):
        abort(409, "That title is not waiting any more: it is being moved now, or has been.")
    return jsonify(mover.job.status())


@app.get("/api/tools/collections")
def collections_plan():
    """Extra tools → Update Collection: film franchises with titles together on one drive that have no collection."""
    with db.connect() as conn:
        return jsonify(organize.collection_plan(conn))


@app.get("/api/tools/collections/franchises")
def collections_franchises():
    """Every TMDB franchise with a film in the catalogue, for Update Collection → Missing films."""
    with db.connect() as conn:
        return jsonify({"franchises": organize.franchise_list(conn), "tmdb": organize.tmdb_status(conn)})


@app.get("/api/tools/collections/missing/<int:cid>")
def collections_missing(cid):
    """A TMDB franchise's films and which of them the catalogue has."""
    with db.connect() as conn:
        return jsonify(organize.missing_in_franchise(conn, cid))


@app.get("/api/wishlist")
def wishlist_list():
    """The wish list, after removing the wishes the catalogue now has (found: those just removed)."""
    with db.connect() as conn:
        found = wishlist.prune(conn)
        return jsonify({"wishes": wishlist.listing(conn), "found": found})


@app.post("/api/wishlist")
def wishlist_add():
    """Add a film: {tmdb_id, imdb_id, title, original_title, year, poster, franchise}."""
    data = request.get_json(force=True) or {}
    with db.connect() as conn:
        try:
            wid = wishlist.add(conn, data)
        except ValueError as e:
            abort(400, str(e))
        return jsonify({"id": wid, "wishes": wishlist.listing(conn)})


@app.delete("/api/wishlist/<int:wish_id>")
def wishlist_remove(wish_id):
    with db.connect() as conn:
        wishlist.remove(conn, wish_id)
        return jsonify({"wishes": wishlist.listing(conn)})


@app.post("/api/tools/collections/apply")
def collections_apply():
    """{groups: [{name, drive, ids, extra}]}: set the franchise name as collection on ids where there is none, and
    on extra (copies elsewhere the user ticked) whatever they had (catalogue only)."""
    data = request.get_json(force=True) or {}
    with db.connect() as conn:
        n, token = organize.collection_apply(conn, data.get("groups") or [])
    return jsonify({"changed": n, "undo": token})


@app.post("/api/tools/collections/undo")
def collections_undo():
    data = request.get_json(force=True) or {}
    with db.connect() as conn:
        try:
            return jsonify({"restored": organize.collection_undo(conn, data.get("token"))})
        except ValueError as e:
            abort(400, str(e))


@app.post("/api/organize/hide")
def organize_hide():
    data = request.get_json(force=True) or {}
    if not data.get("key"):
        abort(400, "key is required")
    with db.connect() as conn:
        organize.set_hidden(conn, data["key"], bool(data.get("hidden", True)))
    return jsonify({"ok": True})


@app.post("/api/organize/target")
def organize_target():
    """{key, drive}: bring this group together on that drive instead of the recommended one; no drive: back
    to the recommendation."""
    data = request.get_json(force=True) or {}
    if not data.get("key"):
        abort(400, "key is required")
    with db.connect() as conn:
        organize.set_target(conn, data["key"], (data.get("drive") or "").strip() or None)
    return jsonify({"ok": True})


@app.route("/api/organize/tmdb", methods=["GET", "POST", "DELETE"])
def organize_tmdb():
    """Look up which TMDB franchise each matched film belongs to (POST starts, DELETE stops)."""
    if request.method == "POST":
        with db.connect() as conn:
            if not metadata.tmdb_key(conn):
                abort(400, "Set a TMDB key in Settings first.")
        if not organize.COLLECTIONS.start():
            abort(409, "The look-up is already running.")
    elif request.method == "DELETE":
        organize.COLLECTIONS.stop()
    with db.connect() as conn:
        return jsonify(organize.tmdb_status(conn))


# ---------------------------------------------------------------- extra tools: renamer


@app.post("/api/tools/rename/scan")
def rename_scan():
    """Suggest "Title [Year]" names for the folders in a folder. Nothing is renamed."""
    local_only("Renaming")
    data = request.get_json(force=True) or {}
    if not (data.get("path") or "").strip():
        abort(400, "Choose a folder first")
    try:
        path, entries = renamer.scan(data["path"], files=bool(data.get("files")),
                                     add_edition=data.get("add_edition", True) is not False,
                                     folders=bool(data.get("files")) and bool(data.get("folders")))
    except ValueError as e:
        abort(400, str(e))
    return jsonify({"path": path, "entries": entries})


@app.post("/api/tools/rename/tmdb")
def rename_tmdb():
    """TMDB's title and year for each {id, title, year}."""
    data = request.get_json(force=True) or {}
    with db.connect() as conn:
        key = metadata.tmdb_key(conn)
    if not key:
        abort(400, "Set a TMDB key in Settings first.")
    items = [i for i in data.get("items") or [] if i.get("id") is not None][:300]
    return jsonify(renamer.tmdb_check(key, items))


@app.post("/api/tools/rename/apply")
def rename_apply():
    """Rename entries of a folder: {path, renames: [{from, to}]}."""
    local_only("Renaming")
    data = request.get_json(force=True) or {}
    if not data.get("renames"):
        abort(400, "Nothing selected")
    try:
        results, token = renamer.apply(data.get("path"), data["renames"])
    except ValueError as e:
        abort(400, str(e))
    return jsonify({"results": results, "undo": token})


@app.get("/api/tools/foldernames")
def foldernames_plan():
    """The matched films on a connected drive whose folder name is not IMDb's "Title [Year]". Nothing is renamed."""
    local_only("Renaming")
    drive = request.args.get("drive", "")
    with db.connect() as conn:
        try:
            plan = renamer.imdb_plan(conn, drive)
        except ValueError as e:
            abort(400, str(e))
    for e in plan["entries"]:
        e["poster"] = poster_src(e)
        for k in ("poster_file", "poster_local", "poster_url", "imdb_year_text"):
            e.pop(k, None)
    return jsonify(plan)


@app.post("/api/tools/foldernames/apply")
def foldernames_apply():
    """Rename title folders: {drive, renames: [{id, to}]}; the catalogue's recorded folders follow."""
    local_only("Renaming")
    data = request.get_json(force=True) or {}
    if not data.get("renames"):
        abort(400, "Nothing selected")
    with db.connect() as conn:
        try:
            results, token = renamer.imdb_apply(conn, data.get("drive", ""), data["renames"])
        except ValueError as e:
            abort(400, str(e))
    return jsonify({"results": results, "undo": token})


@app.post("/api/tools/foldernames/undo")
def foldernames_undo():
    local_only("Renaming")
    data = request.get_json(force=True) or {}
    with db.connect() as conn:
        try:
            return jsonify({"results": renamer.imdb_undo(conn, data.get("token"))})
        except ValueError as e:
            abort(400, str(e))


@app.get("/api/items/<int:item_id>/delete_files")
def delete_files_plan(item_id):
    """What deleting this copy's files would do (Duplicates page), keeping the copy ?keep=<id>. Nothing is deleted.
    ?offline=1 accepts a kept copy on a drive that is not connected (not checked)."""
    local_only("Deleting files")
    with db.connect() as conn:
        return jsonify(filedelete.plan(conn, item_id, request.args.get("keep", type=int),
                                       request.args.get("offline") == "1"))


@app.post("/api/items/<int:item_id>/delete_files")
def delete_files(item_id):
    """Delete this copy's folder (or file) and its catalogue entry, after checking the kept copy {keep} is on disk."""
    local_only("Deleting files")
    data = request.get_json(force=True) or {}
    with db.connect() as conn:
        try:
            r = filedelete.delete(conn, item_id, int(data.get("keep") or 0), bool(data.get("offline")))
        except OSError as e:
            return jsonify({"error": f"Windows refused: {e.strerror or e}"}), 500
    if r.get("error"):
        return jsonify(r), 400
    return jsonify(r)


@app.get("/api/tools/imdbtitles")
def imdbtitles_plan():
    """Matched titles on a drive whose catalogued title or year differs from IMDb's. Only the catalogue changes,
    so the drive need not be connected."""
    drive = request.args.get("drive", "")
    with db.connect() as conn:
        try:
            return jsonify(renamer.title_plan(conn, drive))
        except ValueError as e:
            abort(400, str(e))


@app.post("/api/items/keep_name")
def items_keep_name():
    """{ids, keep}: keep the catalogued title and folder name of these titles (and their copies): IMDb titles and
    IMDb folder names stop offering IMDb's. keep false offers it again."""
    data = request.get_json(force=True) or {}
    with db.connect() as conn:
        n = renamer.keep_name(conn, data.get("ids"), data.get("keep", True) is not False)
    return jsonify({"changed": n})


@app.post("/api/tools/imdbtitles/apply")
def imdbtitles_apply():
    """{drive, changes: [{ids, title?, year?}], copies}: give these catalogue entries IMDb's title and/or year."""
    data = request.get_json(force=True) or {}
    with db.connect() as conn:
        n, token = renamer.title_apply(conn, data.get("drive", ""), data.get("changes") or [], bool(data.get("copies")))
    return jsonify({"changed": n, "undo": token})


@app.post("/api/tools/imdbtitles/undo")
def imdbtitles_undo():
    data = request.get_json(force=True) or {}
    with db.connect() as conn:
        try:
            return jsonify({"restored": renamer.title_undo(conn, data.get("token"))})
        except ValueError as e:
            abort(400, str(e))


@app.post("/api/tools/subtitles/check")
def subtitles_check():
    """Which titles in a folder have English subtitles, inside the video (MKV / MP4) or as a file next to it.
    Only reads; nothing is changed."""
    local_only("Checking subtitles")
    data = request.get_json(force=True) or {}
    if not (data.get("path") or "").strip():
        abort(400, "Choose a folder first")
    try:
        path, entries = subtitles.check(data["path"])
    except ValueError as e:
        abort(400, str(e))
    return jsonify({"path": path, "entries": entries})


@app.post("/api/tools/rename/undo")
def rename_undo():
    local_only("Renaming")
    data = request.get_json(force=True) or {}
    try:
        return jsonify({"results": renamer.undo(data.get("token"))})
    except ValueError as e:
        abort(400, str(e))


# ---------------------------------------------------------------- folder scan


def local_only(what="Folder scanning"):
    """Folder browsing, scanning and server updates act on this computer, so only answer requests from it
    (unless the server runs with --allow-remote / CINEVAULT_ALLOW_REMOTE_SCAN=1, for a home server
    you use from other devices)."""
    if os.environ.get("CINEVAULT_ALLOW_REMOTE_SCAN") == "1":
        return
    if request.remote_addr not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
        abort(403, f"{what} is only available on the computer running CineVault "
                   "(start it with --allow-remote to allow it from other devices).")


@app.get("/api/fs")
def fs_list():
    local_only()
    try:
        out = scanner.list_folders(request.args.get("path", ""))
    except ValueError as e:
        abort(400, str(e))
    # Which catalogue drive this disk is marked as (CineVault-drive.json at its root), to warn about a wrong disk.
    if out.get("path"):
        tag = drivetag.read_tag(drivetag.disk_root(out["path"]))
        if tag:
            with db.connect() as conn:
                d = conn.execute("SELECT label FROM drives WHERE disk_id = ?", (tag["id"],)).fetchone()
            out["disk_drive"] = d["label"] if d else tag.get("label")
    return jsonify(out)


# ---------------------------------------------------------------- extra tools: sync from server


@app.get("/api/backups")
def backups_list():
    """Settings → Backup and export: the backups in data[/vault]/backups/ and the backup being made (job)."""
    local_only("Backups")
    items = backup.list_backups()
    return jsonify({"backups": items, "folder": backup.folder(), "total": sum(b["size"] for b in items),
                    "db_size": os.path.getsize(db.db_path()) if os.path.exists(db.db_path()) else 0,
                    "job": backup.job().status()})


@app.post("/api/backups")
def backups_start():
    """Start a backup: {posters: true} makes a zip of the database and the posters, else the database alone."""
    local_only("Backups")
    data = request.get_json(silent=True) or {}
    try:
        backup.job().start(posters=bool(data.get("posters")))
    except backup.BackupError as e:
        abort(409, str(e))
    return jsonify({"job": backup.job().status()})


@app.delete("/api/backups/job")
def backups_stop():
    local_only("Backups")
    backup.job().stop()
    return jsonify({"job": backup.job().status()})


@app.get("/api/backups/<name>")
def backups_download(name):
    local_only("Backups")
    try:
        path = backup.path_of(name)
    except backup.BackupError as e:
        abort(404, str(e))
    return send_file(path, mimetype="application/octet-stream", as_attachment=True, download_name=name,
                     conditional=True, max_age=0)


@app.post("/api/backups/<name>/restore")
def backups_restore(name):
    """Put a backup back as this catalogue (a full backup's posters too). The current database is backed up first
    (cinevault-before-restore-*.db), so a restore can be undone by restoring that one."""
    local_only("Backups")
    if metadata.bulk.status().get("running") or jav.fetcher.status().get("running"):
        abort(409, "A movie info or JAV look-up is running. Stop it or wait for it to finish first.")
    if _move_running():
        abort(409, "Organize → Move files is moving titles. Wait for it to finish or stop it first.")
    job = sync.current()
    if job and job.status().get("running"):
        abort(409, "A sync from another server is running.")
    try:
        backup.job().restore(name)
    except backup.BackupError as e:
        abort(409 if "being" in str(e) else 404, str(e))
    return jsonify({"job": backup.job().status()})


@app.delete("/api/backups/<name>")
def backups_delete(name):
    """Delete a backup file for good (only files named like a backup, inside the backups folder)."""
    local_only("Backups")
    try:
        backup.delete(name)
    except backup.BackupError as e:
        abort(404, str(e))
    return jsonify({"deleted": name})


@app.get("/api/sync/manifest")
def sync_manifest():
    """For a CineVault copying this one's catalogue (this side is the source): poster list and database size."""
    local_only("Syncing")
    return jsonify(sync.manifest())


@app.get("/api/sync/db")
def sync_db():
    """A consistent snapshot of this catalogue's database (CineVaultX's with its token)."""
    local_only("Syncing")
    tmp = sync.snapshot()
    resp = send_file(tmp, mimetype="application/octet-stream", as_attachment=True, download_name="cinevault.db",
                     conditional=False, max_age=0)
    resp.call_on_close(lambda: os.path.exists(tmp) and os.remove(tmp))
    return resp


@app.route("/api/tools/sync", methods=["GET", "POST", "DELETE"])
def tools_sync():
    """Copy another CineVault's catalogue onto this one (POST {source, phrase}; GET progress; DELETE stops).
    In CineVaultX it copies the server's CineVaultX (phrase needed to unlock it there)."""
    local_only("Syncing")
    if request.method == "POST":
        data = request.get_json(force=True) or {}
        source = (data.get("source") or "").strip().rstrip("/")
        if not re.match(r"^https?://[^/\s]+$", source):
            abort(400, "Give the server's address, like http://saxonnuc:5000")
        if metadata.bulk.status().get("running") or jav.fetcher.status().get("running"):
            abort(409, "A movie info or JAV look-up is running. Stop it or wait for it to finish first.")
        if (backup.job().status() or {}).get("running"):
            abort(409, "A backup is being made or restored. Wait for it to finish first.")
        if db.in_vault() and not (data.get("phrase") or "").strip():
            abort(400, "Type the phrase: the server unlocks its CineVaultX with it.")
        if not sync.start(source, data.get("phrase")):
            abort(409, "A sync is already running.")
    elif request.method == "DELETE":
        job = sync.current()
        if job:
            job.cancel = True
    job = sync.current()
    return jsonify(job.status() if job else {"running": False, "step": None})


class ScanCancelled(Exception):
    pass


# Scans run in a background thread; the page polls GET /api/scan/job/<id> for what is happening.
SCAN_JOBS = {}
SCAN_LOCK = threading.Lock()
# (from %, to %) of the bar for each phase
SCAN_PHASES = {"read": (2, 35, "Reading folders"), "subs": (35, 97, "Checking subtitles"),
               "compare": (97, 100, "Comparing with the catalogue")}


def _scan_progress(job, phase, done, total, current=None):
    if job.get("cancel"):
        raise ScanCancelled()
    lo, hi, label = SCAN_PHASES[phase]
    if phase == "subs" and job.get("skipped"):
        label = f"Checking subtitles of new and changed titles ({job['skipped']} unchanged skipped)"
    with SCAN_LOCK:
        job.update(phase=phase, label=label, done=done, total=total, current=current,
                   percent=round(lo + (hi - lo) * (done / total if total else 1), 1))


SUBS_CHECKED_SINCE = "2026-12-11"      # scans have checked subtitles since this day (UTC): earlier ones did not


def unchanged_since_last_scan(e):
    """A rescanned folder whose files are as recorded (same total size, which counts subtitle files too, and the
    same details) and whose subtitles were checked before (a subtitle value, or recorded by a scan that checked
    them): its subtitle check can be skipped. Loose video files are always checked, because a subtitle file next
    to one does not change its size."""
    m = e.get("match")
    if not (m and e.get("status") == "same" and e.get("is_dir")):
        return False
    if e.get("kind") in db.SERIES_KINDS and not m.get("has_files"):
        return False                   # a season recorded before episode files were kept: read them now
    return bool((m.get("subtitle") or "").strip() or (m.get("scanned_at") or "") >= SUBS_CHECKED_SINCE)


def run_scan(path, rescan, job=None, all_subs=False):
    """Detect titles in a folder and compare them with the catalogue. Returns the scan result; raises
    ValueError (bad folder), LookupError (unknown drive) or ScanCancelled.
    A rescan compares first and checks subtitles only for new and changed titles (all_subs: every title)."""
    report = (lambda phase: (lambda d, t, c=None: _scan_progress(job, phase, d, t, c))) if job else (lambda phase: None)
    path, entries = scanner.scan(path, report("read"))
    if db.in_vault():
        jav.tag_entries(entries)       # "SONE-639", "hhd800.com@FC2-PPV-4797392.mp4": kind jav, the code as title
    missing = None
    with db.connect() as conn:
        drives = {r["label"].lower(): r["label"] for r in conn.execute("SELECT label FROM drives")}
        if rescan:
            if rescan.lower() not in drives:
                raise LookupError(f"Drive {rescan} not found")
            rescan = drives[rescan.lower()]
            missing = scanner.match_drive(conn, rescan, entries, scanned=path)
    skip = [e for e in entries if not all_subs and unchanged_since_last_scan(e)]
    if job and skip:
        job["skipped"] = len(skip)
    skip_ids = {id(e) for e in skip}
    add_language_and_subs([e for e in entries if id(e) not in skip_ids], report("subs"),
                          (lambda: bool(job.get("cancel"))) if job else None)
    for e in entries:
        if e.get("kind") == "jav" and id(e) not in skip_ids:
            e["audio"] = e.get("audio") or "JP"
            if e.pop("subtitle_hint", None) == "CN":      # "MIMK-188ch": Chinese subtitles burnt in or included
                subs = e.get("subtitle")
                e["subtitle"] = "CN" if not subs or subs == "NoSub" else subs if "CN" in subs else f"{subs}, CN"
    for e in skip:                     # keep what the catalogue says; the import changes nothing for them
        e["audio"] = scanner.name_flags(e["name"].split(" / ")[0])[0] or e["match"].get("audio")
        e["subtitle"] = e["match"]["subtitle"]
        e["sub_status"] = "skipped"
        e["sub_langs"] = []
    if job:
        _scan_progress(job, "compare", 0, 1, None)
    label = scanner.volume_label(path)
    root = drivetag.disk_root(path)
    tag = drivetag.read_tag(root)
    with db.connect() as conn:
        scanner.mark_existing(conn, entries)
        tagged = None
        if tag:
            r = conn.execute("SELECT label FROM drives WHERE disk_id = ?", (tag["id"],)).fetchone()
            tagged = r["label"] if r else None
    system = os.environ.get("SystemDrive", "C:").rstrip("\\/").lower() + "\\"
    return {"path": path, "volume_label": label, "disk_root": root,
            "disk_is_system": root.lower() == system,   # the Windows disk: not a movie drive, do not mark it
            # the disk's CineVault-drive.json: which drive it belongs to (None: no file, or an unknown id)
            "disk_tag": {"drive": tagged, "label": tag.get("label")} if tag else None,
            "suggested_drive": rescan or tagged or drives.get((label or "").lower()),
            "rescan_drive": rescan or None, "missing": missing, "subs_skipped": len(skip),
            "entries": entries, "total_bytes": sum(e["size_bytes"] for e in entries)}


@app.post("/api/scan")
def scan_folder():
    """Detect titles in a folder. Nothing is recorded until /api/scan/import. With background=true the scan runs
    in a thread and this returns {job}: follow it with GET /api/scan/job/<job>."""
    local_only()
    data = request.get_json(force=True) or {}
    path = data.get("path", "")
    rescan = (data.get("rescan_drive") or "").strip()   # rescanning a drive: compare with what it holds now
    all_subs = bool(data.get("all_subs"))               # rescan: check subtitles of unchanged titles too
    if not path.strip():
        abort(400, "Choose a folder to scan")
    if not data.get("background"):
        try:
            return jsonify(run_scan(path, rescan, all_subs=all_subs))
        except ValueError as e:
            abort(400, str(e))
        except LookupError as e:
            abort(404, str(e))
    import time
    import uuid
    job_id = uuid.uuid4().hex[:12]
    job = {"id": job_id, "running": True, "done": 0, "total": 0, "percent": 0, "phase": "read",
           "label": "Starting", "current": None, "path": path, "started": time.time(), "vault": db.in_vault()}
    with SCAN_LOCK:
        for k in [k for k, j in SCAN_JOBS.items() if not j["running"] and time.time() - j["started"] > 3600]:
            SCAN_JOBS.pop(k)                      # forget finished scans after an hour
        SCAN_JOBS[job_id] = job

    def work():
        try:
            result = run_scan(path, rescan, job, all_subs)
            with SCAN_LOCK:
                job.update(running=False, percent=100, label="Done", result=result)
        except ScanCancelled:
            with SCAN_LOCK:
                job.update(running=False, cancelled=True, label="Stopped", error="The scan was stopped.")
        except (ValueError, LookupError) as e:
            with SCAN_LOCK:
                job.update(running=False, error=str(e))
        except Exception as e:                    # never leave the page waiting on a dead thread
            with SCAN_LOCK:
                job.update(running=False, error=f"The scan stopped with an error: {e}")
    threading.Thread(target=contextvars.copy_context().run, args=(work,), daemon=True).start()
    return jsonify({"job": job_id})


@app.route("/api/scan/job/<job_id>", methods=["GET", "DELETE"])
def scan_job(job_id):
    """What a background scan is doing: {running, phase, label, done, total, current, percent, elapsed} and,
    when it has finished, result (as POST /api/scan returns it) or error. DELETE stops it."""
    import time
    with SCAN_LOCK:
        job = SCAN_JOBS.get(job_id)
        if job and job.get("vault") != db.in_vault():
            job = None
        if not job:
            abort(404, "This scan is not known (the server restarted?). Scan again.")
        if request.method == "DELETE":
            job["cancel"] = True
        out = {k: v for k, v in job.items() if k != "result"}
        out["elapsed"] = round(time.time() - job["started"], 1)
        if not job["running"] and "result" in job:
            out["result"] = job["result"]
    return jsonify(out)


def add_language_and_subs(entries, progress=None, cancelled=None):
    """Language and subtitles for each scanned title: the language code and NoSub written after the year in the
    folder name, and English subtitles found inside the video or next to it (subtitles.check_entry).
    cancelled() is asked before every file, so Stop works inside a title with many files; a short pause per
    file leaves the server time to answer other pages while a big scan runs."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    import time

    def tick():
        if cancelled and cancelled():
            raise ScanCancelled()
        time.sleep(0.005)

    def one(e):
        try:
            return subtitles.check_entry(e, tick)
        except ScanCancelled:
            raise
        except Exception:          # an unreadable file never stops a scan
            return None

    checks = [None] * len(entries)
    with ThreadPoolExecutor(8) as pool:
        futures = {pool.submit(one, e): i for i, e in enumerate(entries)}
        try:
            for n, f in enumerate(as_completed(futures)):
                i = futures[f]
                checks[i] = f.result()
                if progress:
                    progress(n + 1, len(entries), entries[i]["name"])
        except ScanCancelled:
            for f in futures:
                f.cancel()
            raise
    for e, chk in zip(entries, checks):
        try:
            episodes.files_for_entry(e, chk)      # a season: each episode file, its quality and subtitles
        except Exception:
            pass
        lang, nosub = scanner.name_flags(e["name"].split(" / ")[0])
        e["audio"] = lang
        e["sub_status"] = chk["status"] if chk else None
        e["sub_langs"] = sorted(set((chk or {}).get("inside", [])) | set((chk or {}).get("outside", [])) - {"?"})
        if chk and chk["status"] in ("english", "partly"):
            e["subtitle"] = "EN"            # found: wins over a NoSub left in the name
        elif nosub:
            e["subtitle"] = "NoSub"
        else:
            e["subtitle"] = None


@app.post("/api/scan/import")
def scan_import():
    """Record confirmed scan entries on a drive: {drive, entries: [{title, year, kind, ...}]}.

    Rescan of a drive: entries may carry match_id (a title already on that drive), which is updated in
    place, keeping its IMDb match, poster, collection, action plan and notes; remove_ids lists titles of
    that drive the scan did not find and that should be deleted from the catalogue."""
    data = request.get_json(force=True) or {}
    drive = (data.get("drive") or "").strip()
    if not drive:
        abort(400, "Choose the drive to record these titles on")
    entries = data.get("entries") or []
    remove_ids = [int(i) for i in data.get("remove_ids") or []]
    if not entries and not remove_ids:
        abort(400, "Nothing selected")
    fields = ["title", "year", "kind", "quality", "container", "remark", "size_bytes", "subtitle", "audio",
              "collection", "note", "season", "episodes"]
    rows_in = []
    for e in entries:
        item = clean_payload({k: e.get(k) for k in fields if k in e})
        if not item.get("title"):
            abort(400, "Every selected row needs a title")
        item.setdefault("kind", "movie")
        # What the scan found on disk, kept as found so a wrong guess can be traced back.
        for k, src in (("scan_path", "path"), ("scan_name", "name"), ("scan_file", "main_file")):
            v = e.get(src)
            item[k] = str(v)[:1000] if v else None
        files = episodes.clean_files(e.get("files"))
        if files:
            item["files"] = files
        rows_in.append((item, e.get("match_id"), bool(e.get("retitle")), bool(e.get("rekind"))))
    local = os.environ.get("CINEVAULT_ALLOW_REMOTE_SCAN") == "1" or \
        request.remote_addr in ("127.0.0.1", "::1", "::ffff:127.0.0.1")
    if not data.get("background"):
        return jsonify(run_import(drive, rows_in, remove_ids, data, local))
    import time
    import uuid
    job_id = uuid.uuid4().hex[:12]
    job = {"id": job_id, "running": True, "done": 0, "total": len(rows_in), "percent": 0, "phase": "open",
           "label": IMPORT_PHASES["open"][2], "current": None, "started": time.time(), "vault": db.in_vault(),
           "import": True}
    with SCAN_LOCK:
        SCAN_JOBS[job_id] = job

    def work():
        try:
            result = run_import(drive, rows_in, remove_ids, data, local, lambda *a: _import_progress(job, *a))
            with SCAN_LOCK:
                job.update(running=False, percent=100, label="Done", result=result)
        except Exception as e:                    # never leave the page waiting on a dead thread
            with SCAN_LOCK:
                saved = job.get("phase") in ("wish", "collections")     # after the commit: the titles are recorded
                job.update(running=False, error=f"Recording stopped with an error: {e}. "
                           + ("The titles were recorded." if saved else "Nothing was changed."))
    threading.Thread(target=contextvars.copy_context().run, args=(work,), daemon=True).start()
    return jsonify({"job": job_id})


# (from %, to %, label) of the progress bar for each step of recording a scan
IMPORT_PHASES = {"open": (0, 2, "Opening the catalogue"), "record": (2, 80, "Recording titles"),
                 "remove": (80, 84, "Removing titles no longer on the drive"), "disk": (84, 87, "Marking the disk"),
                 "save": (87, 90, "Saving"), "wish": (90, 93, "Checking the wish list"),
                 "collections": (93, 100, "Naming franchises now together on one drive")}


def _import_progress(job, phase, done=0, total=0, current=None):
    lo, hi, label = IMPORT_PHASES[phase]
    with SCAN_LOCK:
        job.update(phase=phase, label=label, done=done, total=total, current=current,
                   percent=round(lo + (hi - lo) * (done / total if total else 0), 1))


def run_import(drive, rows_in, remove_ids, data, local, progress=lambda *a: None):
    """The work of /api/scan/import, reporting each step to progress(phase, done, total, current)."""
    added = updated = removed = 0
    progress("open")
    with db.connect() as conn:
        db.ensure_drive(conn, drive)
        on_drive = {r["id"] for r in conn.execute("SELECT id FROM items WHERE drive = ?", (drive,))}
        for n, (item, match_id, retitle, rekind) in enumerate(rows_in):
            if n % 5 == 0 or n == len(rows_in) - 1:
                label = item.get("title") or ""
                if item.get("season"):
                    label += f" · {'Season ' if str(item['season']).isdigit() else ''}{item['season']}"
                progress("record", n, len(rows_in), label)
            if match_id and int(match_id) in on_drive:
                # Refresh what the files say; keep what you added (kind, collection, notes, IMDb match, poster).
                keep_existing = ("collection", "note", "subtitle", "audio") + (() if rekind else ("kind",))
                old = conn.execute("SELECT i.title, t.title AS imdb_title, t.year AS imdb_year FROM items i LEFT JOIN titles t "
                                   "ON t.imdb_id = i.imdb_id WHERE i.id = ?", (int(match_id),)).fetchone() if retitle else None
                # only a pack's running number dropped ("01 - The Land Before Time"), or the new title is IMDb's with
                # its year (give or take one): the match stands. "The Villain" 1979 matched to a 2014 film does not.
                iy = re.match(r"\d{4}", str(old["imdb_year"] or "")) if old else None
                year_ok = not (iy and item.get("year")) or abs(int(iy.group()) - int(item["year"])) <= 1
                if retitle and old and year_ok and db.norm(item.get("title") or "") in {
                        db.norm(scanner.ORDER_RX.sub("", old["title"] or "")), db.norm(old["imdb_title"] or "")}:
                    retitle = False
                if retitle:
                    # The name now reads as another title: an automatic match made from the old title is
                    # looked up again (a match made by hand keeps its match).
                    conn.execute("UPDATE items SET imdb_id = CASE WHEN match_source = 'manual' THEN imdb_id END, "
                                 "meta_status = CASE WHEN match_source = 'manual' THEN meta_status ELSE 'pending' END, "
                                 "match_source = CASE WHEN match_source = 'manual' THEN match_source END, "
                                 "meta_tried_at = NULL WHERE id = ?", (int(match_id),))
                upd = {k: v for k, v in item.items() if k not in keep_existing and (v is not None or k in ("size_bytes", "scan_path", "scan_name", "scan_file", "season"))}
                # Language and subtitles: what the scan found fills a blank; English subtitles found replace NoSub,
                # and a new NoSub in the name replaces a blank. Values you typed ("EN, ID") are otherwise kept.
                sub, lang = item.get("subtitle"), item.get("audio")
                conn.execute(f"UPDATE items SET {', '.join(f'{c} = ?' for c in upd)}, scanned_at = datetime('now'), "
                             "subtitle = CASE WHEN ? IS NOT NULL AND (subtitle IS NULL OR subtitle = '' "
                             "  OR (subtitle = 'NoSub' AND ? = 'EN')) THEN ? ELSE subtitle END, "
                             "audio = COALESCE(audio, ?), "
                             # a title moved into a "[PACK] X" folder gets X as collection when it has none
                             "collection = COALESCE(NULLIF(collection, ''), ?), updated_at = datetime('now') "
                             "WHERE id = ?", list(upd.values()) + [sub, sub, sub, lang, item.get("collection"), int(match_id)])
                updated += 1
            else:
                cols = list(item) + ["drive", "source", "meta_status", "scanned_at"]
                conn.execute(f"INSERT INTO items({', '.join(cols)}) VALUES({', '.join('?' * (len(cols) - 1))}, "
                             "datetime('now'))", list(item.values()) + [drive, "scan", "pending"])
                added += 1
        stale = [i for i in remove_ids if i in on_drive]
        if stale:
            progress("remove", 0, 1, f"{len(stale)} {'title' if len(stale) == 1 else 'titles'}")
            removed = delete_items(conn, stale)
        tag = None
        if data.get("mark_disk") and data.get("path"):
            progress("disk", 0, 1, drivetag.disk_root(data["path"]))
            tag = mark_disk(conn, drive, data.get("path"), local)
        if data.get("path"):        # offered again when this drive is rescanned
            conn.execute("UPDATE drives SET last_scan_path = ? WHERE label = ?", (str(data["path"])[:1000], drive))
        progress("save")
        conn.commit()
        progress("wish")
        wish_found = wishlist.prune(conn)    # wishes this scan fulfilled leave the wish list
    progress("collections")
    collections = organize.auto_collections_quietly()    # franchises now together on one drive get their name
    return {"added": added, "updated": updated, "removed": removed, "drive": drive, "tag": tag,
            "wish_found": wish_found,
            "collections_set": [{"name": n, "drive": d, "titles": c} for n, d, c in collections]}


def mark_disk(conn, drive, path, local):
    """Write CineVault-drive.json at the root of the scanned disk, so later scans and "Open folder" recognise it.
    Returns {file, written} or {error}; a read-only disk is not an error for the import. local: the request came
    from this computer (or remote scanning is allowed)."""
    if not local:
        return {"error": "Disks are only marked from the computer running CineVault."}
    root = drivetag.disk_root(path)
    row = conn.execute("SELECT disk_id FROM drives WHERE label = ?", (drive,)).fetchone()
    disk_id = (row and row["disk_id"]) or drivetag.new_id()
    old = drivetag.read_tag(root)
    try:
        file = drivetag.write_tag(root, disk_id, drive)
    except OSError as e:
        return {"error": f"Could not write {drivetag.tag_name()} to {root}: {e.strerror or e}"}
    if old and old["id"] != disk_id:     # the disk was marked for another drive: that drive no longer owns it
        conn.execute("UPDATE drives SET disk_id = NULL WHERE disk_id = ? AND label != ?", (old["id"], drive))
    conn.execute("UPDATE drives SET disk_id = ?, last_root = ? WHERE label = ?", (disk_id, root, drive))
    return {"file": file, "written": True, "was": old.get("label") if old and old["id"] != disk_id else None}


# ---------------------------------------------------------------- metadata


def omdb_errors(fn):
    from functools import wraps

    @wraps(fn)
    def wrapper(*a, **kw):
        try:
            return fn(*a, **kw)
        except metadata.OmdbError as e:
            return jsonify({"error": str(e)}), 502
    return wrapper


@app.get("/api/omdb/search")
@omdb_errors
def omdb_search():
    with db.connect() as conn:
        key, tkey = metadata.api_key(conn), metadata.tmdb_key(conn)
    year = request.args.get("year") or None
    title = request.args.get("title") or None       # the item's own title, for an IMDb ID nobody knows yet
    results = metadata.search(key, request.args.get("q", ""), year, request.args.get("type") or None, tmdb=tkey,
                              title=title)
    if not results and year:  # retry without the year
        results = metadata.search(key, request.args.get("q", ""), None, request.args.get("type") or None, tmdb=tkey)
    return jsonify(results)


@app.post("/api/items/<int:item_id>/confirm")
def confirm_match(item_id):
    """The automatic match is right: treat it as a hand-made match, so it is no longer doubtful
    and re-checks leave it alone. Applies to every copy matched to the same IMDb entry."""
    with db.connect() as conn:
        item = load_item(conn, item_id)
        if not item["imdb_id"]:
            abort(400, "This title has no IMDb match to confirm.")
        conn.execute("UPDATE items SET match_source = 'manual', updated_at = datetime('now') "
                     "WHERE imdb_id = ? AND meta_status = 'matched'", (item["imdb_id"],))
        return jsonify(load_item(conn, item_id))


@app.get("/api/doubtful")
def list_doubtful():
    """Doubtful automatic matches, one entry per IMDb title (with how many copies share it), for reviewing
    them side by side. `likely` marks the ones whose catalogued title and year agree with IMDb's."""
    with db.connect() as conn:
        found = rows(conn.execute(
            "SELECT i.id, i.title, i.year, i.kind, i.drive, i.season, i.poster_file, i.meta_status, i.imdb_id, "
            "t.title AS imdb_title, t.year AS imdb_year, t.type AS imdb_type, t.imdb_votes, t.poster_local, "
            "t.poster_url, t.plot, t.director, COUNT(*) OVER (PARTITION BY i.imdb_id) AS copies, "
            "ROW_NUMBER() OVER (PARTITION BY i.imdb_id ORDER BY i.id) AS rn "
            "FROM items i JOIN titles t ON t.imdb_id = i.imdb_id "
            f"WHERE {metadata.suspicious_sql()} ORDER BY i.title COLLATE NOCASE, i.year"))
    out = []
    for d in found:
        if d.pop("rn") != 1:
            continue
        d["doubts"] = metadata.doubt_reasons("matched", None, d["year"], d["imdb_votes"], d["imdb_type"], d["imdb_year"])
        ry = metadata._first_year(str(d["imdb_year"] or ""))
        bare = lambda s: db.norm(re.sub(r"['’`]", "", s or ""))   # "Delias Gone" = "Delia's Gone"
        d["likely"] = (bare(d["title"]) == bare(d["imdb_title"])
                       and (not d["year"] or (ry is not None and abs(ry - d["year"]) <= 1)))
        d["poster"] = poster_src(d)
        for k in ("poster_file", "poster_local", "poster_url", "meta_status"):
            d.pop(k, None)
        out.append(d)
    return jsonify(out)


@app.post("/api/items/confirm_bulk")
def confirm_matches():
    """"Match is correct" for many titles at once: every copy sharing their IMDb entries."""
    ids = [int(x) for x in (request.get_json(force=True).get("ids") or [])]
    if not ids:
        abort(400, "Nothing to confirm.")
    with db.connect() as conn:
        marks = ",".join("?" * len(ids))
        n = conn.execute(
            "UPDATE items SET match_source = 'manual', updated_at = datetime('now') WHERE meta_status = 'matched' "
            f"AND imdb_id IN (SELECT imdb_id FROM items WHERE id IN ({marks}) AND imdb_id IS NOT NULL)", ids).rowcount
        return jsonify({"confirmed": n})


@app.post("/api/items/<int:item_id>/fetch")
@omdb_errors
def fetch_item(item_id):
    with db.connect() as conn:
        imdb_id = metadata.fetch_for_item(conn, item_id)
        item = load_item(conn, item_id)
    if not imdb_id:
        return jsonify({"error": "No match found on IMDb. Try Find match to search by another title.",
                        "item": item}), 404
    return jsonify(item)


@app.post("/api/items/<int:item_id>/match")
@omdb_errors
def match_item(item_id):
    data = request.get_json(force=True)
    imdb_id = (data.get("imdb_id") or "").strip()
    if not imdb_id:
        abort(400, "imdb_id is required")
    with db.connect() as conn:
        if not conn.execute("SELECT 1 FROM items WHERE id = ?", (item_id,)).fetchone():
            abort(404)
        metadata.refresh_title(conn, imdb_id, data.get("tmdb_id"), data.get("tmdb_type"))
        metadata.link_item(conn, item_id, imdb_id, data.get("apply_to_copies", True), source="manual")
        return jsonify(load_item(conn, item_id))


@app.post("/api/items/<int:item_id>/refresh")
@omdb_errors
def refresh_item(item_id):
    with db.connect() as conn:
        item = load_item(conn, item_id)
        if not item["imdb_id"]:
            abort(400, "This item has no IMDb match yet")
        metadata.refresh_title(conn, item["imdb_id"])
        if episodes.can_fetch(conn, item):        # a season: its episodes' ratings too
            episodes.fetch_season(conn, metadata.api_key(conn), item["imdb_id"], episodes.season_number(item))
        return jsonify(load_item(conn, item_id))


def _item_row(conn, item_id):
    r = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    if not r:
        abort(404)
    return dict(r)


@app.get("/api/items/<int:item_id>/episodes")
def item_episodes(item_id):
    """A season's episodes: the files the last scan found (or its episode range) with IMDb's episode titles,
    air dates and ratings, plus the IMDb episodes no file was found for."""
    with db.connect() as conn:
        return jsonify(episodes.view(conn, _item_row(conn, item_id)))


@app.post("/api/items/<int:item_id>/episodes/fetch")
@omdb_errors
def fetch_item_episodes(item_id):
    """Look up the season's episodes on OMDb (titles, air dates, IMDb ratings) and return the episode view."""
    with db.connect() as conn:
        item = _item_row(conn, item_id)
        if not episodes.can_fetch(conn, item):
            abort(400, "Episode ratings need a match with an IMDb series and a season number.")
        episodes.fetch_season(conn, metadata.api_key(conn), item["imdb_id"], episodes.season_number(item))
        return jsonify(episodes.view(conn, item))


@app.post("/api/items/<int:item_id>/meta_status")
def set_meta_status(item_id):
    """Drop the IMDb match: 'ignored' (not on IMDb, never fetch again) or 'pending' (fetch again later).
    With apply_to_copies, copies (same title and year, or the other seasons of a series) that share the (wrong)
    match lose it too."""
    data = request.get_json(force=True)
    status = data.get("status")
    if status not in ("pending", "ignored"):
        abort(400, "status must be pending or ignored")
    with db.connect() as conn:
        item = conn.execute("SELECT id, imdb_id, title, year, kind FROM items WHERE id = ?", (item_id,)).fetchone()
        if not item:
            abort(404)
        ids = [item_id]
        if data.get("apply_to_copies") and item["imdb_id"]:
            where, params = metadata.copies_sql(item)
            ids += [r[0] for r in conn.execute(f"SELECT id FROM items WHERE {where} AND imdb_id = ?",
                                               params + [item["imdb_id"]])]
        marks = ",".join("?" * len(ids))
        conn.execute(f"UPDATE items SET meta_status = ?, imdb_id = NULL, match_source = NULL, "
                     f"updated_at = datetime('now') WHERE id IN ({marks})", [status] + ids)
        out = load_item(conn, item_id)
        out["unmatched"] = len(ids)
        return jsonify(out)


# ---------------------------------------------------------------- posters

MAX_POSTER_BYTES = 15 * 1024 * 1024


@app.post("/api/items/<int:item_id>/poster")
def set_poster(item_id):
    """Set a poster from an uploaded file (multipart 'file') or an image URL ({url})."""
    with db.connect() as conn:
        item = conn.execute("SELECT id, imdb_id, poster_file FROM items WHERE id = ?", (item_id,)).fetchone()
        if not item:
            abort(404)
        # Matched titles share one poster across copies; unmatched items get their own.
        name = item["imdb_id"] or f"item-{item_id}"
        upload = request.files.get("file")
        if upload:
            data = upload.read(MAX_POSTER_BYTES + 1)
            if len(data) > MAX_POSTER_BYTES:
                abort(400, "The image is larger than 15 MB")
            if not (upload.mimetype or "").startswith("image/"):
                abort(400, "Choose an image file (JPG, PNG or WebP)")
            metadata.save_image_bytes(data, name)
            source = "upload"
        else:
            url = ((request.get_json(silent=True) or {}).get("url") or "").strip()
            if not url.lower().startswith(("http://", "https://")):
                abort(400, "Give an image link starting with http:// or https://")
            if not metadata.download_image(url, name):
                abort(400, "Could not download an image from that link")
            source = url
        if item["imdb_id"]:
            conn.execute("UPDATE titles SET poster_url = ?, poster_local = 1 WHERE imdb_id = ?",
                         (source, item["imdb_id"]))
            conn.execute("UPDATE items SET poster_file = NULL WHERE id = ?", (item_id,))
        else:
            conn.execute("UPDATE items SET poster_file = ? WHERE id = ?", (f"{name}.jpg", item_id))
        return jsonify(load_item(conn, item_id))


@app.delete("/api/items/<int:item_id>/poster")
@omdb_errors
def reset_poster(item_id):
    """Remove a custom poster. For a matched title, download the official poster again."""
    with db.connect() as conn:
        item = conn.execute("SELECT imdb_id, poster_file FROM items WHERE id = ?", (item_id,)).fetchone()
        if not item:
            abort(404)
        if item["poster_file"]:
            path = os.path.join(db.poster_dir(), item["poster_file"])
            if os.path.exists(path):
                os.remove(path)
            conn.execute("UPDATE items SET poster_file = NULL WHERE id = ?", (item_id,))
        elif item["imdb_id"]:
            path = metadata.poster_path(item["imdb_id"])
            if os.path.exists(path):
                os.remove(path)
            conn.execute("UPDATE titles SET poster_local = 0 WHERE imdb_id = ?", (item["imdb_id"],))
            metadata.refresh_title(conn, item["imdb_id"])
        return jsonify(load_item(conn, item_id))


@app.post("/api/metadata/recheck")
def recheck_suspicious():
    """Send doubtful automatic matches back through the (stricter) matcher."""
    with db.connect() as conn:
        if not metadata.api_key(conn):
            return jsonify({"error": "No OMDb API key set. Add one in Settings."}), 400
        if metadata.bulk.status()["running"]:
            return jsonify({"error": "Another job is running. Wait for it to finish."}), 409
        ids = [r[0] for r in conn.execute(
            "SELECT i.id FROM items i JOIN titles t ON t.imdb_id = i.imdb_id WHERE " + metadata.suspicious_sql())]
        if ids:
            conn.execute(
                f"UPDATE items SET imdb_id = NULL, meta_status = 'pending', match_source = NULL "
                f"WHERE id IN ({','.join('?' * len(ids))})", ids)
    if ids:
        metadata.bulk.start(only_ids=ids)
    return jsonify({"reset": len(ids), **metadata.bulk.status()})


@app.post("/api/posters/missing")
def posters_missing_start():
    started = metadata.bulk.start_posters()
    return jsonify({"started": started, **metadata.bulk.status()})


@app.get("/api/metadata/bulk")
def bulk_status():
    if db.in_vault():          # CineVaultX: its jav.guru look-up instead
        return jsonify(jav.fetcher.status())
    return jsonify(metadata.bulk.status())


@app.post("/api/metadata/bulk")
def bulk_start():
    data = request.get_json(silent=True) or {}
    if db.in_vault():
        started = jav.fetcher.start(drive=data.get("drive") or None, retry_not_found=bool(data.get("retry_not_found")))
        return jsonify({"started": started, **jav.fetcher.status()})
    with db.connect() as conn:
        if not metadata.api_key(conn):
            return jsonify({"error": "No OMDb API key set. Add one in Settings."}), 400
    started = metadata.bulk.start(drive=data.get("drive") or None,
                                  retry_not_found=bool(data.get("retry_not_found")))
    return jsonify({"started": started, **metadata.bulk.status()})


@app.delete("/api/metadata/bulk")
def bulk_stop():
    if db.in_vault():
        jav.fetcher.stop()
        return jsonify(jav.fetcher.status())
    metadata.bulk.stop()
    return jsonify(metadata.bulk.status())


@app.get("/api/imdb_ratings")
def imdb_ratings_status():
    return jsonify(imdbratings.status())


@app.post("/api/imdb_ratings")
def imdb_ratings_start():
    """Download IMDb's ratings file now (if newer) and store every catalogued title's rating."""
    started = imdbratings.start(force=True)
    return jsonify({"started": started, **imdbratings.status()})


# ---------------------------------------------------------------- settings & export


@app.get("/api/settings")
def get_settings():
    with db.connect() as conn:
        key = db.get_setting(conn, "omdb_api_key") or ""
        tkey = db.get_setting(conn, "tmdb_api_key") or ""
        subs = subsearch.settings(conn)
        tailnet = db.get_setting(conn, "tailnet") or TAILNET
    import socket
    port = request.environ.get("SERVER_PORT") or os.environ.get("CINEVAULT_PORT") or "5000"
    return jsonify({
        "tmdb_api_key_set": bool(tkey or os.environ.get("TMDB_API_KEY")),
        "tmdb_api_key_hint": (tkey[:2] + "…" + tkey[-2:]) if len(tkey) > 4 else "",
        "tmdb_from_env": bool(os.environ.get("TMDB_API_KEY")),
        "omdb_api_key_set": bool(key or os.environ.get("OMDB_API_KEY")),
        "omdb_api_key_hint": (key[:2] + "…" + key[-2:]) if len(key) > 4 else "",
        "omdb_from_env": bool(os.environ.get("OMDB_API_KEY")),
        "opensubtitles_key_set": bool(subs["key"]),
        "opensubtitles_key_hint": (subs["key"][:2] + "…" + subs["key"][-2:]) if len(subs["key"] or "") > 4 else "",
        "opensubtitles_from_env": bool(os.environ.get("OPENSUBTITLES_API_KEY")),
        "opensubtitles_user": subs["user"] or "",
        "subtitle_langs": subsearch.LANGS,
        "tailnet": tailnet,
        "port": port,
        "phone_url": f"https://{socket.gethostname().lower()}.{tailnet}.ts.net/m/",
    })


@app.put("/api/settings")
@omdb_errors
def put_settings():
    data = request.get_json(force=True)
    if "omdb_api_key" in data:
        key = (data.get("omdb_api_key") or "").strip()
        if key and not metadata.test_key(key):
            return jsonify({"error": "OMDb did not accept that key"}), 400
        with db.connect() as conn:
            db.set_setting(conn, "omdb_api_key", key or None)
    if "tmdb_api_key" in data:
        key = (data.get("tmdb_api_key") or "").strip()
        if key and not metadata.test_tmdb_key(key):
            return jsonify({"error": "TMDB did not accept that key"}), 400
        with db.connect() as conn:
            db.set_setting(conn, "tmdb_api_key", key or None)
    if any(k in data for k in ("opensubtitles_api_key", "opensubtitles_user", "opensubtitles_password")):
        with db.connect() as conn:
            cfg = subsearch.settings(conn)
        if "opensubtitles_api_key" in data:
            cfg["key"] = (data.get("opensubtitles_api_key") or "").strip() or cfg["key"]
        if "opensubtitles_user" in data:
            cfg["user"] = (data.get("opensubtitles_user") or "").strip() or None
            cfg["password"] = data.get("opensubtitles_password") or (cfg["password"] if cfg["user"] else None)
        if cfg["key"]:
            try:
                subsearch.test(cfg)
            except subsearch.SubtitleError as e:
                return jsonify({"error": str(e)}), 400
        with db.connect() as conn:
            if "opensubtitles_api_key" in data and not os.environ.get("OPENSUBTITLES_API_KEY"):
                db.set_setting(conn, "opensubtitles_api_key", cfg["key"])
            if "opensubtitles_user" in data:
                db.set_setting(conn, "opensubtitles_user", cfg["user"])
                db.set_setting(conn, "opensubtitles_password", cfg["password"] if cfg["user"] else None)
    return get_settings()


@app.get("/api/export.xlsx")
def export_xlsx():
    import openpyxl
    from openpyxl.styles import Font

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "HDD"
    headers = ["No", "Movie Title", "Year", "Kind", "Quality", "Type", "Remark", "Size", "Audio", "Subtitle",
               "Collection", "Note", "Disc ID", "Action Plan", "IMDb ID", "IMDb Rating", "Rotten Tomatoes",
               "Metascore", "Genre", "Director"]
    ws.append(headers)
    for c in ws[1]:
        c.font = Font(bold=True)
    with db.connect() as conn:
        for n, r in enumerate(conn.execute(
                "SELECT i.*, t.imdb_rating, t.rt_rating, t.metascore, t.genre, t.director "
                "FROM items i LEFT JOIN titles t ON t.imdb_id = i.imdb_id "
                "ORDER BY i.drive, i.title COLLATE NOCASE"), start=1):
            ws.append([n, r["title"], r["year"], r["kind"], r["quality"], r["container"], r["remark"],
                       r["size_bytes"], r["audio"], r["subtitle"], r["collection"], r["note"], r["drive"],
                       r["action_plan"], r["imdb_id"], r["imdb_rating"],
                       f"{r['rt_rating']}%" if r["rt_rating"] is not None else None,
                       r["metascore"], r["genre"], r["director"]])
    ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    name = f"CineVault-{datetime.now():%Y%m%d}.xlsx"
    return send_file(buf, as_attachment=True, download_name=name,
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@app.after_request
def no_api_cache(resp):
    # The catalogue changes all the time: never let a browser reuse an old API answer.
    if request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


# ---------------------------------------------------------------- mobile page (/m/): play titles on connected drives

M_KINDS = ("movie", "series", "anime", "short", "documentary")
TAILNET = "halfbeak-clownfish"          # the Tailscale network name: https://<server>.<tailnet>.ts.net (setting "tailnet")


@app.route("/m")
def mobile_redirect():
    from flask import redirect
    return redirect("/m/")


@app.route("/m/")
def mobile_page():
    return send_from_directory(os.path.join(app.static_folder, "m"), "index.html", max_age=0)


@app.route("/m/<path:name>")
def mobile_file(name):
    resp = send_from_directory(os.path.join(app.static_folder, "m"), name, max_age=0)
    if name == "sw.js":
        resp.headers["Service-Worker-Allowed"] = "/m/"
    return resp


def _vault_drives():
    """CineVaultX's drives (label, last_root), read from its database without unlocking it."""
    path = os.path.join(db.VAULT_DIR, "cinevault.db")
    if not os.path.exists(path):
        return []
    with db.connect(path) as conn:
        return [dict(r) for r in conn.execute("SELECT label, last_root FROM drives")]


def is_vault_disk(root, vault_drives=None):
    """Whether the disk or share at root belongs to CineVaultX: it carries CineVaultX's tag, its volume name is a
    CineVaultX drive's label, or it is the share a CineVaultX drive was last seen at. The phone page never serves
    anything from such a disk, even titles the normal catalogue records there."""
    if not root:
        return False
    if os.path.exists(os.path.join(root, drivetag.VAULT_TAG_NAME)):
        return True
    vds = _vault_drives() if vault_drives is None else vault_drives
    if not vds:
        return False
    key = lambda r: os.path.normcase((r or "").rstrip("\\/"))
    if root.startswith(("\\\\", "//")) and key(root) in {key(d["last_root"]) for d in vds if d["last_root"]}:
        return True
    name = (scanner.volume_label(root) or "").lower()
    return bool(name) and name in {d["label"].lower() for d in vds}


def _mounted_labels(phone=False):
    with db.connect() as conn:
        drives = [dict(r) for r in conn.execute("SELECT label, disk_id, last_root FROM drives WHERE media = 'hdd'")]
    mounted = drivetag.mounted_drives(drives)
    if phone and not db.in_vault():          # CineVaultX's disks stay off the normal phone page
        vds = _vault_drives()
        mounted = {label: root for label, root in mounted.items() if not is_vault_disk(root, vds)}
    return mounted


@app.get("/api/m/titles")
def mobile_titles():
    """Titles on drives connected now (found by a folder scan), one entry per film (all its copies) or series (all
    its seasons): {titles: [...], drives: [labels]}."""
    local_only("Streaming")
    mounted = _mounted_labels(phone=True)
    if not mounted:
        return jsonify({"titles": [], "drives": []})
    marks = ",".join("?" * len(mounted))
    kinds = M_KINDS + (("jav",) if db.in_vault() else ())
    with db.connect() as conn:
        rs = conn.execute(
            SERIES_WITH + f"SELECT i.id, i.title, i.year, i.kind, i.season, i.episodes, i.quality, i.remark, i.drive, "
            "i.audio, i.subtitle, i.imdb_id, i.created_at, norm(i.title) AS n, " + SERIES_KEY + " AS skey, "
            "t.title AS imdb_title, t.year AS imdb_year, t.imdb_rating, t.genre, t.runtime, "
            "t.poster_local, t.poster_url, i.poster_file "
            "FROM items i LEFT JOIN titles t ON t.imdb_id = i.imdb_id" + SERIES_JOIN +
            f" WHERE i.drive IN ({marks}) AND i.scan_path IS NOT NULL AND i.kind IN ({','.join('?' * len(kinds))})",
            list(mounted) + list(kinds)).fetchall()
    groups = {}
    for r in rs:
        d = dict(r)
        key = ("s:" + d["skey"]) if db.is_series(d["kind"]) else \
            ("f:" + (d["imdb_id"] or f"{d['n']}|{d['year']}"))
        g = groups.get(key)
        if not g:
            g = groups[key] = {"key": key, "kind": d["kind"], "title": d["imdb_title"] or d["title"],
                               "year": d["imdb_year"] or d["year"], "rating": d["imdb_rating"], "genre": d["genre"],
                               "runtime": d["runtime"], "poster": None, "added": d["created_at"], "copies": [],
                               "langs": set(), "subs": False}
        g["poster"] = g["poster"] or poster_src(d)
        g["added"] = max(g["added"] or "", d["created_at"] or "")
        if d["audio"]:
            g["langs"].add(d["audio"])
        if d["subtitle"] and "EN" in d["subtitle"].upper().replace("NOSUB", ""):
            g["subs"] = True
        g["copies"].append({"id": d["id"], "season": d["season"], "episodes": d["episodes"], "quality": d["quality"],
                            "remark": d["remark"], "drive": d["drive"]})
    out = []
    for g in groups.values():
        g["langs"] = sorted(g["langs"])
        g["copies"].sort(key=lambda c: (int(c["season"]) if str(c["season"] or "").isdigit() else 999,
                                        c["episodes"] or "", c["quality"] or ""))
        out.append(g)
    out.sort(key=lambda g: (db.norm(re.sub(r"^(the|a|an) ", "", (g["title"] or "").lower())), str(g["year"] or "")))
    return jsonify({"titles": out, "drives": sorted(mounted)})


def _m_item(item_id):
    with db.connect() as conn:
        item = load_item(conn, item_id)
        loc = item_location(conn, item_id)
    if not loc.get("exists") or (not db.in_vault() and is_vault_disk(loc.get("root"))):
        abort(404, loc.get("error") or "The title's folder was not found")
    return item, loc["path"]


def _m_video(item, path, n):
    videos = subsearch.item_videos(item, path)
    if not 0 <= n < len(videos):
        abort(404, "No such video")
    return videos[n], subsearch.video_path(path, videos[n]["file"])


@app.get("/api/m/item/<int:item_id>")
def mobile_item(item_id):
    """One copy (film) or season: details and its videos, each with what can play it."""
    local_only("Streaming")
    item, path = _m_item(item_id)
    videos = subsearch.item_videos(item, path)
    xq = _m_xq()
    from concurrent.futures import ThreadPoolExecutor
    fulls = [subsearch.video_path(path, v["file"]) for v in videos]
    with ThreadPoolExecutor(6) as pool:
        infos = list(pool.map(stream.probe, fulls))
    out = []
    from urllib.parse import quote
    for n, (v, full, info) in enumerate(zip(videos, fulls, infos)):
        name = os.path.basename(full)
        a = stream.main_audio(info)
        files = [{**s, "url": f"/api/m/subs/{item_id}/{n}/{quote(s['file'])}.vtt{xq}",
                  "raw": f"/api/m/subfile/{item_id}/{n}/{quote(s['file'])}{xq}"} for s in stream.text_subs(full, v["subs"])]
        inner = stream.inner_subs(info)
        inside = [{**s, "inner": True, "url": f"/api/m/isubs/{item_id}/{n}/{s['track']}.vtt{xq}", "raw": None,
                   "ready": stream.inner_state(full, s["track"])["ready"]} for s in inner if s["text"]]
        # English first, a file next to the video before a track inside it (a file is usually added on purpose)
        subs = sorted(files + inside, key=lambda s: (s["forced"], s["lang"] != "en", bool(s.get("inner"))))
        first = next((s for s in subs if not s["forced"]), None)
        if first and first.get("inner") and n < 3:
            stream.prepare_inner(full, first["track"])    # usually read by the time Play is pressed
        out.append({"n": n, "file": v["file"], "name": name, "size": v["size"], "season": v["season"],
                    "episode": v["episode"], "format": stream.describe(info), "container": info["container"],
                    "video": info["video"], "height": info["height"], "audio": a and a["codec"],
                    "video_name": stream.NAMES.get(info["video"], info["video"]),
                    "audio_name": a and stream.NAMES.get(a["codec"], a["codec"]),
                    "audio_tracks": len(info["audio"]),
                    "cast": stream.cast_verdict(info), "cast_hevc": stream.cast_verdict(info, hevc=True),
                    "stream": f"/api/m/stream/{item_id}/{n}/{quote(name)}{xq}",
                    "subs": subs, "picture_subs": sum(1 for s in inner if not s["text"])})
    meta = item.get("meta") or {}
    return jsonify({"id": item["id"], "title": meta.get("title") or item["title"], "year": meta.get("year") or item["year"],
                    "kind": item["kind"], "season": item["season"], "episodes": item["episodes"],
                    "quality": item["quality"], "remark": item["remark"], "drive": item["drive"],
                    "poster": item.get("poster"), "plot": meta.get("plot"), "rating": meta.get("imdb_rating"),
                    "runtime": meta.get("runtime"), "genre": meta.get("genre"), "actors": meta.get("actors"),
                    "director": meta.get("director"), "imdb_id": item.get("imdb_id"), "videos": out})


def _m_xq():
    """In CineVaultX the phone's player, VLC and the Chromecast open these addresses without the page's header:
    they carry the token instead."""
    from urllib.parse import quote
    return f"?x={quote(vault_token())}" if db.in_vault() else ""


def _cors(resp):
    resp.headers["Access-Control-Allow-Origin"] = "*"          # the Chromecast fetches from Google's receiver page
    resp.headers["Access-Control-Expose-Headers"] = "Content-Length, Content-Range, Accept-Ranges"
    return resp


@app.route("/api/m/stream/<int:item_id>/<int:n>", methods=["GET", "HEAD"])
@app.route("/api/m/stream/<int:item_id>/<int:n>/<path:name>", methods=["GET", "HEAD"])
def mobile_stream(item_id, n, name=None):
    """The video file itself, with Range support for seeking. Nothing is converted."""
    local_only("Streaming")
    item, path = _m_item(item_id)
    v, full = _m_video(item, path, n)
    ext = os.path.splitext(full)[1].lower()
    resp = send_file(full, mimetype=stream.MIME.get(ext, "application/octet-stream"), conditional=True,
                     download_name=os.path.basename(full), max_age=0)
    resp.headers["Content-Disposition"] = "inline"
    return _cors(resp)


def _m_sub(item_id, n, name):
    item, path = _m_item(item_id)
    v, full = _m_video(item, path, n)
    if name not in v["subs"]:
        abort(404, "No such subtitle")
    return os.path.join(os.path.dirname(full), name)


@app.get("/api/m/subs/<int:item_id>/<int:n>/<path:name>.vtt")
def mobile_subs(item_id, n, name):
    """A subtitle next to the video as WebVTT, for the browser player and the Chromecast."""
    local_only("Streaming")
    sub = _m_sub(item_id, n, name)
    from flask import Response
    try:
        text = stream.to_vtt(sub)
    except OSError as e:
        abort(404, str(e))
    return _cors(Response(text, mimetype="text/vtt"))


def _m_inner(item_id, n, track):
    item, path = _m_item(item_id)
    v, full = _m_video(item, path, n)
    if not any(s["track"] == track and s["text"] for s in stream.inner_subs(stream.probe(full))):
        abort(404, "No such subtitle track")
    return full


@app.get("/api/m/isubs/<int:item_id>/<int:n>/<int:track>.vtt")
def mobile_inner_subs(item_id, n, track):
    """A text subtitle track inside the video (MKV) as WebVTT. The first request reads it out of the file, which
    takes up to a minute or two for files whose index does not list subtitle lines; then it is cached."""
    local_only("Streaming")
    full = _m_inner(item_id, n, track)
    from flask import Response
    try:
        cues = stream.inner_cues(full, track)
    except (OSError, ValueError, EOFError) as e:
        abort(404, f"Could not read the subtitles: {e}")
    return _cors(Response(stream.cues_to_vtt(cues), mimetype="text/vtt"))


@app.get("/api/m/isubs/<int:item_id>/<int:n>/<int:track>/state")
def mobile_inner_subs_state(item_id, n, track):
    """Whether a track inside the video is read yet, and how far the reading is."""
    local_only("Streaming")
    return jsonify(stream.inner_state(_m_inner(item_id, n, track), track))


@app.get("/api/m/subfile/<int:item_id>/<int:n>/<path:name>")
def mobile_subfile(item_id, n, name):
    """A subtitle file as it is (for VLC)."""
    local_only("Streaming")
    return _cors(send_file(_m_sub(item_id, n, name), mimetype="application/x-subrip", max_age=0))


@app.get("/api/m/playlist/<int:item_id>.m3u")
def mobile_playlist(item_id):
    """A season (or a title with several videos) as an M3U playlist for VLC, with each episode's subtitle.
    ?base= is the address the phone uses (Tailscale's https name or the home address)."""
    local_only("Streaming")
    from urllib.parse import quote
    from flask import Response
    base = (request.args.get("base") or request.host_url).rstrip("/")
    if not re.fullmatch(r"https?://[\w.\-:\[\]]+", base):
        abort(400, "Bad base address")
    item, path = _m_item(item_id)
    videos, main = main_videos(item, path)
    xq = _m_xq()
    lines = ["#EXTM3U"]
    for n, v in enumerate(videos):
        if v not in main:
            continue                                   # trailers, extras
        full = subsearch.video_path(path, v["file"])
        name = os.path.basename(full)
        label = f"{item['title']} S{int(v['season'] or item.get('season') or 0):02d}E{v['episode']:02d}" \
            if v["episode"] is not None and str(v["season"] or item.get("season") or "0").isdigit() else name
        lines.append(f"#EXTINF:-1,{label}")
        subs = stream.text_subs(full, v["subs"])
        if subs:
            lines.append(f"#EXTVLCOPT:input-slave={base}/api/m/subfile/{item_id}/{n}/{quote(subs[0]['file'])}{xq}")
        lines.append(f"{base}/api/m/stream/{item_id}/{n}/{quote(name)}{xq}")
    resp = _cors(Response("\n".join(lines) + "\n", mimetype="audio/x-mpegurl"))
    if request.args.get("download"):
        # the library's "Play in VLC" on another computer: a file the browser saves and VLC opens
        title = re.sub(r'[\\/:*?"<>|]+', " ", item["title"] or "video").strip()
        if item.get("season"):
            title += f" S{item['season']}"
        resp.headers["Content-Disposition"] = f'attachment; filename="{quote(title)}.m3u"; ' \
                                              f"filename*=UTF-8''{quote(title)}.m3u"
    return resp


@app.get("/api/m/config")
def mobile_config():
    """Where a Chromecast on the home network reaches this server: http://<home address>:<port>."""
    local_only("Streaming")
    port = request.environ.get("SERVER_PORT") or os.environ.get("CINEVAULT_PORT") or "5000"
    lan = stream.lan_addresses()
    return jsonify({"lan": [f"http://{a}:{port}" for a in lan], "cast_base": f"http://{lan[0]}:{port}" if lan else None,
                    "secure": request.is_secure or request.headers.get("X-Forwarded-Proto") == "https"})


@app.errorhandler(400)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(409)
def json_error(e):
    if request.path.startswith("/api/"):
        return jsonify({"error": e.description}), e.code
    return e


db.init_db()

# ---------------------------------------------------------------- update and restart
#
# `python app.py` runs a small supervisor that starts the real server as a child process. The child
# exits with RESTART_CODE to ask for a restart, and the supervisor starts it again, now running the code
# that `git pull` fetched. A scheduled task keeps seeing one long-running process.

APP_DIR = os.path.dirname(os.path.abspath(__file__))
RESTART_CODE = 75
SUPERVISED = os.environ.get("CINEVAULT_SUPERVISED") == "1"
STARTED = datetime.now().isoformat(timespec="seconds")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def run_cmd(args, timeout=120):
    """Run a command in the app folder. Returns (exit code, combined output)."""
    try:
        r = subprocess.run(args, cwd=APP_DIR, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, creationflags=NO_WINDOW)     # git writes UTF-8 ("→" in a subject)
    except FileNotFoundError:
        return 127, f"{args[0]} was not found. Is it installed and on the PATH?"
    except subprocess.TimeoutExpired:
        return 124, f"{' '.join(args)} did not finish within {timeout} seconds."
    return r.returncode, (r.stdout + r.stderr).strip()


def version_info():
    code, out = run_cmd(["git", "log", "-1", "--format=%h%x09%cI%x09%s"], timeout=15)
    info = {"git": code == 0, "supervised": SUPERVISED, "started": STARTED,
            "python": sys.version.split()[0], "remote_allowed": os.environ.get("CINEVAULT_ALLOW_REMOTE_SCAN") == "1"}
    if code == 0 and out:
        commit, date, subject = (out.split("\t") + ["", "", ""])[:3]
        info.update(commit=commit, date=date, subject=subject)
        info["branch"] = run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"], timeout=15)[1]
        code, count = run_cmd(["git", "rev-list", "--count", "HEAD"], timeout=15)
        info["build"] = int(count) if code == 0 and count.isdigit() else None
    else:
        info["error"] = out
    return info


def schedule_restart():
    # Let the HTTP response go out first, then end this process; the supervisor starts a fresh one.
    threading.Timer(1.0, lambda: os._exit(RESTART_CODE)).start()


@app.get("/api/system")
def system_info():
    return jsonify(version_info())


def _git_log(rev_range, limit=100):
    code, out = run_cmd(["git", "log", f"-{limit}", "--format=%h%x09%cI%x09%s", rev_range], timeout=20)
    if code:
        return None
    return [dict(zip(("commit", "date", "subject"), (line.split("\t") + ["", ""])[:3]))
            for line in out.splitlines() if line.strip()]


@app.get("/api/system/changelog")
def system_changelog():
    """What changed in CineVault: {commits: [{commit, date, subject, build}]} for the running version, newest
    first. With check=1 it also downloads what is new on GitHub (git fetch, nothing is applied) and lists it
    as pending: the changes "Update and restart server" would bring."""
    commits = _git_log("HEAD")
    if commits is None:
        abort(400, "This copy of CineVault is not a git checkout, so there is no change log.")
    code, count = run_cmd(["git", "rev-list", "--count", "HEAD"], timeout=15)
    top = int(count) if code == 0 and count.isdigit() else None
    for i, c in enumerate(commits):
        c["build"] = top - i if top else None
    out = {"commits": commits, "pending": None}
    if request.args.get("check") == "1":
        code, msg = run_cmd(["git", "fetch", "--quiet"], timeout=60)
        if code:
            out["fetch_error"] = msg or f"git fetch failed (exit code {code})"
        else:
            pending = _git_log("HEAD..@{u}") or []
            for i, c in enumerate(pending):
                c["build"] = top + len(pending) - i if top else None
            out["pending"] = pending
    return jsonify(out)


# The update runs in a background thread; the page polls GET /api/system/update for its progress.
UPDATE = {"running": False}
UPDATE_LOCK = threading.Lock()
GIT_PROGRESS_RX = re.compile(r"(Counting|Compressing|Receiving|Resolving) (?:objects|deltas):\s+(\d+)%")


def _update_state(**kw):
    with UPDATE_LOCK:
        UPDATE.update(kw)


def _git_fetch_with_progress(log):
    """git fetch --progress, turning git's percentages into 10..60 % of the update."""
    weights = {"Counting": (0, 5), "Compressing": (5, 10), "Receiving": (10, 45), "Resolving": (45, 50)}
    try:
        proc = subprocess.Popen(["git", "fetch", "--progress"], cwd=APP_DIR, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
    except FileNotFoundError:
        return 127, "git was not found. Is it installed and on the PATH?"
    out, buf = [], b""
    while True:
        chunk = proc.stdout.read(64)
        if not chunk:
            break
        buf += chunk
        parts = re.split(rb"[\r\n]", buf)
        buf = parts.pop()
        for raw in parts:
            line = raw.decode("utf-8", "replace").strip()
            m = GIT_PROGRESS_RX.search(line)
            if m:
                lo, hi = weights[m.group(1)]
                _update_state(percent=10 + lo + (hi - lo) * int(m.group(2)) / 100)
                if "done" in line:
                    out.append(line)
            elif line:
                out.append(line)
    if buf.strip():
        out.append(buf.decode("utf-8", "replace").strip())
    try:
        code = proc.wait(timeout=180)
    except subprocess.TimeoutExpired:
        proc.kill()
        return 124, "git fetch did not finish within 3 minutes."
    return code, "\n".join(out)


def _run_update(force=False):
    log = []

    def publish():
        _update_state(output="\n".join(log).strip())

    def cmd(args, timeout=60, runner=None):
        """Run one command, showing it in the log before it starts and its output when it ends."""
        shown = ["python" if a == sys.executable else a for a in args]
        log.append(("\n" if log else "") + "$ " + " ".join(shown))
        publish()
        code, out = runner() if runner else run_cmd(args, timeout=timeout)
        if out:
            log.append(out)
        if code:
            log.append(f"(exit code {code})")
        publish()
        return code, out

    def fail(msg, **kw):
        _update_state(running=False, done=True, ok=False, label=msg, output="\n".join(log).strip(), **kw)

    try:
        _update_state(step="check", label="Checking the current version", percent=3)
        code, before = cmd(["git", "rev-parse", "HEAD"], timeout=15)
        if code:
            return fail("This copy of CineVault is not a git checkout, so it cannot update itself.")

        _update_state(step="download", label="Downloading the latest version from GitHub", percent=10)
        code, _ = cmd(["git", "fetch", "--progress"], runner=lambda: _git_fetch_with_progress(log))
        if code:
            return fail("Downloading the update failed. See the commands below.")

        _update_state(step="apply", label="Applying the update", percent=62)
        code, _ = cmd(["git", "merge", "--ff-only", "@{u}"])
        if code:
            return fail("The update could not be applied (local changes on this computer?). See the commands below.")
        after = cmd(["git", "rev-parse", "HEAD"], timeout=15)[1]
        if after == before:
            return _update_state(running=False, done=True, ok=True, updated=False, percent=100,
                                 label="CineVault is already up to date", output="\n".join(log).strip())

        changes = cmd(["git", "log", "--format=%s", f"{before[:7]}..{after[:7]}"], timeout=15)[1]
        changed_files = cmd(["git", "diff", "--name-only", before[:7], after[:7]], timeout=15)[1].split()
        _update_state(changes=[c for c in changes.splitlines() if c.strip()], updated=True, percent=70)
        if "requirements.txt" in changed_files:
            _update_state(step="install", label="Installing new libraries", percent=72)
            pip = [sys.executable, "-m", "pip", "install", "-r", "requirements.txt"]
            if sys.prefix == sys.base_prefix:     # not a virtual environment: install for this user
                pip.insert(4, "--user")
            code, _ = cmd(pip, timeout=600)
            if code:
                return fail("Installing the new libraries failed, so the server was not restarted.")
        else:
            log.append("\nrequirements.txt did not change: no libraries to install.")

        if SUPERVISED and not force and _move_running():     # a move started while updating: leave it be
            log.append("\nFiles are being moved (Organize → Move files), so the server was not restarted.")
            _update_state(running=False, done=True, ok=True, restarting=False, percent=100,
                          label="Updated. Restart the server when the move has finished to use the new version.",
                          output="\n".join(log).strip())
        elif SUPERVISED:
            log.append("\nRestarting the server…")
            _update_state(running=False, done=True, ok=True, restarting=True, step="restart", percent=85,
                          label="Restarting the server", output="\n".join(log).strip())
            schedule_restart()
        else:
            _update_state(running=False, done=True, ok=True, restarting=False, percent=100,
                          label="Updated. Restart CineVault by hand to use the new version.", output="\n".join(log).strip())
    except Exception as e:     # never leave the page waiting on a dead thread
        log.append(f"Error: {e}")
        fail(f"The update stopped with an error: {e}")


@app.get("/api/system/update")
def system_update_status():
    with UPDATE_LOCK:
        return jsonify(dict(UPDATE))


def _move_running():
    """What Organize → Move files is doing, when it is: {title, queued, percent}; else None. A restart stops it."""
    s = mover.job.status()
    if not s.get("running") or not (s.get("current") or s.get("queue")):
        return None
    total = s.get("total_bytes") or 0
    return {"title": (s.get("current") or {}).get("name"), "queued": len(s.get("queue") or []),
            "percent": round(100 * (s.get("done_bytes") or 0) / total) if total else None}


def _refuse_during_move(what):
    """409 with the move's details unless the request says force: the page asks the user first."""
    if (request.get_json(silent=True) or {}).get("force"):
        return None
    move = _move_running()
    if not move:
        return None
    return jsonify({"error": f"Files are being moved (Organize → Move files). {what} would stop the move.",
                    "move": move}), 409


@app.post("/api/system/update")
def system_update():
    """Start the update: git fetch + fast-forward, install requirements if they changed, restart.
    While files are being moved it answers 409 with the move, unless {force: true}."""
    local_only("Updating the server")
    busy = _refuse_during_move("Updating restarts the server, which")
    if busy:
        return busy
    force = bool((request.get_json(silent=True) or {}).get("force"))
    with UPDATE_LOCK:
        if UPDATE.get("running"):
            abort(409, "An update is already running.")
        UPDATE.clear()
        UPDATE.update(running=True, done=False, ok=None, updated=False, restarting=False, changes=[],
                      step="check", label="Starting the update", percent=0, output="")
    threading.Thread(target=_run_update, args=(force,), daemon=True).start()
    return system_update_status()


@app.post("/api/system/restart")
def system_restart():
    local_only("Restarting the server")
    if not SUPERVISED:
        abort(400, "This server was not started with `python app.py`, so it cannot restart itself. Restart it by hand.")
    busy = _refuse_during_move("Restarting")
    if busy:
        return busy
    schedule_restart()
    return jsonify({"restarting": True})


def watch_parent(pid):
    """End this server when its supervisor goes away (e.g. the scheduled task was stopped)."""
    if sys.platform == "win32":
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x00100000, False, pid)   # SYNCHRONIZE
        if not handle:
            os._exit(0)
        ctypes.windll.kernel32.WaitForSingleObject(handle, 0xFFFFFFFF)
        os._exit(0)
    while os.getppid() == pid:
        time.sleep(2)
    os._exit(0)


def supervise(argv):
    """Run the server as a child process and start it again whenever it asks for a restart."""
    env = dict(os.environ, CINEVAULT_SUPERVISED="1", CINEVAULT_PARENT_PID=str(os.getpid()))
    while True:
        child = subprocess.Popen([sys.executable, os.path.abspath(__file__), *argv], env=env, cwd=APP_DIR)
        try:
            code = child.wait()
        except KeyboardInterrupt:
            child.terminate()
            child.wait()
            return 0
        if code != RESTART_CODE:
            return code
        print("Restarting CineVault...", flush=True)
        time.sleep(0.5)


def repair_years_once():
    """Once per database: correct films stored with OMDb's re-release year (metadata.repair_years)."""
    try:
        with db.connect() as conn:
            if db.get_setting(conn, "years_repaired_v1"):
                return
            fixed = metadata.repair_years(conn)
            if metadata.tmdb_key(conn):
                db.set_setting(conn, "years_repaired_v1", "1")
        for imdb_id, old, new in fixed:
            print(f"Year corrected from TMDB: {imdb_id} {old} -> {new}")
    except Exception as e:          # never stop the server over this
        print(f"Year repair skipped: {e}")


def fill_originals_once():
    """At start: look up the original-language title (TMDB) of titles saved before it was kept."""
    time.sleep(20)                      # let the server start answering first
    try:
        with db.connect() as conn:
            n = metadata.fill_originals(conn)
        if n:
            print(f"Original titles from TMDB: {n} filled")
    except Exception as e:          # never stop the server over this
        print(f"Original titles skipped: {e}")


def log_to_file_without_console():
    """Started windowless (pyw / pythonw, e.g. by a scheduled task): there is no console, so send messages to
    data/cinevault.log instead (the previous log is kept as cinevault.log.old once it passes 5 MB)."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    path = os.path.join(db.DATA_DIR, "cinevault.log")
    try:
        os.makedirs(db.DATA_DIR, exist_ok=True)
        if not SUPERVISED and os.path.exists(path) and os.path.getsize(path) > 5_000_000:
            os.replace(path, path + ".old")
        f = open(path, "a", encoding="utf-8", buffering=1, errors="replace")
    except OSError:
        return
    sys.stdout = sys.stdout or f
    sys.stderr = sys.stderr or f
    import logging
    logging.getLogger("werkzeug").setLevel(logging.WARNING)      # not every request, only problems
    print(f"--- {datetime.now():%Y-%m-%d %H:%M:%S} {'server' if SUPERVISED else 'supervisor'} started (pid {os.getpid()})")


if __name__ == "__main__":
    import argparse

    log_to_file_without_console()

    ap = argparse.ArgumentParser(description="Run the CineVault server.")
    ap.add_argument("--host", default=os.environ.get("CINEVAULT_HOST", "127.0.0.1"),
                    help="address to listen on; 0.0.0.0 lets other devices on your network connect (default 127.0.0.1)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("CINEVAULT_PORT", "5000")))
    ap.add_argument("--allow-remote", "--allow-remote-scan", dest="allow_remote", action="store_true",
                    help="allow folder scanning and server update/restart from other devices, not just this computer")
    ap.add_argument("--no-supervisor", action="store_true",
                    help="run the server directly (then 'Update and restart' cannot restart it)")
    args = ap.parse_args()
    if args.allow_remote:
        os.environ["CINEVAULT_ALLOW_REMOTE_SCAN"] = "1"
    if not SUPERVISED and not args.no_supervisor:
        sys.exit(supervise(sys.argv[1:]))
    if SUPERVISED and os.environ.get("CINEVAULT_PARENT_PID"):
        threading.Thread(target=watch_parent, args=(int(os.environ["CINEVAULT_PARENT_PID"]),), daemon=True).start()
    threading.Thread(target=repair_years_once, daemon=True).start()
    threading.Thread(target=fill_originals_once, daemon=True).start()
    threading.Thread(target=imdbratings.loop, daemon=True).start()
    threading.Thread(target=lambda: (time.sleep(30), organize.auto_collections_quietly()), daemon=True).start()
    sync.stale_temp_files()
    print(f"CineVault running at http://{args.host}:{args.port}"
          + ("  (open it from other devices at http://<this computer's name or IP>:%d)" % args.port if args.host == "0.0.0.0" else ""))
    app.run(host=args.host, port=args.port, debug=False, threaded=True)
