"""Extra tools: rename downloaded movie folders to "Title [Year]".

Suggestions come from the folder name (scanner.parse_name: "Toy.Story.5.2026.REPACK.1080p.BluRay.x264-KNiVES"
-> "Toy Story 5 [2026]"), optionally checked against TMDB. Only the folders (and, if asked, video files lying
directly in the folder) are renamed, never what is inside them. A loose video can instead be put into a new folder
of that name, with its own files ("Film.srt", "Film.en.srt", "Film.nfo"), all named after the folder. Each batch can be
undone.
"""
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher

import db
import metadata
import scanner

FORMAT_RX = re.compile(r"^(?P<title>.+?) \[(?P<year>(?:18|19|20)\d\d)\](?: (?P<tag>.+))?$")
BAD_CHARS_RX = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}

_undo = {}            # token -> {"path", "pairs": [(old, new)], "at"}
_undo_lock = threading.Lock()


def clean_title(title):
    """A title as it can stand in a Windows folder name: "Avatar: Aang" -> "Avatar - Aang"."""
    title = re.sub(r"\s*:\s*", " - ", title or "")
    title = BAD_CHARS_RX.sub("", title)
    return re.sub(r"\s+", " ", title).strip().rstrip(". ")


def edition_tag(info):
    """Tag after the year: 3D, TrueHD and UltraHD (kept apart), and WebR for WEB / WEBRip / WEB-DL releases."""
    tags = []
    remark = info.get("remark") or ""
    if remark.upper().startswith("3D"):
        tags.append(remark)
    elif remark.upper().startswith("TRUEHD"):     # just "TrueHD", also for TrueHD Atmos
        tags.append("TrueHD")
    elif info.get("quality") == "2160p":
        tags.append("2160p")
    if info.get("web") or remark == "WebRip":    # every web download, as scanner.parse_name sees it
        tags.append("WebR")
    return " ".join(tags) or None


def name_problem(name):
    """Why a name cannot be used, or None."""
    if not name or not name.strip():
        return "The new name is empty."
    if BAD_CHARS_RX.search(name):
        return 'A name cannot contain any of  \\ / : * ? " < > |'
    if name != name.strip() or name.endswith("."):
        return "A name cannot start or end with a space, or end with a dot."
    if os.path.splitext(name)[0].lower() in RESERVED:
        return "Windows reserves this name."
    if len(name) > 240:
        return "The name is too long."
    return None


def scan(path, files=False, add_edition=True, folders=False):
    """Entries of `path` with a suggested name. folders: each loose video file is to go into a folder of its own
    ("folder": True; the suggestion is the folder's name, also for a file already named "Title [Year]")."""
    path = os.path.abspath(os.path.expanduser((path or "").strip().strip('"')))
    if not os.path.isdir(path):
        raise ValueError(f"Folder not found: {path}")
    try:
        with os.scandir(path) as it:
            found = [(e.name, e.is_dir()) for e in it]
    except OSError as e:
        raise ValueError(f"Cannot read {path}: {e.strerror or e}")
    entries = []
    for name, is_dir in sorted(found, key=lambda x: x[0].lower()):
        ext = "" if is_dir else os.path.splitext(name)[1]
        if not is_dir and (not files or ext.lower() not in scanner.VIDEO_EXT):
            continue
        if name.lower() in scanner.SKIP_DIRS:
            continue
        base = name[: len(name) - len(ext)] if ext else name
        info = scanner.parse_name(name)
        e = {"name": name, "is_dir": is_dir, "ext": ext, "title": clean_title(info["title"]), "year": info["year"],
             "edition": edition_tag(info), "quality": info["quality"]}
        m = FORMAT_RX.match(base)
        if m:                           # already "Title [Year]" (maybe with a tag): leave it as it is
            e.update(title=m["title"], year=int(m["year"]), edition=m["tag"], suggested=name, status="named")
        elif not info["year"]:
            e.update(suggested=e["title"] + ext, status="no_year")
        else:
            tag = f" {e['edition']}" if add_edition and e["edition"] else ""
            e.update(suggested=f"{e['title']} [{info['year']}]{tag}{ext}", status="rename")
        if folders and not is_dir:
            e.update(folder=True, file_ext=ext, ext="", suggested=e["suggested"][: len(e["suggested"]) - len(ext)])
            if e["status"] == "named":
                e["status"] = "folder"
        entries.append(e)
    # two folders wanting the same name, or a name already taken by another folder
    taken = {n.lower() for n, _ in found}
    want = {}
    for e in entries:
        if e["status"] in ("rename", "folder"):
            want.setdefault(e["suggested"].lower(), []).append(e)
    for key, group in want.items():
        clash = len(group) > 1 or (key in taken and key not in {g["name"].lower() for g in group})
        if clash:
            for e in group:
                e["status"] = "conflict"
    return path, entries


def _similar(a, b):
    return SequenceMatcher(None, db.norm(a), db.norm(b)).ratio()


def tmdb_check(key, items):
    """TMDB's title and year for each {id, title, year}: {id: [{title, year, name}]} (best first)."""
    def one(it):
        title, year = (it.get("title") or "").strip(), it.get("year")
        if not title:
            return it["id"], []
        data = metadata._tmdb_get(key, "/search/movie", query=title, **({"year": year} if year else {}))
        results = data.get("results") or []
        if not results and year:
            results = metadata._tmdb_get(key, "/search/movie", query=title).get("results") or []
        out = []
        for r in results[:6]:
            y = (r.get("release_date") or "")[:4]
            y = int(y) if y.isdigit() else None
            names = [r.get("title") or "", r.get("original_title") or ""]
            score = max(_similar(title, n) for n in names) + (0.15 if year and y and abs(y - int(year)) <= 1 else 0)
            out.append({"title": r.get("title") or r.get("original_title"), "year": y,
                        "clean": clean_title(r.get("title") or r.get("original_title")), "score": round(score, 3)})
        out.sort(key=lambda x: -x["score"])
        return it["id"], [o for o in out if o["score"] >= 0.55][:3]

    with ThreadPoolExecutor(6) as pool:
        return dict(pool.map(one, items))


def _own_files(path, name):
    """A loose video's own files next to it: "Film.srt", "Film.en.srt", "Film.nfo" (its name + "."), not other videos."""
    stem = os.path.splitext(name)[0].lower() + "."
    try:
        return sorted(f for f in os.listdir(path) if f != name and f.lower().startswith(stem)
                      and os.path.isfile(os.path.join(path, f)) and os.path.splitext(f)[1].lower() not in scanner.VIDEO_EXT)
    except OSError:
        return []


def _into_folder(path, old, new):
    """Put the video `old` (and its own files) into a new folder `new`, each named after it. [(from, to)] moved."""
    stem_old = os.path.splitext(old)[0]
    os.mkdir(os.path.join(path, new))
    moved = []
    try:
        for f in [old] + _own_files(path, old):
            rel = os.path.join(new, new + f[len(stem_old):])         # "Film.en.srt" -> "<new>\<new>.en.srt"
            os.rename(os.path.join(path, f), os.path.join(path, rel))
            moved.append((f, rel))
    except OSError:
        for f, rel in reversed(moved):                                # put back what moved, then give up
            os.rename(os.path.join(path, rel), os.path.join(path, f))
        os.rmdir(os.path.join(path, new))
        raise
    return moved


def apply(path, renames):
    """Rename entries of `path`: renames = [{from, to, folder}]. With folder, `from` is a loose video that goes into
    a new folder named `to`. Returns (results, undo token)."""
    path = os.path.abspath((path or "").strip().strip('"'))
    if not os.path.isdir(path):
        raise ValueError(f"Folder not found: {path}")
    existing = {n.lower() for n in os.listdir(path)}
    targets = {}
    results, done = [], []
    for r in renames:
        old, new = (r.get("from") or ""), (r.get("to") or "")
        res = {"from": old, "to": new, "ok": False}
        results.append(res)
        if not old or os.sep in old or "/" in old or old in (".", "..") or old.lower() not in existing:
            res["error"] = "Not found in this folder (renamed or moved meanwhile?)."
            continue
        if new == old:
            res["error"] = "The name did not change."
            continue
        problem = name_problem(new)
        if problem:
            res["error"] = problem
            continue
        if new.lower() in targets:
            res["error"] = f"Another entry is also being renamed to {new}."
            continue
        if new.lower() in existing and new.lower() != old.lower():
            res["error"] = f"{new} already exists in this folder."
            continue
        targets[new.lower()] = old
        into = bool(r.get("folder")) and os.path.isfile(os.path.join(path, old))
        try:
            if into:
                moved = _into_folder(path, old, new)
                res["moved"] = len(moved)
            else:
                os.rename(os.path.join(path, old), os.path.join(path, new))
        except OSError as e:
            res["error"] = f"Windows refused: {e.strerror or e}"
            continue
        existing.discard(old.lower())
        existing.add(new.lower())
        res["ok"] = True
        done.append({"dir": new, "moved": moved} if into else (old, new))
    token = None
    if done:
        token = uuid.uuid4().hex
        with _undo_lock:
            _undo[token] = {"path": path, "pairs": done, "at": time.time()}
            for t in sorted(_undo, key=lambda t: _undo[t]["at"])[:-20]:     # keep the last 20 batches
                _undo.pop(t, None)
    return results, token


# ---------------------------------------------------------------- IMDb folder names


def _imdb_year(year):
    m = re.match(r"\s*((?:18|19|20)\d\d)", str(year or ""))
    return int(m.group(1)) if m else None


def catalogue_tag(item):
    """Tags for a name that is not "Title [Year] ..." yet, from the catalogue: language (not EN), NoSub,
    then the edition: "KR NoSub TrueHD"."""
    tags = []
    if item.get("audio") and item["audio"] != "EN":
        tags.append(item["audio"])
    if item.get("subtitle") == "NoSub":
        tags.append("NoSub")
    ed = edition_tag({"remark": item.get("remark"), "quality": item.get("quality")})
    return " ".join(tags + ([ed] if ed else [])) or None


def imdb_name(item, current):
    """IMDb's "Title [Year]" for a title, keeping what the current name has after the year ("KR NoSub",
    "TrueHD", "WebR"), or the catalogue's tags when the current name is not in that form."""
    ext = ""
    if not item["is_dir"]:
        ext = os.path.splitext(current)[1]
        current = current[: len(current) - len(ext)]
    m = FORMAT_RX.match(current)
    tag = m["tag"] if m else catalogue_tag(item)
    # one disc of a film split over discs keeps its number: "Selendang Rocker [2009] Disc 2.nrg"
    disc = db.disc_number(current, item.get("remark")) or db.disc_number(item.get("title"), item.get("remark"))
    if disc and not re.search(r"(?i)\b(disc|disk|cd)[ ._-]?\d", tag or ""):
        tag = f"{tag} Disc {disc}" if tag else f"Disc {disc}"
    return f"{clean_title(item['imdb_title'])} [{item['imdb_year']}]{f' {tag}' if tag else ''}{ext}"


def imdb_plan(conn, drive):
    """The matched films on a connected drive whose folder (or loose video file) name is not IMDb's
    "Title [Year]". Series are left out: their folders hold seasons. Nothing is renamed."""
    import drivetag
    d = conn.execute("SELECT label, disk_id, last_root FROM drives WHERE label = ?", (drive,)).fetchone()
    if not d:
        raise ValueError(f"Unknown drive {drive}")
    rows = [dict(r) for r in conn.execute(
        "SELECT i.id, i.title, i.year, i.kind, i.quality, i.remark, i.audio, i.subtitle, i.scan_path, i.imdb_id, "
        "i.drive, i.poster_file, i.keep_name, t.title AS imdb_title, t.year AS imdb_year_text, t.poster_local, t.poster_url "
        "FROM items i JOIN titles t ON t.imdb_id = i.imdb_id "
        f"WHERE i.drive = ? AND i.meta_status = 'matched' AND i.kind NOT IN {db.SERIES_SQL} AND i.scan_path IS NOT NULL "
        # a "movie" matched to an IMDb series is a series folder or a clip of one: IMDb's name does not fit it
        "AND COALESCE(t.type, 'movie') NOT IN ('series', 'episode') "
        "ORDER BY t.title COLLATE NOCASE", (drive,))]
    sample = rows[0]["scan_path"] if rows else None
    root, _ = drivetag.root_now(drive, d["disk_id"], d["last_root"], sample)
    if not root:
        raise ValueError(f"Drive {drive} is not connected.")
    shared = {}
    for r in rows:
        shared[_rel_key(r["scan_path"])] = shared.get(_rel_key(r["scan_path"]), 0) + 1
    out, gone, kept = [], 0, []
    for r in rows:
        if r["keep_name"]:                   # the user keeps this name ("Rumah Dara", not IMDb's "Macabre")
            kept.append({"id": r["id"], "title": r["title"], "year": r["year"], "imdb_title": r["imdb_title"],
                         "name": os.path.basename(r["scan_path"].rstrip("\\/"))})
            continue
        r["imdb_year"] = _imdb_year(r["imdb_year_text"])
        if not r["imdb_title"] or not r["imdb_year"] or shared[_rel_key(r["scan_path"])] > 1:
            continue                     # no IMDb year, or several titles recorded in one folder
        path = os.path.join(root, drivetag.rel_to_root(r["scan_path"]))
        if not os.path.exists(path):
            gone += 1
            continue
        r["is_dir"] = os.path.isdir(path)
        r["path"] = path
        r["name"] = os.path.basename(path)
        r["suggested"] = imdb_name(r, r["name"])
        if r["suggested"].lower() == r["name"].lower():
            continue                     # only the letter case differs ("Heart Of The Beast"): the same name
        cur = FORMAT_RX.match(os.path.splitext(r["name"])[0] if not r["is_dir"] else r["name"])
        cur_title = cur["title"] if cur else scanner.parse_name(r["name"])["title"]
        cur_year = int(cur["year"]) if cur else scanner.parse_name(r["name"])["year"]
        # spelling fixes (case, punctuation, a year one off) start ticked; a really different name does not
        r["likely"] = _similar(cur_title, clean_title(r["imdb_title"])) >= 0.8 and (
            not cur_year or abs(cur_year - r["imdb_year"]) <= 1)
        r["only_year"] = db.norm(cur_title) == db.norm(clean_title(r["imdb_title"]))
        out.append(r)
    return {"drive": drive, "root": root, "checked": len(rows), "not_found": gone, "entries": out, "kept": kept}


def _rel_key(path):
    import drivetag
    return drivetag.rel_to_root(path or "").lower()


def imdb_apply(conn, drive, renames):
    """Rename title folders to the names given: renames = [{id, to}]. Updates the recorded folder of each title
    (and of titles recorded inside it). Returns (results, undo token)."""
    import drivetag
    d = conn.execute("SELECT label, disk_id, last_root FROM drives WHERE label = ?", (drive,)).fetchone()
    if not d:
        raise ValueError(f"Unknown drive {drive}")
    results, done = [], []
    root = None
    for rn in renames:
        res = {"id": rn.get("id"), "to": rn.get("to") or "", "ok": False}
        results.append(res)
        it = conn.execute("SELECT id, scan_path, scan_name FROM items WHERE id = ? AND drive = ?",
                          (rn.get("id"), drive)).fetchone()
        if not it or not it["scan_path"]:
            res["error"] = "This title has no recorded folder on this drive."
            continue
        if root is None:
            root, _ = drivetag.root_now(drive, d["disk_id"], d["last_root"], it["scan_path"])
            if not root:
                raise ValueError(f"Drive {drive} is not connected.")
        old_full = os.path.join(root, drivetag.rel_to_root(it["scan_path"]))
        res["from"] = os.path.basename(old_full)
        new = res["to"]
        problem = name_problem(new)
        if problem:
            res["error"] = problem
            continue
        if not os.path.exists(old_full):
            res["error"] = "Not found on the drive any more (renamed or moved meanwhile? rescan the drive)."
            continue
        new_full = os.path.join(os.path.dirname(old_full), new)
        if new == res["from"]:
            res["error"] = "The name did not change."
            continue
        if os.path.exists(new_full) and new.lower() != res["from"].lower():
            res["error"] = f"{new} already exists next to it."
            continue
        try:
            os.rename(old_full, new_full)
        except OSError as e:
            res["error"] = f"Windows refused: {e.strerror or e}"
            continue
        old_rec = it["scan_path"]
        new_rec = os.path.join(os.path.dirname(old_rec), new)
        _move_records(conn, old_rec, new_rec, it["id"], new)
        res["ok"] = True
        done.append({"id": it["id"], "old_full": old_full, "new_full": new_full, "old_rec": old_rec,
                     "new_rec": new_rec, "old_name": it["scan_name"]})
    conn.commit()
    token = None
    if done:
        token = uuid.uuid4().hex
        with _undo_lock:
            _undo[token] = {"imdb": done, "drive": drive, "at": time.time()}
            for t in sorted(_undo, key=lambda t: _undo[t]["at"])[:-20]:
                _undo.pop(t, None)
    return results, token


def _move_records(conn, old_rec, new_rec, item_id, scan_name):
    """The title's recorded folder becomes new_rec; titles recorded inside the old folder follow."""
    # a loose video file: its recorded file name (scan_file) is the renamed entry too
    conn.execute("UPDATE items SET scan_path = ?, scan_name = ?, scan_file = CASE WHEN scan_file = ? THEN ? "
                 "ELSE scan_file END, updated_at = datetime('now') WHERE id = ?",
                 (new_rec, scan_name, os.path.basename(old_rec), os.path.basename(new_rec), item_id))
    prefix = old_rec.rstrip("\\/") + os.sep
    for r in conn.execute("SELECT id, scan_path FROM items WHERE id != ? AND scan_path LIKE ? ESCAPE '!'",
                          (item_id, prefix.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%")).fetchall():
        conn.execute("UPDATE items SET scan_path = ? WHERE id = ?", (new_rec + r["scan_path"][len(old_rec):], r["id"]))


def imdb_undo(conn, token):
    with _undo_lock:
        batch = _undo.get(token)
        if not batch or "imdb" not in batch:
            raise ValueError("This rename can no longer be undone (the server restarted, or it was undone already).")
        _undo.pop(token, None)
    results = []
    for x in reversed(batch["imdb"]):
        res = {"id": x["id"], "from": os.path.basename(x["new_full"]), "to": os.path.basename(x["old_full"]), "ok": False}
        if not os.path.exists(x["new_full"]):
            res["error"] = "Not found any more."
        elif os.path.exists(x["old_full"]) and x["old_full"].lower() != x["new_full"].lower():
            res["error"] = f"{res['to']} exists again."
        else:
            try:
                os.rename(x["new_full"], x["old_full"])
                _move_records(conn, x["new_rec"], x["old_rec"], x["id"], x["old_name"])
                res["ok"] = True
            except OSError as e:
                res["error"] = f"Windows refused: {e.strerror or e}"
        results.append(res)
    conn.commit()
    return results


def undo(token):
    with _undo_lock:
        if "imdb" in (_undo.get(token) or {}) or "titles" in (_undo.get(token) or {}):
            raise ValueError("Undo this change from the page that made it.")
        batch = _undo.pop(token, None)
    if not batch:
        raise ValueError("This rename can no longer be undone (the server restarted, or it was undone already).")
    results = []
    for pair in reversed(batch["pairs"]):
        if isinstance(pair, dict):                      # a video put into its own folder: move it back out
            res = {"from": pair["dir"], "to": pair["moved"][0][0], "ok": False}
            try:
                for f, rel in reversed(pair["moved"]):
                    if os.path.exists(os.path.join(batch["path"], f)):
                        raise OSError(f"{f} exists again")
                for f, rel in reversed(pair["moved"]):
                    os.rename(os.path.join(batch["path"], rel), os.path.join(batch["path"], f))
                try:
                    os.rmdir(os.path.join(batch["path"], pair["dir"]))
                except OSError:
                    pass                                # something else was put in it meanwhile: keep the folder
                res["ok"] = True
            except OSError as e:
                res["error"] = f"Could not move it back: {e.strerror or e}"
            results.append(res)
            continue
        old, new = pair
        res = {"from": new, "to": old, "ok": False}
        src, dst = os.path.join(batch["path"], new), os.path.join(batch["path"], old)
        if not os.path.exists(src):
            res["error"] = "Not found any more."
        elif os.path.exists(dst) and old.lower() != new.lower():
            res["error"] = f"{old} exists again."
        else:
            try:
                os.rename(src, dst)
                res["ok"] = True
            except OSError as e:
                res["error"] = f"Windows refused: {e.strerror or e}"
        results.append(res)
    return results


# ---------------------------------------------------------------- IMDb titles in the catalogue

def title_plan(conn, drive):
    """Matched titles on a drive whose catalogued title or year differs from IMDb's (only the catalogue, no files).
    One entry per catalogued title: the seasons of a series, and several copies of a film on the drive, are one.
    Series keep their own years (a season's year is not the show's). likely (ticked at first): a confirmed
    match, or a close spelling with a year at most one off on a match that does not look doubtful."""
    if not conn.execute("SELECT 1 FROM drives WHERE label = ?", (drive,)).fetchone():
        raise ValueError(f"Unknown drive {drive}")
    rows = conn.execute(
        "SELECT i.id, i.title, i.year, i.kind, i.season, i.imdb_id, i.match_source, i.meta_status, i.poster_file, "
        "i.drive, i.keep_name, t.title AS imdb_title, t.year AS imdb_year_text, t.type AS imdb_type, t.imdb_votes, "
        "t.poster_local, t.poster_url "
        "FROM items i JOIN titles t ON t.imdb_id = i.imdb_id "
        "WHERE i.drive = ? AND i.meta_status = 'matched' AND COALESCE(t.type, '') != 'episode' "
        "ORDER BY i.title COLLATE NOCASE, i.id", (drive,)).fetchall()
    groups = {}
    for r in rows:
        groups.setdefault((r["imdb_id"], r["title"], r["year"]), []).append(dict(r))
    out, checked, kept = [], len(groups), []
    for (imdb_id, title, year), items in groups.items():
        r = items[0]
        if any(x["keep_name"] for x in items):      # the user keeps this title: never offered IMDb's again
            if (r["imdb_title"] or "").strip().lower() != (title or "").strip().lower():
                kept.append({"id": r["id"], "ids": [x["id"] for x in items], "title": title, "year": year,
                             "imdb_title": r["imdb_title"]})
            continue
        series = db.is_series(r["kind"])
        imdb_title = (r["imdb_title"] or "").strip()
        imdb_year = None if series else _imdb_year(r["imdb_year_text"])
        disc = db.disc_number(title)
        if disc and imdb_title and db.disc_number(imdb_title) is None:
            imdb_title = f"{imdb_title} - Disc {disc}"           # one disc of a film keeps its number
        title_diff = bool(imdb_title) and imdb_title.lower() != (title or "").strip().lower()
        year_diff = bool(imdb_year) and imdb_year != year
        if not title_diff and not year_diff:
            continue
        copies = conn.execute(
            "SELECT COUNT(*) FROM items WHERE imdb_id = ? AND title = ? AND year IS ? AND drive != ?",
            (imdb_id, title, year, drive)).fetchone()[0]
        doubt = metadata.doubt_reasons(r["meta_status"], r["match_source"], year, r["imdb_votes"],
                                       r["imdb_type"], r["imdb_year_text"])
        close = _similar(title or "", imdb_title) >= 0.8 and (not imdb_year or not year or abs(imdb_year - year) <= 1)
        out.append({"id": r["id"], "ids": [x["id"] for x in items], "seasons": len(items) if series else 0,
                    "kind": r["kind"], "title": title, "year": year, "imdb_id": imdb_id,
                    "imdb_title": imdb_title if title_diff else None, "imdb_year": imdb_year if year_diff else None,
                    "imdb_year_text": r["imdb_year_text"], "copies_elsewhere": copies,
                    "manual": r["match_source"] == "manual", "doubt": doubt,
                    "likely": r["match_source"] == "manual" or (close and not doubt),
                    "poster_file": r["poster_file"], "poster_local": r["poster_local"], "poster_url": r["poster_url"]})
    return {"drive": drive, "checked": checked, "entries": out, "kept": kept}


def keep_name(conn, ids, keep=True):
    """Keep (or stop keeping) the catalogued title and folder name of these items and their copies with the same
    title and IMDb match on any drive. Returns the number of items changed."""
    ids = [int(i) for i in ids or []]
    if not ids:
        return 0
    rows = conn.execute(f"SELECT DISTINCT imdb_id, title FROM items WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()
    n = 0
    for r in rows:
        n += conn.execute("UPDATE items SET keep_name = ?, updated_at = datetime('now') WHERE title = ? AND imdb_id IS ?",
                          (1 if keep else 0, r["title"], r["imdb_id"])).rowcount
    n += conn.execute(f"UPDATE items SET keep_name = ? WHERE id IN ({','.join('?' * len(ids))}) AND keep_name IS NOT ?",
                      [1 if keep else 0, *ids, 1 if keep else 0]).rowcount
    conn.commit()
    return n


def title_apply(conn, drive, changes, copies=False):
    """changes = [{ids, title?, year?}] for items on the drive. With copies, the same catalogued title (same IMDb
    id, title and year) on other drives changes too. Returns (count of items changed, undo token)."""
    done = []
    for ch in changes:
        ids = [int(i) for i in ch.get("ids") or []]
        sets = {k: ch[k] for k in ("title", "year") if ch.get(k) not in (None, "")}
        if not ids or not sets:
            continue
        if "title" in sets:
            sets["title"] = str(sets["title"]).strip()
        if "year" in sets:
            sets["year"] = int(sets["year"])
        q = ",".join("?" * len(ids))
        items = conn.execute(f"SELECT id, title, year, imdb_id FROM items WHERE drive = ? AND id IN ({q})",
                             [drive] + ids).fetchall()
        targets = list(items)
        if copies and items:
            first = items[0]
            targets += conn.execute("SELECT id, title, year, imdb_id FROM items WHERE imdb_id = ? AND title = ? "
                                    "AND year IS ? AND drive != ?",
                                    (first["imdb_id"], first["title"], first["year"], drive)).fetchall()
        for it in targets:
            done.append({"id": it["id"], "title": it["title"], "year": it["year"]})
            conn.execute(f"UPDATE items SET {', '.join(f'{k} = ?' for k in sets)}, updated_at = datetime('now') "
                         "WHERE id = ?", list(sets.values()) + [it["id"]])
    conn.commit()
    token = None
    if done:
        token = uuid.uuid4().hex
        with _undo_lock:
            _undo[token] = {"titles": done, "drive": drive, "at": time.time()}
            for t in sorted(_undo, key=lambda t: _undo[t]["at"])[:-20]:
                _undo.pop(t, None)
    return len(done), token


def title_undo(conn, token):
    with _undo_lock:
        batch = _undo.get(token)
        if not batch or "titles" not in batch:
            raise ValueError("This change can no longer be undone (the server restarted, or it was undone already).")
        _undo.pop(token, None)
    for x in batch["titles"]:
        conn.execute("UPDATE items SET title = ?, year = ?, updated_at = datetime('now') WHERE id = ?",
                     (x["title"], x["year"], x["id"]))
    conn.commit()
    return len(batch["titles"])
