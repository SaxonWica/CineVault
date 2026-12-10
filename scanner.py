"""Scan a folder on disk and turn its contents into catalogue entries.

Each sub-folder of the scanned folder is one title, and so is each video file lying directly in it.
A sub-folder named "[PACK] Something" is a collection: its own sub-folders and videos become titles
with collection "Something". Title, year, quality, edition and so on are guessed from the names and
can be corrected on the confirmation page before anything is recorded.
"""
import datetime
import os
import re
import string
import sys

import db
from importer import guess_kind

VIDEO_EXT = {".mkv", ".avi", ".mp4", ".m4v", ".mov", ".wmv", ".mpg", ".mpeg", ".ts", ".m2ts", ".mts",
             ".divx", ".vob", ".iso", ".rmvb", ".rm", ".flv", ".webm", ".nrg", ".img"}
SKIP_DIRS = {"$recycle.bin", "system volume information", "recycler", "$windows.~bt", "found.000", ".trash"}

QUALITY_RX = [("2160p", r"2160p|\b4k\b|\buhd\b"), ("1080p", r"1080p"), ("1080i", r"1080i"),
              ("720p", r"720p"), ("480p", r"480p|\bdvdrip\b|\bxvid\b|\bdivx\b"), ("576p", r"576p")]
REMARK_RX = [("3D-HALFSBS", r"\b(h-?sbs|half-?sbs)\b"), ("3D-FULLSBS", r"\b(f-?sbs|full-?sbs)\b"),
             ("3D-HALFOU", r"\b(h-?ou|half-?ou|half-?tab)\b"), ("3D-OVERUNDER", r"\b(ou|tab|over-?under)\b"),
             ("TrueHD Atmos", r"truehd.{0,4}atmos|atmos.{0,4}truehd"), ("TrueHD", r"truehd"),
             ("WebRip", r"\bweb-?(rip|dl)\b")]
# Release-name words that mark the end of the title part.
TAG_RX = re.compile(r"\b(2160p|1080p|1080i|720p|576p|480p|4k|uhd|bluray|blu-ray|bdrip|brrip|web-?dl|web-?rip|webrip|"
                    r"hdrip|dvdrip|dvd5|dvd9|hdtv|x264|x265|h264|h265|hevc|xvid|divx|remux|truehd|atmos|dts|ac3|"
                    r"aac|10bit|hdr|3d|h-?sbs|half-?sbs|extended|unrated|remastered|proper|repack)\b", re.I)
YEAR_RX = re.compile(r"[\[(\s._-]((?:19[0-9]|20[0-9])[0-9])(?=[\])\s._-]|$)")
SEASON_RX = re.compile(r"\b(?:s(\d{1,2})(?:e\d{1,3})?|season[ ._-]?(\d{1,2}))\b", re.I)


def parse_name(name):
    """Guess title, year, quality, edition and season from a folder or file name."""
    base = name
    if os.path.splitext(name)[1].lower() in VIDEO_EXT:
        base = os.path.splitext(name)[0]
    text = base
    if text.count(" ") < 2 and (text.count(".") >= 2 or text.count("_") >= 2):
        text = re.sub(r"[._]", " ", text)
    low = text.lower()
    year = None
    cut = len(text)
    m = None
    for cand in YEAR_RX.finditer(" " + text):   # the last year-like number is the release year ("2001 A Space Odyssey 1968")
        if int(cand.group(1)) <= datetime.date.today().year + 1:
            m = cand
    if m and m.start(1) - 1 > 0:
        year = int(m.group(1))
        cut = m.start(1) - 1
    t = TAG_RX.search(text)
    if t and t.start() > 0:
        cut = min(cut, t.start())
    s = SEASON_RX.search(text)
    season = None
    if s and s.start() > 0:
        season = int(s.group(1) or s.group(2))
        cut = min(cut, s.start())
    title = text[:cut]
    title = re.sub(r"[\[(]\s*$", "", title)
    title = re.sub(r"\s+", " ", title).strip(" -_.[](){}")
    if not title:
        title = re.sub(r"\s+", " ", re.sub(r"[._]", " ", base)).strip()
    quality = next((q for q, rx in QUALITY_RX if re.search(rx, low)), None)
    remark = None
    if re.search(r"\b3d\b", low) or re.search(r"sbs|\bou\b|\btab\b", low):
        remark = next((r for r, rx in REMARK_RX[:4] if re.search(rx, low)), "3D-HALFSBS" if re.search(r"\b3d\b", low) else None)
    if not remark:
        remark = next((r for r, rx in REMARK_RX[4:] if re.search(rx, low)), None)
    return {"title": title, "year": year, "quality": quality, "remark": remark, "season": season}


def _walk(path):
    """Total size, number of video files, the largest video and whether it is a disc structure."""
    size, videos, biggest, disc = 0, 0, (0, None), None
    for root, dirs, files in os.walk(path, onerror=lambda e: None):
        dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS]
        up = os.path.basename(root).upper()
        if up == "BDMV":
            disc = "BDMV"
        elif up == "VIDEO_TS":
            disc = disc or "VOB"
        for f in files:
            try:
                n = os.path.getsize(os.path.join(root, f))
            except OSError:
                continue
            size += n
            if os.path.splitext(f)[1].lower() in VIDEO_EXT:
                videos += 1
                if n > biggest[0]:
                    biggest = (n, f)
    return size, videos, biggest[1], disc


def _entry(path, name, is_dir, collection=None):
    info = parse_name(name)
    if is_dir:
        size, videos, main, disc = _walk(path)
        if main:   # fill gaps from the main video's own name
            sub = parse_name(main)
            for k in ("quality", "remark", "year"):
                info[k] = info[k] or sub[k]
        container = disc or (os.path.splitext(main)[1][1:].upper() if main else None)
    else:
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        videos, main = 1, name
        container = os.path.splitext(name)[1][1:].upper()
    if container == "MPEG":
        container = "MPG"
    kind = guess_kind(collection, None, name)
    episodes = None
    if info["season"] or (is_dir and videos >= 4 and SEASON_RX.search(main or "")):
        kind = "series"
        episodes = videos if videos > 1 else None
    return {
        "path": path, "name": name, "is_dir": is_dir, "size_bytes": size, "videos": videos,
        "title": info["title"], "year": info["year"], "quality": info["quality"], "remark": info["remark"],
        "container": container, "kind": kind, "season": info["season"], "episodes": episodes,
        "collection": collection,
    }


def _listdir(path):
    try:
        with os.scandir(path) as it:
            return sorted(it, key=lambda e: e.name.lower())
    except OSError as e:
        raise ValueError(f"Cannot read {path}: {e.strerror or e}")


def scan(path):
    """Detect the titles in a folder. Returns a list of entries (nothing is written)."""
    path = os.path.abspath(os.path.expanduser(path.strip().strip('"')))
    if not os.path.isdir(path):
        raise ValueError(f"Folder not found: {path}")
    out = []
    for e in _listdir(path):
        if e.name.lower() in SKIP_DIRS or e.name.startswith("."):
            continue
        is_dir = e.is_dir(follow_symlinks=False)
        if is_dir and e.name.upper().startswith("[PACK]"):
            coll = e.name[6:].strip() or None
            for c in _listdir(e.path):
                cdir = c.is_dir(follow_symlinks=False)
                if cdir or os.path.splitext(c.name)[1].lower() in VIDEO_EXT:
                    out.append(_entry(c.path, c.name, cdir, coll))
        elif is_dir or os.path.splitext(e.name)[1].lower() in VIDEO_EXT:
            ent = _entry(e.path, e.name, is_dir)
            if ent["videos"] or ent["size_bytes"]:
                out.append(ent)
    return path, out


def mark_existing(conn, entries):
    """Attach catalogue entries that look like the same title (same normalised title, same or unknown year)."""
    by_title = {}
    for r in conn.execute("SELECT id, title, year, drive, quality, remark, size_bytes FROM items"):
        by_title.setdefault(db.norm(r["title"]), []).append(dict(r))
    for e in entries:
        cands = by_title.get(db.norm(e["title"]), [])
        e["existing"] = [c for c in cands if not e["year"] or not c["year"] or c["year"] == e["year"]]


def volume_label(path):
    """The volume name of the disk a path is on (Windows only), e.g. '4TB-A'."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        root = os.path.splitdrive(os.path.abspath(path))[0] + "\\"
        buf = ctypes.create_unicode_buffer(261)
        if ctypes.windll.kernel32.GetVolumeInformationW(root, buf, 261, None, None, None, None, 0):
            return buf.value or None
    except Exception:
        pass
    return None


def list_folders(path):
    """Folders inside path, for the folder picker. An empty path lists the disks (Windows) or '/'."""
    if not path:
        if sys.platform == "win32":
            disks = [f"{d}:\\" for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]
            return {"path": "", "parent": None,
                    "folders": [{"name": f"{d[:2]} {volume_label(d) or ''}".strip(), "path": d} for d in disks]}
        path = "/"
    path = os.path.abspath(path)
    folders = []
    for e in _listdir(path):
        try:
            if e.is_dir() and e.name.lower() not in SKIP_DIRS and not e.name.startswith("."):
                folders.append({"name": e.name, "path": e.path})
        except OSError:
            continue
    parent = os.path.dirname(path.rstrip("\\/")) if os.path.dirname(path.rstrip("\\/")) != path.rstrip("\\/") else ""
    if sys.platform == "win32" and re.fullmatch(r"[A-Za-z]:\\?", path):
        parent = ""
    return {"path": path, "parent": parent, "label": volume_label(path), "folders": folders}
