"""Scan a folder on disk and turn its contents into catalogue entries.

Each sub-folder of the scanned folder is one title, and so is each video file lying directly in it.
A series folder (season markers in its name, season sub-folders or episode-numbered files) becomes one
entry per season, with the episode range read from the file names.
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
REMARK_RX = [("3D-HALFSBS", r"\b(h-?sbs|half[ -]?sbs)\b"), ("3D-FULLSBS", r"\b(f-?sbs|full[ -]?sbs)\b"),
             ("3D-HALFOU", r"\b(h-?ou|half[ -]?ou|half[ -]?tab)\b"), ("3D-OVERUNDER", r"\b(ou|tab|over-?under)\b"),
             ("3D-ANAGLYPH", r"\b(anaglyph|red[ -]?(blue|cyan))\b"),
             ("TrueHD", r"truehd"),
             ("WebRip", r"\bweb[ ._-]?(rip|dl|hd)\b|\bwebr\b")]
# Any web download (WEB, WEBRip, WEB-DL, WEB-HD, WebR) is catalogued as WebRip and named "WebR" by the renamer.
# A bare "web" only counts after the title ("Charlotte's Web" is a title, "Avedon 2026 1080p WEB" a release).
QUALITY_RX_ANY = re.compile("|".join(rx for _, rx in QUALITY_RX), re.I)
WEB_RX = re.compile(r"\bweb(?:[ ._-]?(?:rip|dl|hd|r))?\b", re.I)
# Release-name words that mark the end of the title part.
TAG_RX = re.compile(r"\b(2160p|1080p|1080i|720p|576p|480p|4k|uhd|bluray|blu-ray|bdrip|brrip|web-?dl|web-?rip|webrip|webr|web-?hd|"
                    r"hdrip|dvdrip|dvd5|dvd9|hdtv|[xh][ .]?26[45]|hevc|xvid|divx|mp4|mkv|remux|truehd|atmos|dts|ac3|"
                    r"aac|10bit|hdr|3d|h-?sbs|half-?sbs|extended|unrated|remastered|proper|repack)\b", re.I)
YEAR_RX = re.compile(r"[\[(\s._-]((?:19[0-9]|20[0-9])[0-9])(?=[\])\s._-]|$)")
SEASON_RX = re.compile(r"\b(?:s(\d{1,2})(?:e\d{1,3})?|season[ ._-]?(\d{1,2}))\b", re.I)
# A download site's name in front: "www.UIndex.org    -    Backrooms 2026 ...", "[ www.Site.com ] - Title"
SITE_PREFIX_RX = re.compile(r"^\s*\[?\s*(?:www\.[\w.-]+|[\w-]+\.(?:org|com|net|to|cc|xyz))\s*\]?\s*-\s+", re.I)
# A performer's films named "<performer> - <year> - <title> - <tags>": "elvis presley - 1956 - love me tender - xvid.avi"
# ...also with the pack's running number before the year: "Three Stooges - 001 - 1934 - Woman Haters.avi"
PERFORMER_YEAR_RX = re.compile(r"^(?P<pre>[^\d\[\]()]{2,}?)\s+-\s+(?:\d{1,3}\s+-\s+)?(?P<year>(?:19|20)\d\d)\s+-\s+(?P<rest>\S.*)$")
# The running number of a pack's entries: "01-Lupin III ...", "10 - The Great Longneck Migration"
ORDER_RX = re.compile(r"^\s*\d{1,2}\s*[-.]\s*(?=[^\d\s])")
# ...or only a space after a two-digit number: "01 The Lovebug", "02 Herbie Rides Again" (only when a pack is numbered
# so: "12 Strong" elsewhere is a title)
SPACED_ORDER_RX = re.compile(r"^\s*\d{2}\s+(?=[A-Za-z])")
# A pack whose entries start with their year: "1970 - Hercules in New York", "1967 - Asterix The Gaul"
YEAR_FIRST_RX = re.compile(r"^\s*((?:19|20)\d\d)\s*[-.]\s+(?=\S)")
VOLUME_RX = re.compile(r"(?i)[\s._-]*\b(?:vol(?:ume)?)\.?\s*\d{1,2}$")
# Disc images named by their disc type in front: "DVD5 - Arisan Disc 1.iso", "VCD - Selendang Rocker 1.nrg"
MEDIA_PREFIX_RX = re.compile(r"^\s*(DVD5|DVD9|DVD|SVCD|VCD|BD25|BD50)\s*-\s+", re.I)
DISC_IMAGE_EXT = {".iso", ".nrg", ".img"}
# A remark in brackets after the title: "Jomblo (Incomplete)", "Oshin (Not Original)" (a year is not a remark)
NOTE_RX = re.compile(r"\s*[(\[]\s*([^()\[\]]*?[A-Za-z][^()\[\]]*?)\s*[)\]]\s*$")
# "Arisan Disc 1" -> "Arisan - Disc 1", so matching can try the title without the disc number
DISC_NO_RX = re.compile(r"(?i)\s*-?\s*\b(disc|disk|cd|dvd)[ ._-]?(\d{1,2})$")


# The film's language as the collection writes it after the year: "Emergency Declaration [2022] KR TrueHD".
LANG_CODES = {
    "KR": "Korean", "CN": "Chinese", "HK": "Cantonese", "TW": "Taiwanese", "JP": "Japanese", "ID": "Indonesian",
    "TH": "Thai", "PH": "Filipino", "VN": "Vietnamese", "MY": "Malay", "IN": "Indian", "HI": "Hindi",
    "FR": "French", "IT": "Italian", "ITA": "Italian", "DE": "German", "SP": "Spanish", "ES": "Spanish",
    "PT": "Portuguese", "BR": "Portuguese", "NL": "Dutch", "DN": "Danish", "DK": "Danish", "SW": "Swedish",
    "SE": "Swedish", "NO": "Norwegian", "FI": "Finnish", "RU": "Russian", "PL": "Polish", "TR": "Turkish",
    "AR": "Arabic", "IR": "Persian", "GR": "Greek", "HU": "Hungarian", "CZ": "Czech", "IS": "Icelandic",
    "EN": "English",
}
NOSUB_RX = re.compile(r"(?<![a-z])no[ ._-]?subs?(?![a-z])", re.I)


def name_flags(name):
    """(language code or None, NoSub) from the words after the year of a folder name: "X [2022] KR NoSub" ->
    ("KR", True). NoSub means subtitles were searched for and none exist. The title part is never read, so a film
    called "No" or "It" is not taken for a language."""
    base = os.path.splitext(name)[0] if os.path.splitext(name)[1].lower() in VIDEO_EXT else name
    m = None
    for cand in YEAR_RX.finditer(" " + base):
        m = cand
    tail = base[m.end(1) - 1:] if m else ""
    lang = None
    for tok in re.findall(r"[A-Za-z]+", tail):
        if tok.isupper() and tok in LANG_CODES:     # written in capitals, as the collection does
            lang = tok
            break
    return lang, bool(NOSUB_RX.search(tail if m else base[-12:]))


def parse_name(name, collection=None):
    """Guess title, year, quality, edition and season from a folder or file name. With the collection (pack) it is
    in, "<collection> - <year> - <title>" names its film after the year ("elvis presley - 1956 - love me tender")."""
    base = name
    if os.path.splitext(name)[1].lower() in VIDEO_EXT:
        base = os.path.splitext(name)[0]
    base = SITE_PREFIX_RX.sub("", base) or base
    media = None
    pm = MEDIA_PREFIX_RX.match(base)
    if pm and base[pm.end():].strip():
        media = pm.group(1).upper()
        base = base[pm.end():]
    forced_year = None
    pm2 = PERFORMER_YEAR_RX.match(base) if collection else None
    if pm2 and not TAG_RX.match(pm2["rest"]) and db.norm(pm2["pre"]) and db.norm(pm2["pre"]) in db.norm(collection):
        forced_year = int(pm2["year"])
        base = pm2["rest"]
    note = None
    nm = NOTE_RX.search(base)
    if nm and (media or os.path.splitext(name)[1].lower() in DISC_IMAGE_EXT) and not YEAR_RX.search(" " + nm.group(0)) and nm.start() > 0 and not TAG_RX.search(nm.group(1)) \
            and not QUALITY_RX_ANY.search(nm.group(1)):
        note = nm.group(1).strip()
        base = base[:nm.start()]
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
    if forced_year:
        year = year or forced_year
    title = re.sub(r"[\[(]\s*$", "", title)
    title = re.sub(r"\s+", " ", title).strip(" -_.[](){}")
    if not title:
        title = re.sub(r"\s+", " ", re.sub(r"[._]", " ", base)).strip()
    quality = next((q for q, rx in QUALITY_RX if re.search(rx, low)), None)
    remark = None
    if re.search(r"\b3d\b|anaglyph", low) or re.search(r"sbs|\bou\b|\btab\b", low):
        remark = next((r for r, rx in REMARK_RX[:5] if re.search(rx, low)), "3D-HALFSBS" if re.search(r"\b3d\b", low) else None)
    web = bool(re.search(REMARK_RX[-1][1], low) or WEB_RX.search(low[cut:]))
    if not remark:
        remark = next((r for r, rx in REMARK_RX[5:-1] if re.search(rx, low)), None) or ("WebRip" if web else None)
    if forced_year:
        # remarks in brackets are not the title: "Pardon My Backfire (red-blue 3D version) (Shemp)",
        # "Punch Drunks (Color DVD)"; the 3D stays the edition, the rest goes to the note
        notes = [n.strip() for n in re.findall(r"\(([^()]*)\)", base) if n.strip() and not TAG_RX.search(n)]
        title = re.sub(r"\s*\([^()]*(?:\)|$)", "", title).strip(" -_.") or title
        note = note or (", ".join(notes) or None)
    if forced_year and title == title.lower():
        title = string.capwords(title)                   # "love me tender" -> "Love Me Tender"
    if media:
        remark = remark or media
        d = DISC_NO_RX.search(title)
        if d and d.start() > 0:
            title = f"{title[:d.start()].rstrip(' -')} - {d.group(1).capitalize()} {int(d.group(2))}"
    return {"title": title, "year": year, "quality": quality, "remark": remark, "season": season, "web": web,
            "note": note}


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
    info = parse_name(name, collection)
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
        "collection": collection, "main_file": main, "note": info.get("note"),
    }


# ---------------------------------------------------------------- series
#
# A series folder ("Angel S01-05", "Castle - S01-08 [END]", "Baby Faced Beauty") holds season folders
# ("Season 1", "Black Mirror S01", "Season 00") or the episodes directly. It becomes one entry per season,
# with the episode range found in the file names (S01E01, 1x01, E01, Episode 1).

EP_SE_RX = re.compile(r"(?i)(?<![a-z0-9])s(\d{1,2})[ ._-]?e(\d{1,3})(?!\d)")
EP_X_RX = re.compile(r"(?i)(?<![\dx])(\d{1,2})x(\d{2,3})(?![\dp])")
EP_E_RX = re.compile(r"(?i)(?<![a-z0-9])(?:e|ep|episode)[ ._-]?(\d{1,3})(?!\d)")
# The "s" of "Freddy's 2" is not a season: an apostrophe before it keeps it part of the word.
SEASON_TOKEN_RX = re.compile(r"(?i)(?<![a-z0-9'’`])(?:season|series|s)[ ._-]?(\d{1,2})(?![\d])")
SEASON_RANGE_RX = re.compile(r"(?i)(?<![a-z0-9'’`])s(\d{1,2})\s*-\s*s?(\d{1,2})(?!\d)")
SPECIALS_RX = re.compile(r"(?i)^(specials?|extras?)$")
END_RX = re.compile(r"\[\s*(end|complete|completed)\s*\]|\bcomplete( series)?\b", re.I)


def episode_info(filename):
    """(season, episode) from an episode file name; either may be None."""
    base = os.path.splitext(filename)[0]
    m = EP_SE_RX.search(base)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = EP_X_RX.search(base)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = EP_E_RX.search(base)
    if m:
        return None, int(m.group(1))
    return None, None


def season_of_dir(name):
    """Season number a folder name stands for ("Season 2", "S02", "Black Mirror S02", "Specials" -> 0)."""
    if SPECIALS_RX.match(name.strip()):
        return 0
    if SEASON_RANGE_RX.search(name):
        return None
    m = SEASON_TOKEN_RX.search(name)
    return int(m.group(1)) if m else None


def _season_title_part(name):
    return db.norm(SEASON_TOKEN_RX.sub(" ", name))


def has_season_subdirs(path):
    """True when the sub-folders are this series' seasons: they carry a season number and,
    apart from it, the same name ("Black Mirror S01", "Black Mirror S02") or none ("Season 1")."""
    try:
        subs = [e.name for e in os.scandir(path) if e.is_dir() and e.name.lower() not in SKIP_DIRS]
    except OSError:
        return False
    seasonal = [n for n in subs if season_of_dir(n) is not None]
    if not seasonal or len(seasonal) * 2 < len(subs):
        return False
    if not any(season_of_dir(n) for n in seasonal):
        return False     # only "Extras" / "Specials": a film's bonus material ("Hot Fuzz [2007]\\Extras"), not seasons
    return len({_season_title_part(n) for n in seasonal} - {""}) <= 1


def looks_like_series(path, name, nested=True):
    """Is this folder a series? By its name (S01, S01-05, Season 2), its season sub-folders,
    or episode-numbered videos (all of them when nested, else only those directly inside)."""
    if SEASON_RANGE_RX.search(name) or SEASON_TOKEN_RX.search(name):
        return True
    if has_season_subdirs(path):
        return True
    count = 0
    walker = os.walk(path, onerror=lambda e: None) if nested else [next(os.walk(path, onerror=lambda e: None), (path, [], []))]
    for root, dirs, files in walker:
        dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS]
        for f in files:
            if os.path.splitext(f)[1].lower() in VIDEO_EXT and episode_info(f)[1] is not None:
                count += 1
                if count >= 2:
                    return True
    return False


YEARS_IN_BRACKETS_RX = re.compile(r"[\[(]\s*((?:19|20)\d\d)(?:\s*-\s*(?:19|20)?\d{2,4})?\s*[\])]")


# "Seasons 01-09", "Season 1 - 5", "Complete Seasons 1 to 3": not part of the series' title
SEASONS_WORDS_RX = re.compile(r"(?i)(?<![a-z0-9])(?:complete\s+)?seasons?[ ._-]*\d{1,2}(?:\s*(?:-|to|&)\s*\d{1,2})?(?!\d)")


def _series_title_year(name):
    clean = SEASONS_WORDS_RX.sub(" ", END_RX.sub(" ", name))
    years = [int(y) for y in re.findall(r"(?<!\d)(19\d\d|20\d\d)(?!\d)", clean)]
    clean = YEARS_IN_BRACKETS_RX.sub(" ", clean)
    info = parse_name(clean)
    title = re.sub(r"[\s\-_.\[(]+$", "", info["title"]).strip() or name
    return title, (min(years) if years else info["year"])


def _episodes_text(eps, videos):
    if eps:
        lo, hi = min(eps), max(eps)
        return str(lo) if lo == hi else f"{lo}-{hi}"
    return f"{videos} episodes" if videos > 1 else ("1 episode" if videos else None)


def _most_common(values):
    values = [v for v in values if v]
    return max(set(values), key=values.count) if values else None


def series_entries(path, name):
    """One entry per season found in a series folder."""
    title, year = _series_title_year(name)
    folder = parse_name(END_RX.sub(" ", name))
    single = season_of_dir(name)              # "Andor S01": files without a season are season 1
    groups = {}
    for root, dirs, files in os.walk(path, onerror=lambda e: None):
        dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS]
        rel = os.path.relpath(root, path)
        parts = [] if rel == "." else rel.split(os.sep)
        dir_season = next((season_of_dir(x) for x in reversed(parts) if season_of_dir(x) is not None), None)
        for f in files:
            try:
                size = os.path.getsize(os.path.join(root, f))
            except OSError:
                continue
            is_video = os.path.splitext(f)[1].lower() in VIDEO_EXT
            fs, ep = episode_info(f)
            season = fs if fs is not None else dir_season if dir_season is not None else single
            g = groups.setdefault(season, {"size": 0, "videos": 0, "eps": set(), "names": [], "dirs": set()})
            g["size"] += size
            if is_video:
                g["videos"] += 1
                g["names"].append(f)
                g["dirs"].add(root)
                if ep is not None:
                    g["eps"].add(ep)
    out = []
    for season in sorted((k for k, g in groups.items() if g["videos"]), key=lambda k: (k is None, k or 0)):
        g = groups[season]
        parsed = [parse_name(n) for n in g["names"]]
        numbered = any(k is not None for k, x in groups.items() if x["videos"])
        label = ("Extras" if numbered else None) if season is None else ("Specials" if season == 0 else str(season))
        out.append({
            "path": next(iter(g["dirs"])) if len(g["dirs"]) == 1 else path,
            "name": name + (f" / Season {label}" if label and label.isdigit() else f" / {label}" if label else ""),
            "is_dir": True, "size_bytes": g["size"], "videos": g["videos"],
            "title": title, "year": year,
            "quality": folder["quality"] or _most_common(p["quality"] for p in parsed),
            "remark": folder["remark"] or _most_common(p["remark"] for p in parsed),
            "container": _most_common(os.path.splitext(n)[1][1:].upper() for n in g["names"]),
            "kind": "series", "season": label,
            "episodes": _episodes_text(set() if label == "Extras" else g["eps"], g["videos"]),
            "collection": None, "main_file": min(g["names"], key=str.lower),
        })
    if len(out) == 1 and groups.get(None) and out[0]["season"] is None:
        out[0]["name"] = name
    return out


def _listdir(path):
    try:
        with os.scandir(path) as it:
            return sorted(it, key=lambda e: e.name.lower())
    except OSError as e:
        raise ValueError(f"Cannot read {path}: {e.strerror or e}")


SPECIAL_REMARK_RX = re.compile(r"^(3D|TrueHD)", re.I)


def folder_tags(path):
    """Quality and edition written on the folders a scan starts in: "\\\\saxonnuc\\jk8tba\\1080p TrueHD" -> 1080p, TrueHD.
    The nearest folder wins; the drive or share itself is not read."""
    rest = os.path.splitdrive(path)[1]
    quality = remark = None
    for part in reversed([p for p in re.split(r"[\\/]+", rest) if p]):
        info = parse_name(part)
        quality = quality or info["quality"]
        remark = remark or info["remark"]
    return quality, remark


def _inherit(entries, quality, remark):
    """Fill what an entry's own names do not say from the folder tags. A 3D or TrueHD folder also wins over
    WebRip: you keep those copies there on purpose."""
    for e in entries:
        e["quality"] = e["quality"] or quality
        if remark and (not e["remark"] or (e["remark"] == "WebRip" and SPECIAL_REMARK_RX.match(remark))):
            e["remark"] = remark
    return entries


NOT_A_TITLE_BYTES = 100_000_000     # a folder without videos smaller than this is skipped


def scan(path, progress=None):
    """Detect the titles in a folder. Returns a list of entries (nothing is written).
    progress(done, total, name) is called before each entry of the folder is read (it may raise to stop)."""
    path = os.path.abspath(os.path.expanduser(path.strip().strip('"')))
    if not os.path.isdir(path):
        raise ValueError(f"Folder not found: {path}")
    path_out, entries = _scan(path, progress)
    # a small folder with no video in it is not a title: the disk maker's software ("Seagate", "WD SmartWare"),
    # backups, notes. A film still packed in RAR files is big, so it stays.
    entries = [e for e in entries if not (e.get("is_dir") and e.get("videos") == 0 and (e.get("size_bytes") or 0) < NOT_A_TITLE_BYTES)]
    entries = _inherit(entries, *folder_tags(path))
    anime_start = is_anime_path(path)
    for e in entries:
        # the scan starts in an anime folder, or the entry sits in one inside it ("x\done\Anime\Urotsukidoji")
        inside = os.path.relpath(os.path.dirname(e["path"]), path) if e.get("path") else "."
        if (anime_start or (inside != "." and is_anime_path(inside))) and e.get("kind") in ("movie", "series", "short"):
            e["kind"] = "anime"
    return path_out, entries


ANIME_RX = re.compile(r"anim[eé]s?(?![a-z])", re.I)


def is_anime_path(path):
    """Does a scan start in an anime folder ("D:\\Anime", "\\\\server\\share\\Anime Movies")? The share or drive itself counts too."""
    return bool(ANIME_RX.search(path))


def _scan(path, progress=None):
    report = progress or (lambda *a: None)
    root_name = os.path.basename(path.rstrip("\\/")) or path
    report(0, 1, root_name)
    if looks_like_series(path, root_name, nested=False):
        out = series_entries(path, root_name)
        report(1, 1, None)
        return path, out
    out = []
    listed = [e for e in _listdir(path) if e.name.lower() not in SKIP_DIRS and not e.name.startswith(".")]
    for n, e in enumerate(listed):
        report(n, len(listed), e.name)
        out.extend(_entries_of(e, lambda child, n=n: report(n, len(listed), child)))
    report(len(listed), len(listed), None)
    return path, out


def _entries_of(e, report, depth=0):
    """The scan entries of one item of a folder: a title, a [PACK] collection's titles, a series' seasons, or the
    titles inside a category folder ("Series", "Movies", "1080p TrueHD"), which is looked through."""
    is_dir = e.is_dir(follow_symlinks=False)
    if is_dir and e.name.upper().startswith("[PACK]") and _pack_is_one_series(e.path):
        return series_entries(e.path, e.name[6:].strip() or e.name)   # "[PACK] Band of Brothers": E01...E10
    if is_dir and e.name.upper().startswith("[PACK]"):
        coll = e.name[6:].strip() or None
        out = []
        children = [c for c in _listdir(e.path) if c.is_dir(follow_symlinks=False)
                    or os.path.splitext(c.name)[1].lower() in VIDEO_EXT]
        numbered = sum(bool(ORDER_RX.match(c.name)) for c in children) >= 2
        spaced = not numbered and sum(bool(SPACED_ORDER_RX.match(c.name)) for c in children) >= 2
        year_first = sum(bool(YEAR_FIRST_RX.match(c.name)) for c in children) >= 2
        for c in children:
            cdir = c.is_dir(follow_symlinks=False)
            report(f"{e.name} / {c.name}")
            if cdir and looks_like_series(c.path, c.name):
                # "Mr Bean Vol 2" holding "Episode 06 – ..." to "Episode 10 – ...": that series' episodes 6-10
                for s in series_entries(c.path, c.name):
                    s["title"] = VOLUME_RX.sub("", s["title"]).strip() or s["title"]
                    s["collection"] = s.get("collection") or coll
                    out.append(s)
                continue
            if cdir and is_film_shelf(c.path, coll):
                # "Charlie Chaplin Vol. 1" holding "A Busy Day 1914.mkv", "A Dogs Life 1918.mkv"...: each a title
                for f in _listdir(c.path):
                    if not f.is_dir() and os.path.splitext(f.name)[1].lower() in VIDEO_EXT:
                        out.append(_entry(f.path, f.name, False, coll))
                continue
            ent = _entry(c.path, c.name, cdir, coll)
            yf = YEAR_FIRST_RX.match(c.name) if year_first else None
            if yf:
                # "1970 - Hercules in New York": the year in front is the release year, unless the rest names one
                rest = parse_name(c.name[yf.end():], coll)
                if int(yf.group(1)) <= datetime.date.today().year + 1:
                    ent["title"] = rest["title"]
                    ent["year"] = rest["year"] or int(yf.group(1))
                    for k in ("quality", "remark", "season"):
                        ent[k] = ent.get(k) or rest[k]
            elif spaced and SPACED_ORDER_RX.match(ent["title"]):
                ent["title"] = SPACED_ORDER_RX.sub("", ent["title"]).strip() or ent["title"]
            if numbered:
                t = ORDER_RX.sub("", ent["title"]).strip() or ent["title"]
                if t == ent["title"] and ORDER_RX.match(c.name):
                    # "06.Jubal.1956.DVDRip": the dots became spaces before the number could go ("06 Jubal")
                    t = SPACED_ORDER_RX.sub("", t).strip() or t
                # a numbered film without a year ("10 - The Great Longneck Migration" in "[PACK] Land Before Time")
                # is named after the pack, or it matches any film of that name
                if coll and not ent["year"] and db.norm(coll) not in db.norm(t):
                    t = f"{coll} - {t}"
                ent["title"] = t
            out.append(ent)
        return out
    if is_dir and depth < CATEGORY_MAX_DEPTH and is_category(e.path, e.name):
        out = []
        for c in _listdir(e.path):
            if c.name.lower() in SKIP_DIRS or c.name.startswith("."):
                continue
            report(f"{e.name} / {c.name}")
            out.extend(_entries_of(c, lambda child, c=c: report(f"{e.name} / {child}"), depth + 1))
        info = parse_name(e.name)
        _inherit(out, info["quality"], info["remark"])        # "1080p TrueHD": the titles inside are 1080p TrueHD
        if COLLECTION_DIR_RX.search(e.name):        # "Super Mario Collection (TV Series, Cartoons & Movies)" -> Super Mario
            name = COLLECTION_DIR_RX.sub(" ", re.sub(r"[\[(][^\])]*[\])]", " ", e.name))
            name = re.sub(r"\s+", " ", name).strip(" -_.") or e.name
            for x in out:
                x["collection"] = x.get("collection") or name
        return out
    if is_dir and looks_like_series(e.path, e.name):
        return series_entries(e.path, e.name)
    if is_dir or os.path.splitext(e.name)[1].lower() in VIDEO_EXT:
        ent = _entry(e.path, e.name, is_dir)
        if ent["videos"] or ent["size_bytes"]:
            return [ent]
    return []


def _pack_is_one_series(path):
    """A "[PACK]" folder that holds the episodes of one show (at least two episode-numbered videos, and they are
    most of what it holds) is that series, not a collection of separate titles."""
    try:
        items = [c for c in _listdir(path) if c.name.lower() not in SKIP_DIRS and not c.name.startswith(".")
                 and not (c.is_dir() and PART_DIR_RX.match(c.name))]
    except ValueError:
        return False
    titles = [c for c in items if c.is_dir() or os.path.splitext(c.name)[1].lower() in VIDEO_EXT]
    episodes = [c for c in titles if not c.is_dir() and episode_info(c.name)[1] is not None]
    return len(episodes) >= 2 and len(episodes) * 2 > len(titles)


CATEGORY_MAX_DEPTH = 3
# Sub-folders that belong to one title rather than being titles of their own
PART_DIR_RX = re.compile(r"(?i)^(extras?|featurettes?|bonus|behind[ ._-]the[ ._-]scenes|deleted[ ._-]scenes|trailers?|"
                         r"specials?|subs?|subtitles?|samples?|artwork|covers?|scans?|bdmv|video_ts|audio_ts|certificate|"
                         r"(cd|dvd|disc|disk|part)[ ._-]?\d{1,2})$")
COLLECTION_DIR_RX = re.compile(r"(?i)\b(collection|trilogy|quadrilogy|saga|anthology|box[ ._-]?set)\b")
BIG_VIDEO = 50 * 1000 * 1000


def is_category(path, name):
    """Is this folder a category that holds separate titles ("Series", "Movies", "1080p TrueHD", "Kids"), rather than
    one title? Its name has no year or season, it holds no film of its own, its sub-folders are not seasons,
    episodes or parts, and most of them are titles: a year or season in the name, a series, or a video inside."""
    if YEAR_RX.search(f" {name} ") or SEASON_TOKEN_RX.search(name) or SEASON_RANGE_RX.search(name):
        return False
    try:
        items = list(os.scandir(path))
    except OSError:
        return False
    if is_disc_image_shelf(items):
        return True
    subs = []
    for i in items:
        try:
            if i.is_file() and os.path.splitext(i.name)[1].lower() in VIDEO_EXT and i.stat().st_size >= BIG_VIDEO:
                return False                               # a film (or episode) of its own: one title
            if i.is_dir() and i.name.lower() not in SKIP_DIRS and not i.name.startswith("."):
                subs.append(i)
        except OSError:
            continue
    if len(subs) < 2 or any(PART_DIR_RX.match(d.name) for d in subs):
        return False
    if has_season_subdirs(path):
        return False
    # Seasons of one show, whatever follows the season number ("Penn.and.Teller.Bullshit.S01.DVDRip.XviD-FQM",
    # "...S02...-FFNDVD"): a series, not a category
    shows = set()
    seasonal = 0
    for d in subs:
        m = SEASON_TOKEN_RX.search(d.name) or SEASON_RANGE_RX.search(d.name)
        if m:
            seasonal += 1
            shows.add(db.norm(d.name[:m.start()]))
    if seasonal * 2 >= len(subs) and len(shows - {""}) <= 1:
        return False
    if sum(episode_info(d.name + ".x")[1] is not None for d in subs) * 2 >= len(subs):
        return False                                       # episodes, each in its own folder
    titled = 0
    for d in subs:
        if YEAR_RX.search(f" {d.name} ") or SEASON_TOKEN_RX.search(d.name) or SEASON_RANGE_RX.search(d.name) \
                or d.name.upper().startswith("[PACK]") or _holds_video(d.path) or looks_like_series(d.path, d.name, nested=False):
            titled += 1
    return titled >= 2 and titled * 2 >= len(subs)


def is_film_shelf(path, collection=None):
    """A folder of loose films each named with its own year ("Charlie Chaplin Vol. 1": "A Busy Day 1914.mkv",
    "A Dogs Life 1918.mkv", ...): at least three big videos, nearly all with a year, of at least three titles, and
    no episode numbers. Inside a pack, videos named "<pack> - <year> - <title>" (the Three Stooges' "Movies",
    "Special" and "3D" folders) are films of their own however few there are."""
    try:
        items = list(os.scandir(path))
    except OSError:
        return False
    vids, dated, titles, named = 0, 0, set(), 0
    for i in items:
        try:
            if not i.is_file() or os.path.splitext(i.name)[1].lower() not in VIDEO_EXT or i.stat().st_size < BIG_VIDEO:
                continue
        except OSError:
            continue
        if episode_info(i.name)[1] is not None:
            return False
        vids += 1
        info = parse_name(i.name)
        pm = PERFORMER_YEAR_RX.match(os.path.splitext(i.name)[0]) if collection else None
        if pm and db.norm(pm["pre"]) and db.norm(pm["pre"]) in db.norm(collection):
            named += 1
        if info["year"]:
            dated += 1
        titles.add(db.norm(info["title"]))
    if named and named == vids and not any(i.is_dir() for i in items if not i.name.startswith(".")):
        return True
    return vids >= 3 and len(titles) >= 3 and dated >= 0.8 * vids


def is_disc_image_shelf(items):
    """A folder of disc images, each a title of its own ("Movies DVD": "DVD5 - Arisan Disc 1.iso", "DVD5 - Bravo.iso",
    ...): at least two images of at least two different titles, and its big videos are mostly images. The discs of
    one film (only "X Disc 1" and "X Disc 2") stay one title."""
    images, other, titles = 0, 0, set()
    for i in items:
        try:
            ext = os.path.splitext(i.name)[1].lower()
            if not i.is_file() or ext not in VIDEO_EXT or i.stat().st_size < BIG_VIDEO:
                continue
        except OSError:
            continue
        if ext in DISC_IMAGE_EXT:
            images += 1
            t = parse_name(i.name)["title"]
            titles.add(db.norm(DISC_NO_RX.sub("", re.sub(r"(?i)\s*-?\s*\bpart[ ._-]?\d{1,2}$", "", t))))
        else:
            other += 1
    return images >= 2 and len(titles) >= 2 and images > other


def _holds_video(path):
    try:
        return any(os.path.splitext(n)[1].lower() in VIDEO_EXT for n in os.listdir(path))
    except OSError:
        return False


def mark_existing(conn, entries):
    """Attach catalogue entries that look like the same title (same normalised title, same or unknown year)."""
    by_title = {}
    for r in conn.execute("SELECT id, title, year, drive, quality, remark, size_bytes, season, episodes FROM items"):
        by_title.setdefault(db.norm(r["title"]), []).append(dict(r))
    for e in entries:
        cands = by_title.get(db.norm(e["title"]), [])
        e["existing"] = [c for c in cands if (not e["year"] or not c["year"] or c["year"] == e["year"])
                         and (e.get("kind") not in db.SERIES_KINDS or not e.get("season") or c.get("season") == e["season"])]


def _rel(path):
    """A path without its drive or share, lower case, with "\\" separators: comparable across drive letters."""
    return re.sub(r"[\\/]+", lambda m: "\\", os.path.splitdrive(path or "")[1]).strip("\\").lower()


def match_drive(conn, drive, entries, scanned=None):
    """For a rescan: pair each scan entry with the title already recorded on that drive (same title,
    compatible year, same season and, when both have one, the same episode range). Sets entry["match"]
    and entry["status"] (new / same / changed) and returns the drive's titles the scan did not find.

    scanned is the folder that was scanned. When it is a folder inside the disk ("E:\\1080p"), titles a
    scan found in another folder of the disk ("E:\\2160p\\...") are neither matched nor reported missing;
    titles never found by a scan (no recorded path) are matched, and the unmatched ones are reported with
    unknown_place, because they may well be in a folder that was not scanned."""
    from metadata import similarity

    rows = [dict(r) for r in conn.execute(
        "SELECT i.id, i.title, i.year, i.kind, i.season, i.episodes, i.size_bytes, i.quality, i.container, "
        "i.remark, i.collection, i.action_plan, i.imdb_id, i.scan_path, i.subtitle, i.audio, i.scanned_at, "
        "i.match_source, i.files IS NOT NULL AS has_files, "
        "t.title AS imdb_title FROM items i "
        "LEFT JOIN titles t ON t.imdb_id = i.imdb_id WHERE i.drive = ? ORDER BY i.id", (drive,))]
    scope = _rel(scanned) if scanned else ""
    if scope:
        def inside(r):
            rel = _rel(r["scan_path"])
            return rel == scope or rel.startswith(scope + "\\")
        rows = [r for r in rows if not r["scan_path"] or inside(r)]
        for r in rows:
            r["unknown_place"] = not r["scan_path"]
    used = set()
    # The seasons of one series answer to each other's names: season 1 recorded as "The Smurfs" and
    # seasons 2-9 as "The Smurfs Seasons 01-09" are all found by either name.
    series_names = {}
    for r in rows:
        if r["kind"] in db.SERIES_KINDS and r["imdb_id"]:
            series_names.setdefault(r["imdb_id"], set()).update(x for x in (r["title"], r["imdb_title"]) if x)

    def score(e, r):
        if (e.get("season") or None) != (r["season"] or None):
            return None
        if e.get("year") and r["year"] and abs(int(e["year"]) - int(r["year"])) > 1:
            return None
        names = series_names.get(r["imdb_id"]) if r["kind"] in db.SERIES_KINDS else None
        names = names or {x for x in (r["title"], r["imdb_title"]) if x}
        if db.norm(e["title"]) == db.norm(r["title"]):
            s = 10
        elif any(similarity(e["title"], n) >= 0.9 for n in names):
            s = 5
        else:
            return None
        if e.get("episodes") and r["episodes"]:
            s += 2 if e["episodes"] == r["episodes"] else -1
        if e.get("year") and r["year"] == int(e["year"]):
            s += 1
        if e.get("remark") == r["remark"]:
            s += 1
        if e.get("quality") == r["quality"]:
            s += 1
        return s

    # The folder or file recorded for a title is that title, whatever its name says now: matching may have
    # changed the title to IMDb's ("Anderson Falls [2020]" became "Darkness Falls") or corrected the year.
    by_path = {}
    for r in rows:
        if r["scan_path"]:
            by_path.setdefault(_rel(r["scan_path"]), []).append(r)
    pre = {}
    for i, e in enumerate(entries):
        for r in by_path.get(_rel(e.get("path")), []):
            if (r["id"] not in used and (e.get("season") or None) == (r["season"] or None)
                    and (not e.get("episodes") or not r["episodes"] or e["episodes"] == r["episodes"])):
                used.add(r["id"])
                pre[i] = r
                break

    for i, e in enumerate(entries):
        best = (0, pre[i]) if i in pre else None
        for r in rows if i not in pre else ():
            if r["id"] in used:
                continue
            sc = score(e, r)
            if sc is not None and (best is None or sc > best[0]):
                best = (sc, r)
        if not best:
            e["match"], e["status"] = None, "new"
            continue
        r = best[1]
        used.add(r["id"])
        e["match"] = r
        changed = [k for k in ("size_bytes", "quality", "container", "remark", "episodes")
                   if e.get(k) not in (None, "") and str(e.get(k)) != str(r[k] if r[k] is not None else "")]
        # The name reads differently now than the catalogued title and IMDb's (the scanner learned to read it:
        # "elvis presley - 1956 - love me tender" was catalogued as "elvis presley"): offer the new title. Titles
        # matched by hand keep theirs, except that a pack's running number caught in a title ("05 - The Mysterious
        # Island", from before the scanner dropped it) is always taken out.
        # ...and so is a pack's year caught in front of a title ("1987 - Predator", before year-first packs were read)
        bare = YEAR_FIRST_RX.sub("", ORDER_RX.sub("", r["title"] or ""))   # not "8-Bit Christmas": the new title must end in the rest
        numbered = bare != (r["title"] or "") and not ORDER_RX.match(e.get("title") or "") \
            and not YEAR_FIRST_RX.match(e.get("title") or "") \
            and bool(db.norm(bare)) and db.norm(e.get("title") or "").endswith(db.norm(bare))
        if i in pre and e.get("title") and (numbered or (r["match_source"] != "manual" and
                db.norm(e["title"]) not in {db.norm(r["title"] or ""), db.norm(r["imdb_title"] or "")})):
            changed.append("title")
        if i in pre and db.is_series(e.get("kind")) and r["kind"] == "movie":
            changed.append("kind")                         # "Mr Bean Vol 2" is episodes 6-10, not a film
        e["status"] = "changed" if changed else "same"
        e["changes"] = changed
    return [r for r in rows if r["id"] not in used]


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
