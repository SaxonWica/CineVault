"""Extra tools: rename downloaded movie folders to "Title [Year]".

Suggestions come from the folder name (scanner.parse_name: "Toy.Story.5.2026.REPACK.1080p.BluRay.x264-KNiVES"
-> "Toy Story 5 [2026]"), optionally checked against TMDB. Only the folders (and, if asked, video files lying
directly in the folder) are renamed, never what is inside them. Each batch can be undone.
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


def scan(path, files=False, add_edition=True):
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
        entries.append(e)
    # two folders wanting the same name, or a name already taken by another folder
    taken = {n.lower() for n, _ in found}
    want = {}
    for e in entries:
        if e["status"] == "rename":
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


def apply(path, renames):
    """Rename entries of `path`: renames = [{from, to}]. Returns (results, undo token)."""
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
        try:
            os.rename(os.path.join(path, old), os.path.join(path, new))
        except OSError as e:
            res["error"] = f"Windows refused: {e.strerror or e}"
            continue
        existing.discard(old.lower())
        existing.add(new.lower())
        res["ok"] = True
        done.append((old, new))
    token = None
    if done:
        token = uuid.uuid4().hex
        with _undo_lock:
            _undo[token] = {"path": path, "pairs": done, "at": time.time()}
            for t in sorted(_undo, key=lambda t: _undo[t]["at"])[:-20]:     # keep the last 20 batches
                _undo.pop(t, None)
    return results, token


def undo(token):
    with _undo_lock:
        batch = _undo.pop(token, None)
    if not batch:
        raise ValueError("This rename can no longer be undone (the server restarted, or it was undone already).")
    results = []
    for old, new in reversed(batch["pairs"]):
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
