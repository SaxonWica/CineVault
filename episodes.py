"""Episodes of a series season: the files a scan found (items.files) and IMDb's episode list with ratings.

A scan or rescan records, for each season it finds, every episode file: its path inside the season's folder,
size, episode number, quality (from the picture size in the file's header, else from its name) and the
subtitle languages inside it or next to it. Until a drive is rescanned a season only has its episode range
("1-12"), which stands in for the file list.

IMDb's episodes come from OMDb's season look-up (?i=<series id>&Season=<n>): one request per season gives
every episode's title, air date, IMDb rating and IMDb id.
"""
import json
import os
import re
from collections import Counter

import db
import metadata
import scanner
import stream

MAX_FILES = 400           # a season folder with more videos than this is not listed file by file


def _sub_names(chk, rel):
    """Subtitle languages of one video: tracks inside it and subtitle files beside it ("en" or a name)."""
    out = set()
    p = next((x for x in chk.get("files") or [] if x["file"] == rel), None)
    if p:
        for t in p.get("tracks") or []:
            if not t.get("forced"):
                out.add(t["lang"])
        if p.get("english"):
            out.add("en")
    base = os.path.basename(rel)
    for s in chk.get("subs") or []:
        if s.get("video") == base and s.get("lang") and not s.get("forced"):
            out.add(s["lang"])
    return sorted(out, key=lambda l: (l != "en", l))


def files_for_entry(e, chk):
    """The episode files of a scanned season (a series or anime entry), from its subtitle check `chk`.
    Sets e["files"], and e["quality"] to the most common quality of the files when their headers say it."""
    if e.get("kind") not in db.SERIES_KINDS or not e.get("is_dir") or not chk:
        return None
    per = chk.get("files") or []
    if not per or len(per) > MAX_FILES:
        return None
    # Fansub and "101 - Title" names ("[HorribleSubs] Shokugeki no Soma S5 - 01 [720p]") carry no S01E01 marker:
    # read them per folder as the scanner does, when most of that folder's videos are numbered so.
    by_dir = {}
    for p in per:
        by_dir.setdefault(os.path.dirname(p["file"]), []).append(os.path.basename(p["file"]))
    numbered = {os.path.join(d, n): se for d, names in by_dir.items()
                for n, se in scanner.numbered_episodes(names).items()}
    files = []
    for p in sorted(per, key=lambda x: x["file"].lower()):
        rel = p["file"]
        full = os.path.join(e["path"], rel)
        name = os.path.basename(rel)
        try:
            size = os.path.getsize(full)
        except OSError:
            size = None
        season, episode = scanner.episode_info(name)
        if episode is None and rel in numbered:
            season, episode = season or numbered[rel][0], numbered[rel][1]
        named = scanner.parse_name(os.path.splitext(name)[0])
        info = stream.probe(full)
        q_file = stream.quality_of(info.get("width"), info.get("height"))
        files.append({
            "path": rel, "size": size, "season": season, "episode": episode,
            "quality": q_file or named.get("quality"), "quality_from": "file" if q_file else "name" if named.get("quality") else None,
            "width": info.get("width"), "height": info.get("height"), "video": info.get("video"),
            "container": os.path.splitext(name)[1][1:].upper() or None,
            "remark": named.get("remark"), "subs": _sub_names(chk, rel),
        })
    qualities = Counter(f["quality"] for f in files if f["quality"] and f["quality_from"] == "file")
    if qualities:
        e["quality"] = qualities.most_common(1)[0][0]
    e["files"] = files
    return files


def clean_files(value):
    """The files list of an import request, checked, as JSON text (or None)."""
    if not isinstance(value, list) or not value:
        return None
    keep = ("path", "size", "season", "episode", "quality", "quality_from", "width", "height", "video",
            "container", "remark", "subs")
    out = []
    for f in value[:MAX_FILES]:
        if isinstance(f, dict) and f.get("path"):
            out.append({k: f.get(k) for k in keep})
    return json.dumps(out, separators=(",", ":")) if out else None


def episode_numbers(text):
    """Episode numbers an `episodes` value stands for: "13-24" -> 13..24, "5" -> [5]; others -> []."""
    m = re.fullmatch(r"\s*(\d{1,4})\s*(?:-\s*(\d{1,4}))?\s*", text or "")
    if not m:
        return []
    lo, hi = int(m.group(1)), int(m.group(2) or m.group(1))
    return list(range(lo, hi + 1)) if 0 < hi - lo < 500 or lo == hi else []


# --------------------------------------------------------------------------- IMDb episodes (OMDb)

def season_number(item):
    s = str(item.get("season") or "").strip()
    return int(s) if s.isdigit() else None


def can_fetch(conn, item):
    """Has this item what OMDb's season look-up needs: a match with an IMDb series and a season number?"""
    if not item.get("imdb_id") or season_number(item) is None or item.get("meta_status") != "matched":
        return False
    t = conn.execute("SELECT type FROM titles WHERE imdb_id = ?", (item["imdb_id"],)).fetchone()
    return bool(t and (t["type"] or "").lower() == "series")


def fetch_season(conn, key, imdb_id, season):
    """Look up one season on OMDb and store its episodes. Returns how many episodes OMDb listed."""
    data = metadata._call(key, i=imdb_id, Season=season) or {}
    eps = []
    for e in data.get("Episodes") or []:
        try:
            n = int(e.get("Episode"))
        except (TypeError, ValueError):
            continue
        rating = metadata._num(e.get("imdbRating"))
        released = e.get("Released") if (e.get("Released") or "N/A") != "N/A" else None
        eps.append((imdb_id, season, n, db.unescape(e.get("Title")), released, rating, e.get("imdbID")))
    conn.execute("DELETE FROM episodes WHERE imdb_id = ? AND season = ?", (imdb_id, season))
    conn.executemany("INSERT OR REPLACE INTO episodes(imdb_id, season, episode, title, released, rating, "
                     "episode_imdb_id) VALUES(?, ?, ?, ?, ?, ?, ?)", eps)
    conn.execute("INSERT OR REPLACE INTO episode_seasons(imdb_id, season, fetched_at, found) "
                 "VALUES(?, ?, datetime('now'), ?)", (imdb_id, season, len(eps)))
    conn.commit()
    return len(eps)


def seasons_to_fetch(conn, drive=None, only_ids=None):
    """(series imdb id, season) of matched series seasons whose episodes were never looked up."""
    sql = (f"SELECT DISTINCT i.imdb_id, CAST(i.season AS INTEGER) AS season, i.title FROM items i "
           f"JOIN titles t ON t.imdb_id = i.imdb_id "
           f"LEFT JOIN episode_seasons s ON s.imdb_id = i.imdb_id AND s.season = CAST(i.season AS INTEGER) "
           f"WHERE i.meta_status = 'matched' AND i.kind IN {db.SERIES_SQL} "
           f"AND lower(t.type) = 'series' AND i.season GLOB '[0-9]*' AND i.season NOT GLOB '*[^0-9]*' "
           f"AND s.imdb_id IS NULL")
    params = []
    if drive:
        sql += " AND i.drive = ?"
        params.append(drive)
    if only_ids:
        sql += f" AND i.id IN ({','.join('?' * len(only_ids))})"
        params += list(only_ids)
    return [(r["imdb_id"], r["season"], r["title"]) for r in conn.execute(sql + " ORDER BY i.title", params)]


def view(conn, item):
    """What the title window shows for a season: one row per episode (file and/or IMDb episode)."""
    season = season_number(item)
    try:
        files = json.loads(item.get("files") or "null")
    except ValueError:
        files = None
    source = "scan" if files else None
    if not files:
        files = None
    imdb = []
    fetched = None
    if item.get("imdb_id") and season is not None:
        imdb = [dict(r) for r in conn.execute(
            "SELECT episode, title, released, rating, episode_imdb_id FROM episodes WHERE imdb_id = ? AND season = ? "
            "ORDER BY episode", (item["imdb_id"], season))]
        r = conn.execute("SELECT fetched_at, found FROM episode_seasons WHERE imdb_id = ? AND season = ?",
                         (item["imdb_id"], season)).fetchone()
        fetched = dict(r) if r else None
    by_ep = {e["episode"]: e for e in imdb}
    rows, seen = [], set()
    if files:
        for f in files:
            ep = f.get("episode")
            other_season = f.get("season") is not None and season is not None and f["season"] != season
            i = by_ep.get(ep) if ep is not None and not other_season else None
            rows.append({"episode": ep, "file": f, "imdb": i})
            if i:
                seen.add(ep)
    else:
        nums = episode_numbers(item.get("episodes"))
        if nums:
            source = "range"
        for n in nums:
            rows.append({"episode": n, "file": None, "imdb": by_ep.get(n), "in_range": True})
            seen.add(n)
    for e in imdb:                         # IMDb episodes with no file: missing from this copy
        if e["episode"] not in seen:
            rows.append({"episode": e["episode"], "file": None, "imdb": e, "missing": True})
    rows.sort(key=lambda r: (r["episode"] is None, r["episode"] or 0, (r["file"] or {}).get("path", "")))
    rated = [e["rating"] for e in imdb if e["rating"] is not None]
    qualities = Counter((r["file"] or {}).get("quality") for r in rows if r["file"] and r["file"].get("quality"))
    return {
        "season": season, "source": source, "rows": rows, "fetched": fetched,
        "can_fetch": can_fetch(conn, item) and not db.in_vault(),
        "average": round(sum(rated) / len(rated), 1) if rated else None,
        "qualities": dict(qualities), "main_quality": (item.get("quality") if item.get("quality") in qualities
                         else qualities.most_common(1)[0][0] if qualities else None),
        "has_imdb": bool(imdb),
        "missing": sum(1 for r in rows if r.get("missing")),
    }
