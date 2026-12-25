"""Find and download subtitles from OpenSubtitles.com (its official REST API) and save them next to the video.

Needs an API key (a free "API consumer" on opensubtitles.com). Downloads count against a daily quota: without a
login OpenSubtitles allows a few per IP address, with a free account more; the answer of every download says how
many are left. Searching is free.
"""
import os
import re
import struct
import threading
import time

import requests

import db
import scanner
import subtitles

API = "https://api.opensubtitles.com/api/v1"
USER_AGENT = "CineVault v1.0"

LANGS = {"en": "English", "id": "Indonesian", "ms": "Malay", "nl": "Dutch", "de": "German", "fr": "French",
         "es": "Spanish", "pt-pt": "Portuguese", "it": "Italian", "zh-cn": "Chinese (simplified)",
         "zh-tw": "Chinese (traditional)", "ja": "Japanese", "ko": "Korean", "th": "Thai", "vi": "Vietnamese",
         "ar": "Arabic"}


EXTRA_RX = re.compile(r"\b(extras?|featurettes?|trailers?|behind[ ._-]the[ ._-]scenes|deleted[ ._-]scenes|bonus|interviews?)\b",
                      re.I)


class SubtitleError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


def settings(conn):
    return {"key": os.environ.get("OPENSUBTITLES_API_KEY") or db.get_setting(conn, "opensubtitles_api_key"),
            "user": db.get_setting(conn, "opensubtitles_user"),
            "password": db.get_setting(conn, "opensubtitles_password")}


_token = {}            # (key, user) -> (token, base_url, time)
_replaced = {}         # subtitle path -> the file it replaced (bytes), or None when it was new
_lock = threading.Lock()


def _headers(cfg, token=None):
    h = {"Api-Key": cfg["key"], "User-Agent": USER_AGENT, "Accept": "application/json"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def _error(r):
    try:
        data = r.json()
        msg = data.get("message") or data.get("errors") or r.text
        if isinstance(msg, list):
            msg = "; ".join(map(str, msg))
    except ValueError:
        msg = r.text[:200]
    return str(msg or f"HTTP {r.status_code}")


def login(cfg, fresh=False):
    """(token, base url) for the saved account, or (None, API) without one. Tokens are kept for a day."""
    if not cfg.get("user") or not cfg.get("password"):
        return None, API
    k = (cfg["key"], cfg["user"])
    with _lock:
        t = _token.get(k)
        if t and not fresh and time.time() - t[2] < 20 * 3600:
            return t[0], t[1]
        try:
            r = requests.post(f"{API}/login", json={"username": cfg["user"], "password": cfg["password"]},
                              headers=_headers(cfg), timeout=20)
        except requests.RequestException as e:
            raise SubtitleError(f"OpenSubtitles did not answer: {e}", 502)
        if r.status_code != 200:
            raise SubtitleError(f"OpenSubtitles login failed: {_error(r)}", 400)
        data = r.json()
        base = data.get("base_url") or "api.opensubtitles.com"
        base = base if base.startswith("http") else f"https://{base}/api/v1"
        _token[k] = (data.get("token"), base, time.time())
        return data.get("token"), base


def test(cfg):
    """Raise SubtitleError when OpenSubtitles does not accept the key (or the login)."""
    if not cfg.get("key"):
        raise SubtitleError("No OpenSubtitles API key saved")
    if cfg.get("user"):
        login(cfg, fresh=True)
        return
    try:
        r = requests.get(f"{API}/infos/formats", headers=_headers(cfg), timeout=20)
    except requests.RequestException as e:
        raise SubtitleError(f"OpenSubtitles did not answer: {e}", 502)
    if r.status_code != 200:
        raise SubtitleError(f"OpenSubtitles did not accept that key: {_error(r)}")


def movie_hash(path):
    """OpenSubtitles' file hash: size plus the 64-bit sums of the first and last 64 KB. Identifies the exact
    release, so subtitles with this hash are timed for this very file."""
    size = os.path.getsize(path)
    if size < 131072:
        return None
    h = size
    with open(path, "rb") as f:
        for pos in (0, size - 65536):
            f.seek(pos)
            buf = f.read(65536)
            for (v,) in struct.iter_unpack("<Q", buf):
                h = (h + v) & 0xFFFFFFFFFFFFFFFF
    return f"{h:016x}"


# --------------------------------------------------------------------------- videos of an item


def item_videos(item, path):
    """The item's video files at its current location, each with the subtitle files already next to it."""
    is_dir = os.path.isdir(path)
    videos, subs = subtitles._files(path, is_dir)
    if item.get("season") and str(item["season"]).isdigit() and is_dir:
        season = int(item["season"])
        own = [v for v in videos if scanner.episode_info(os.path.basename(v))[0] in (season, None)]
        videos = own or videos
    out = []
    # a season's episodes numbered without letters ("[SubsPlease] Show - 01 (720p)", "101 - Title"), read as a scan does
    numbered = {}
    if db.is_series(item.get("kind")) and is_dir:
        by_dir = {}
        for v in videos:
            by_dir.setdefault(os.path.dirname(v), []).append(os.path.basename(v))
        for d, names in by_dir.items():
            numbered.update({os.path.join(d, n): se for n, se in scanner.numbered_episodes(names).items()})
    for v in sorted(videos, key=lambda p: p.lower()):
        stem = os.path.splitext(os.path.basename(v))[0].lower()
        mine = [os.path.basename(s) for s in subs
                if os.path.dirname(s) == os.path.dirname(v) and os.path.basename(s).lower().startswith(stem)]
        season, episode = scanner.episode_info(os.path.basename(v))
        if episode is None and v in numbered:
            season, episode = numbered[v]
        try:
            size = os.path.getsize(v)
        except OSError:
            size = None
        out.append({"file": os.path.relpath(v, path) if is_dir else os.path.basename(v), "size": size,
                    "season": season, "episode": episode, "subs": mine})
    if not is_dir:
        out = out[:1]
    # extras (trailers, featurettes, small clips) after the main videos
    big = max((o["size"] or 0 for o in out), default=0)

    def extra(o):
        if o["episode"] is not None:
            return False
        return bool(EXTRA_RX.search(o["file"])) or bool(big) and (o["size"] or 0) < big * 0.2
    for o in out:
        o["extra"] = extra(o)
    # episodes in their order (season, then episode), the rest by name, extras last
    out.sort(key=lambda o: (o["extra"], o["episode"] is None, o["season"] or 0, o["episode"] or 0, o["file"].lower()))
    return out


def video_path(path, rel):
    """The full path of one of an item's videos, refusing anything outside the item's folder."""
    if not os.path.isdir(path):
        return path
    full = os.path.normpath(os.path.join(path, rel))
    if os.path.commonpath([os.path.normcase(full), os.path.normcase(os.path.normpath(path))]) != \
            os.path.normcase(os.path.normpath(path)) or not os.path.isfile(full):
        raise SubtitleError("That video is not in this title's folder", 400)
    return full


# --------------------------------------------------------------------------- search and download


def _imdb_num(imdb_id):
    m = re.fullmatch(r"tt0*(\d+)", imdb_id or "")
    return m.group(1) if m else None


def search(cfg, item, video, lang, imdb_type=None, episode=None):
    """Subtitles for one video file, best first: those made for this exact file (hash), then trusted uploaders,
    then by downloads."""
    if not cfg.get("key"):
        raise SubtitleError("Add your OpenSubtitles API key in Settings first", 400)
    params = {"languages": lang}
    try:
        h = movie_hash(video)
    except OSError as e:
        raise SubtitleError(f"Could not read {os.path.basename(video)}: {e.strerror or e}", 404)
    if h:
        params["moviehash"] = h
    num = _imdb_num(item.get("imdb_id"))
    info = episode or {}
    is_series = db.is_series(item.get("kind")) or imdb_type == "series"
    season = info.get("season") or (int(item["season"]) if str(item.get("season") or "").isdigit() else None)
    if is_series and num:
        params["parent_imdb_id"] = num
        if season:
            params["season_number"] = season
        if info.get("episode"):
            params["episode_number"] = info["episode"]
    elif num:
        params["imdb_id"] = num
    else:
        params["query"] = item.get("title") or ""
        if item.get("year"):
            params["year"] = item["year"]
        if is_series and season:
            params["season_number"] = season
            if info.get("episode"):
                params["episode_number"] = info["episode"]
    try:
        r = requests.get(f"{API}/subtitles", params=dict(sorted(params.items())), headers=_headers(cfg), timeout=30)
    except requests.RequestException as e:
        raise SubtitleError(f"OpenSubtitles did not answer: {e}", 502)
    if r.status_code != 200:
        raise SubtitleError(f"OpenSubtitles search failed: {_error(r)}", 502)
    out = []
    for d in r.json().get("data") or []:
        a = d.get("attributes") or {}
        files = a.get("files") or []
        if not files:
            continue
        fd = a.get("feature_details") or {}
        out.append({
            "file_id": files[0].get("file_id"), "file_name": files[0].get("file_name"), "parts": len(files),
            "release": a.get("release") or files[0].get("file_name") or "",
            "language": a.get("language"), "downloads": a.get("download_count") or 0,
            "hash_match": bool(a.get("moviehash_match")), "hearing_impaired": bool(a.get("hearing_impaired")),
            "trusted": bool(a.get("from_trusted")), "machine": bool(a.get("machine_translated") or a.get("ai_translated")),
            "fps": a.get("fps"), "uploaded": (a.get("upload_date") or "")[:10],
            "uploader": (a.get("uploader") or {}).get("name"), "url": a.get("url"),
            "feature": fd.get("movie_name") or fd.get("title"), "feature_year": fd.get("year"),
            "season": fd.get("season_number"), "episode": fd.get("episode_number"),
        })
    vi = video_info(video)
    # the folder name usually carries the release name; a video file may be just "movie.mkv"
    names = [os.path.basename(video)]
    if os.path.dirname(video) != os.path.dirname(os.path.dirname(video)):
        names.append(os.path.basename(os.path.dirname(video)))
    mine = {"source": None, "cuts": set(), "group": None}
    for n in names:
        f = release_facts(n)
        mine["source"] = mine["source"] or f["source"]
        mine["group"] = mine["group"] or f["group"]
        mine["cuts"] |= f["cuts"]
    for s in out:
        s["name_match"], s["name_note"] = release_score(mine, s["release"])
        fps = s.get("fps")
        s["fps_differs"] = bool(fps and vi["fps"] and abs(float(fps) - vi["fps"]) > 0.05)
    rank = {"same": 0, "source": 1, None: 2, "differs": 3}
    out.sort(key=lambda s: (not s["hash_match"], rank[s["name_match"]] + 2 * s["fps_differs"], s["machine"],
                            s["parts"] > 1, not s["trusted"], -s["downloads"]))
    return {"results": out, "hash": h, "searched": {k: v for k, v in params.items() if k != "moviehash"},
            "video_info": vi, "release": {**mine, "cuts": sorted(mine["cuts"])}}


# --------------------------------------------------------------------------- does it fit?

MKV_INFO, MKV_TIMESCALE, MKV_DURATION, MKV_DEFAULT_DURATION = 0x1549A966, 0x2AD7B1, 0x4489, 0x23E383


def _mkv_info(path):
    from subtitles import _Reader, _children, _uint, mkv_sections, TRACKS, TRACK_ENTRY, TRACK_TYPE
    with open(path, "rb") as f:
        r = _Reader(f)
        found = mkv_sections(r, (MKV_INFO, TRACKS))
        scale, duration, frame_ns = 1_000_000, None, None
        if MKV_INFO in found:
            for kid, ksize, kdata in list(_children(r, *found[MKV_INFO])):
                f.seek(kdata)
                if kid == MKV_TIMESCALE:
                    scale = _uint(f, ksize) or scale
                elif kid == MKV_DURATION and ksize in (4, 8):
                    duration = struct.unpack(">f" if ksize == 4 else ">d", f.read(ksize))[0]
        if TRACKS in found:
            for eid, esize, data in list(_children(r, *found[TRACKS])):
                if eid != TRACK_ENTRY:
                    continue
                kind = dur = None
                for kid, ksize, kdata in list(_children(r, data, esize)):
                    f.seek(kdata)
                    if kid == TRACK_TYPE:
                        kind = _uint(f, ksize)
                    elif kid == MKV_DEFAULT_DURATION:
                        dur = _uint(f, ksize)
                if kind == 1 and dur:
                    frame_ns = dur
                    break
    return {"duration": duration * scale / 1e9 if duration else None,
            "fps": round(1e9 / frame_ns, 3) if frame_ns else None}


def _mp4_info(path):
    from subtitles import read_moov, _boxes
    moov = read_moov(path)
    duration = fps = None
    for kind, a, b in _boxes(moov):
        if kind == b"mvhd":
            v = moov[a]
            if v == 1:
                scale, dur = int.from_bytes(moov[a + 20:a + 24], "big"), int.from_bytes(moov[a + 24:a + 32], "big")
            else:
                scale, dur = int.from_bytes(moov[a + 12:a + 16], "big"), int.from_bytes(moov[a + 16:a + 20], "big")
            duration = dur / scale if scale else None
        elif kind == b"trak" and fps is None and moov.find(b"vide", a, b) > 0:
            md = moov.find(b"mdhd", a, b)
            st = moov.find(b"stts", a, b)
            if md > 0 and st > 0:
                v = moov[md + 4]
                ts = int.from_bytes(moov[md + (24 if v == 1 else 16):md + (28 if v == 1 else 20)], "big")
                n = int.from_bytes(moov[st + 8:st + 12], "big")
                frames = ticks = 0
                for k in range(min(n, 100000)):        # (frame count, frame length) runs over the whole video
                    at = st + 12 + 8 * k
                    c, d = int.from_bytes(moov[at:at + 4], "big"), int.from_bytes(moov[at + 4:at + 8], "big")
                    frames, ticks = frames + c, ticks + c * d
                if ts and ticks:
                    fps = round(frames * ts / ticks, 3)
    return {"duration": duration, "fps": fps}


def _avi_info(path):
    with open(path, "rb") as f:
        head = f.read(65536)
    if head[:4] != b"RIFF" or head[8:12] != b"AVI ":
        raise ValueError("not an AVI file")
    i = head.find(b"avih")
    if i < 0:
        raise ValueError("no AVI header")
    us, frames = struct.unpack("<I", head[i + 8:i + 12])[0], struct.unpack("<I", head[i + 24:i + 28])[0]
    j = head.find(b"dmlh")                    # OpenDML (files over 1 GB): the real frame count
    if j > 0:
        frames = max(frames, struct.unpack("<I", head[j + 8:j + 12])[0])
    return {"duration": frames * us / 1e6 if us and frames else None, "fps": round(1e6 / us, 3) if us else None}


def video_info(path):
    """{duration (seconds), fps} from the video file's header, or Nones when the format is not read."""
    ext = os.path.splitext(path)[1].lower()
    reader = _mkv_info if ext in (".mkv", ".webm") else _mp4_info if ext in subtitles.MP4_EXT else \
        _avi_info if ext == ".avi" else None
    if reader:
        try:
            return reader(path)
        except (OSError, ValueError, EOFError, struct.error, IndexError):
            pass
    return {"duration": None, "fps": None}


TIME_RX = re.compile(r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})")


def subtitle_span(path):
    """(first, last) line time of a text subtitle in seconds (SRT, VTT, ASS/SSA), or None."""
    try:
        with open(path, "rb") as f:
            raw = f.read(4 * 1024 * 1024)
    except OSError:
        return None
    text = raw.decode("utf-16", "ignore") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8", "replace")
    times = []
    for line in text.splitlines():
        if "-->" in line or line.startswith("Dialogue:"):
            for h, m, sec, frac in TIME_RX.findall(line):
                times.append(int(h) * 3600 + int(m) * 60 + int(sec) + int(frac) / 10 ** len(frac))
    return (min(times), max(times)) if times else None


def clock(sec):
    sec = int(round(sec))
    return f"{sec // 3600}:{sec // 60 % 60:02d}:{sec % 60:02d}"


def length_check(sub_path, info):
    """Does the subtitle's length fit the video? {verdict: ok|doubt|bad|unknown, text, first, last, duration}."""
    span = subtitle_span(sub_path)
    dur = info.get("duration")
    out = {"first": span and span[0], "last": span and span[1], "duration": dur}
    if not span:
        return {**out, "verdict": "unknown", "text": "Could not read the subtitle's timings."}
    if not dur:
        return {**out, "verdict": "unknown",
                "text": f"The last line is at {clock(span[1])}. The video's running time could not be read, so the length was not compared."}
    last = span[1]
    where = f"The last line is at {clock(last)}; the video runs {clock(dur)}"
    if last > dur + 60:
        # a 25 fps (PAL) video runs 4% shorter than the film: a subtitle timed for the film runs past its end
        why = "timed for a 23.976 fps version, while this video is 25 fps: the lines drift further out of sync as it plays" \
            if info.get("fps") and abs(info["fps"] - 25) < 0.1 and last / dur < 1.06 else \
            "made for a longer cut or another release"
        return {**out, "verdict": "bad", "text": f"{where}. It goes on {clock(last - dur)} after the video ends: {why}."}
    gap = dur - last
    if gap > max(900, dur * 0.15):
        return {**out, "verdict": "doubt",
                "text": f"{where}. It stops {clock(gap)} before the end: maybe made for a shorter cut, or the ending has no dialogue. Check a scene near the end."}
    return {**out, "verdict": "ok", "text": f"{where}. The length fits."}


SOURCES = {"bluray": "BluRay", "blu": "BluRay", "bdrip": "BluRay", "brrip": "BluRay", "bdremux": "BluRay",
           "remux": "BluRay", "bd": "BluRay", "web": "WEB", "webrip": "WEB", "webdl": "WEB", "webr": "WEB",
           "amzn": "WEB", "nf": "WEB", "dsnp": "WEB", "hmax": "WEB", "atvp": "WEB", "hulu": "WEB",
           "dvdrip": "DVD", "dvd": "DVD", "dvd5": "DVD", "dvd9": "DVD", "dvdscr": "DVD",
           "hdtv": "TV", "pdtv": "TV", "tvrip": "TV", "hdrip": "HDRip", "cam": "CAM", "ts": "CAM", "hdcam": "CAM"}
CUTS = {"extended": "Extended", "unrated": "Unrated", "directors": "Director's cut", "dc": "Director's cut",
        "theatrical": "Theatrical", "uncut": "Uncut", "imax": "IMAX", "remastered": "Remastered"}
NOT_GROUPS = {"x264", "x265", "h264", "h265", "hevc", "avc", "aac", "ac3", "dts", "1080p", "720p", "2160p", "480p",
              "web", "dl", "rip", "bluray", "srt", "eng", "en", "sub", "subs", "hdr", "10bit"}


def release_facts(name):
    """{source, cuts, group} from a release name like "Movie.2019.1080p.BluRay.x264-SPARKS"."""
    base = os.path.splitext(name)[0] if re.search(r"\.[a-z0-9]{2,4}$", name, re.I) else name
    low = base.lower().replace("web-dl", "webdl").replace("director's", "directors").replace("blu-ray", "bluray")
    tokens = re.findall(r"[a-z0-9]+", low)
    source = next((SOURCES[t] for t in tokens if t in SOURCES and not (t == "ts" and len(tokens) < 3)), None)
    cuts = {CUTS[t] for t in tokens if t in CUTS}
    m = re.search(r"-([a-z0-9]{2,15})(?:\[[^\]]*\])?$", low)
    group = m.group(1) if m and m.group(1) not in NOT_GROUPS and not m.group(1).isdigit() else None
    return {"source": source, "cuts": cuts, "group": group}


def release_score(mine, release):
    """'same' (same group and source), 'source' (same source and cut), 'differs' (another source or cut), or None
    when the video's own name says too little."""
    if not mine["source"] and not mine["group"]:
        return None, None
    theirs = release_facts(release or "")
    if mine["group"] and theirs["group"] == mine["group"] and (not theirs["source"] or theirs["source"] == mine["source"]):
        return "same", "Same release group" + (f" ({mine['group']})" if mine["group"] else "")
    if mine["source"] and theirs["source"] and theirs["source"] != mine["source"]:
        return "differs", f"{theirs['source']} release; your copy is {mine['source']}"
    if theirs["cuts"] != mine["cuts"] and (theirs["cuts"] or mine["cuts"]):
        a = ", ".join(sorted(theirs["cuts"])) or "regular cut"
        b = ", ".join(sorted(mine["cuts"])) or "regular cut"
        return "differs", f"{a}; your copy is {b}"
    if mine["source"] and theirs["source"] == mine["source"]:
        return "source", f"Same source ({mine['source']})"
    return None, None


def target_name(video, lang):
    """Where to save: next to the video with its name, .srt for English (as players expect), otherwise .<lang>.srt."""
    stem = os.path.splitext(video)[0]
    return stem + (".srt" if lang in ("en", None, "") else f".{lang}.srt")


def download(cfg, file_id, video, lang, overwrite=False):
    """Download one subtitle and save it next to the video. Returns {saved, remaining, ...}."""
    if not cfg.get("key"):
        raise SubtitleError("Add your OpenSubtitles API key in Settings first", 400)
    target = target_name(video, lang)
    if os.path.exists(target) and not overwrite:
        raise SubtitleError(f"{os.path.basename(target)} already exists", 409)
    token, base = login(cfg)
    body = {"file_id": int(file_id), "sub_format": "srt"}
    try:
        r = requests.post(f"{base}/download", json=body, headers=_headers(cfg, token), timeout=30)
        if r.status_code == 401 and token:
            token, base = login(cfg, fresh=True)
            r = requests.post(f"{base}/download", json=body, headers=_headers(cfg, token), timeout=30)
    except requests.RequestException as e:
        raise SubtitleError(f"OpenSubtitles did not answer: {e}", 502)
    if r.status_code != 200:
        msg = _error(r)
        if r.status_code in (401, 403, 406) and not token:
            msg += ". Add your OpenSubtitles user name and password in Settings for a larger daily allowance."
        raise SubtitleError(f"Download refused: {msg}", 429 if r.status_code == 406 else 502)
    info = r.json()
    if not info.get("link"):
        raise SubtitleError(f"Download refused: {info.get('message') or 'no link'}", 502)
    try:
        f = requests.get(info["link"], headers={"User-Agent": USER_AGENT}, timeout=60)
        f.raise_for_status()
    except requests.RequestException as e:
        raise SubtitleError(f"Could not fetch the subtitle file: {e}", 502)
    data = f.content
    if not data.strip():
        raise SubtitleError("OpenSubtitles sent an empty file", 502)
    old = None
    if os.path.exists(target):
        try:
            with open(target, "rb") as f:
                old = f.read()
        except OSError:
            pass
    try:
        with open(target, "wb") as out:
            out.write(data)
    except OSError as e:
        raise SubtitleError(f"Could not save {target}: {e.strerror or e}", 500)
    with _lock:
        _replaced[os.path.normcase(target)] = old        # Remove puts it back
        while len(_replaced) > 100:
            _replaced.pop(next(iter(_replaced)))
    return {"saved": target, "file": os.path.basename(target), "bytes": len(data), "replaced": old is not None,
            "check": length_check(target, video_info(video)),
            "remaining": info.get("remaining"), "reset": info.get("reset_time"),
            "requests": info.get("requests")}


def add_subtitle_code(current, lang):
    """The item's Subtitle field with this language added: 'EN', or 'EN, ID'; replaces NoSub."""
    code = lang.split("-")[0].upper()
    parts = [p.strip() for p in (current or "").split(",") if p.strip() and p.strip().lower() != "nosub"]
    if code in (p.upper() for p in parts):
        return ", ".join(parts)
    parts = [code] + parts if code == "EN" else parts + [code]
    return ", ".join(parts)


def sub_path(video, name):
    """A subtitle file next to the video, by name; refuses anything else."""
    if os.path.basename(name) != name or os.path.splitext(name)[1].lower() not in subtitles.SUB_EXT:
        raise SubtitleError("Not a subtitle file name", 400)
    stem = os.path.splitext(os.path.basename(video))[0].lower()
    if not name.lower().startswith(stem):
        raise SubtitleError("That subtitle does not belong to this video", 400)
    full = os.path.join(os.path.dirname(video), name)
    if not os.path.isfile(full):
        raise SubtitleError(f"{name} is not there any more", 404)
    return full


def check_file(video, name):
    return length_check(sub_path(video, name), video_info(video))


def remove(video, name):
    """Delete a subtitle next to the video. One saved here over an older file puts the older file back."""
    full = sub_path(video, name)
    with _lock:
        old = _replaced.pop(os.path.normcase(full), None)
    try:
        if old is not None:
            with open(full, "wb") as f:
                f.write(old)
        else:
            os.remove(full)
    except OSError as e:
        raise SubtitleError(f"Could not remove {name}: {e.strerror or e}", 500)
    return {"removed": name, "restored": old is not None}


def still_has(item, path, lang):
    """Does the item still have subtitles in this language (files or tracks inside the videos)?"""
    entry = {"path": path, "is_dir": os.path.isdir(path), "name": os.path.basename(path), "title": item.get("title"),
             "year": item.get("year"), "kind": item.get("kind"), "season": item.get("season")}
    res = subtitles.check_entry(entry)
    if lang == "en":
        return res["status"] in ("english", "partly")
    name = LANGS.get(lang, lang).split(" ")[0]
    return any(str(l).startswith(name) for l in res["inside"] + res["outside"])


def drop_subtitle_code(current, lang):
    code = lang.split("-")[0].upper()
    parts = [p.strip() for p in (current or "").split(",") if p.strip() and p.strip().upper() != code]
    return ", ".join(parts) or None
