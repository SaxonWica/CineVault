"""Extra tools: check which titles in a folder have English subtitles.

Two places count: a subtitle track inside an MKV file (read from the file's header with a small Matroska reader,
nothing to install) and a subtitle file next to the video (.srt, .ass, .ssa, .vtt, .sub/.idx, .sup), also in a
"Subs" folder. A file's language comes from its name ("Movie.en.srt", "2_English.srt"); a text subtitle without
a language in its name is read and counted as English when it reads like English. Nothing is written.
"""
import os
import re
from concurrent.futures import ThreadPoolExecutor

import db
import scanner

SUB_EXT = {".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx", ".sup", ".smi"}
TEXT_SUB_EXT = {".srt", ".ass", ".ssa", ".vtt", ".smi"}
# Disc images and disc streams carry subtitles that are not read here. Other files that are neither MKV nor MP4
# (AVI, MPG, WMV...) practically never hold subtitles, so without a subtitle file they count as having none.
DISC_EXT = {".iso", ".img", ".nrg", ".m2ts", ".mts", ".ts", ".vob"}

# --------------------------------------------------------------------------- languages

ENGLISH = {"en", "eng", "english", "enus", "engb", "en-us", "en-gb"}
OTHER = {
    "id": "Indonesian", "ind": "Indonesian", "indo": "Indonesian", "indonesian": "Indonesian", "bahasa": "Indonesian",
    "ms": "Malay", "may": "Malay", "msa": "Malay", "malay": "Malay",
    "zh": "Chinese", "chi": "Chinese", "zho": "Chinese", "chs": "Chinese", "cht": "Chinese", "chinese": "Chinese",
    "ja": "Japanese", "jpn": "Japanese", "japanese": "Japanese", "ko": "Korean", "kor": "Korean", "korean": "Korean",
    "th": "Thai", "tha": "Thai", "thai": "Thai", "vi": "Vietnamese", "vie": "Vietnamese", "vietnamese": "Vietnamese",
    "fr": "French", "fre": "French", "fra": "French", "french": "French",
    "de": "German", "ger": "German", "deu": "German", "german": "German",
    "es": "Spanish", "spa": "Spanish", "spanish": "Spanish", "esp": "Spanish", "lat": "Spanish",
    "it": "Italian", "ita": "Italian", "italian": "Italian",
    "pt": "Portuguese", "por": "Portuguese", "portuguese": "Portuguese", "ptbr": "Portuguese", "pob": "Portuguese",
    "nl": "Dutch", "dut": "Dutch", "nld": "Dutch", "dutch": "Dutch",
    "ru": "Russian", "rus": "Russian", "russian": "Russian", "pl": "Polish", "pol": "Polish", "polish": "Polish",
    "ar": "Arabic", "ara": "Arabic", "arabic": "Arabic", "tr": "Turkish", "tur": "Turkish", "turkish": "Turkish",
    "sv": "Swedish", "swe": "Swedish", "swedish": "Swedish", "da": "Danish", "dan": "Danish", "danish": "Danish",
    "no": "Norwegian", "nor": "Norwegian", "nob": "Norwegian", "norwegian": "Norwegian",
    "fi": "Finnish", "fin": "Finnish", "finnish": "Finnish", "el": "Greek", "gre": "Greek", "ell": "Greek",
    "greek": "Greek", "he": "Hebrew", "heb": "Hebrew", "hebrew": "Hebrew", "hi": "Hindi", "hin": "Hindi",
    "hindi": "Hindi", "cs": "Czech", "cze": "Czech", "ces": "Czech", "czech": "Czech",
    "hu": "Hungarian", "hun": "Hungarian", "hungarian": "Hungarian", "ro": "Romanian", "rum": "Romanian",
    "ron": "Romanian", "romanian": "Romanian", "bg": "Bulgarian", "bul": "Bulgarian", "bulgarian": "Bulgarian",
    "hr": "Croatian", "hrv": "Croatian", "croatian": "Croatian", "sr": "Serbian", "srp": "Serbian",
    "serbian": "Serbian", "sl": "Slovenian", "slv": "Slovenian", "uk": "Ukrainian", "ukr": "Ukrainian",
    "fa": "Persian", "per": "Persian", "fas": "Persian", "persian": "Persian", "farsi": "Persian",
    "tl": "Filipino", "fil": "Filipino", "tgl": "Filipino", "filipino": "Filipino", "tagalog": "Filipino",
    "sq": "Albanian", "alb": "Albanian", "sqi": "Albanian", "albanian": "Albanian",
    "ca": "Catalan", "cat": "Catalan", "catalan": "Catalan", "et": "Estonian", "est": "Estonian",
    "estonian": "Estonian", "is": "Icelandic", "ice": "Icelandic", "isl": "Icelandic", "icelandic": "Icelandic",
    "lv": "Latvian", "lav": "Latvian", "latvian": "Latvian", "lt": "Lithuanian", "lit": "Lithuanian",
    "lithuanian": "Lithuanian", "mk": "Macedonian", "mac": "Macedonian", "mkd": "Macedonian",
    "macedonian": "Macedonian", "sk": "Slovak", "slo": "Slovak", "slk": "Slovak", "slovak": "Slovak",
    "slovenian": "Slovenian", "slovene": "Slovenian", "ukrainian": "Ukrainian",
    "ml": "Malayalam", "mal": "Malayalam", "malayalam": "Malayalam", "ta": "Tamil", "tam": "Tamil", "tamil": "Tamil",
    "te": "Telugu", "tel": "Telugu", "telugu": "Telugu", "kn": "Kannada", "kan": "Kannada", "kannada": "Kannada",
    "bn": "Bengali", "ben": "Bengali", "bengali": "Bengali", "ur": "Urdu", "urd": "Urdu", "urdu": "Urdu",
    "eu": "Basque", "baq": "Basque", "eus": "Basque", "basque": "Basque", "gl": "Galician", "glg": "Galician",
    "galician": "Galician", "yue": "Cantonese", "cantonese": "Cantonese", "cmn": "Chinese", "mandarin": "Chinese",
    "brazilian": "Portuguese", "castilian": "Spanish", "latino": "Spanish",
}
# Words of English text that are rare in other languages; a share above ENGLISH_SHARE means English.
EN_WORDS = {"the", "you", "and", "to", "of", "is", "it", "that", "what", "this", "i'm", "don't", "your", "have",
            "are", "we", "he", "she", "was", "for", "on", "with", "not", "be", "my", "me", "just", "know", "can",
            "do", "it's", "all", "get", "here", "there", "they", "his", "her", "no", "yes", "go", "come", "right"}
ENGLISH_SHARE = 0.18
TOKEN_RX = re.compile(r"[a-z]+(?:-[a-z]{2})?", re.I)


def lang_of_name(filename, video_base=""):
    """('en' | language name | None) from a subtitle file name: "Movie.en.forced.srt", "2_English.srt"."""
    base = os.path.splitext(filename)[0]
    if video_base and base.lower().startswith(video_base.lower()):
        base = base[len(video_base):]             # the video's own name says nothing about the language
    tokens = [t.lower() for t in TOKEN_RX.findall(base)]
    for t in reversed(tokens):                    # the language usually comes last: "Movie.2019.1080p.eng.sdh"
        if t in ENGLISH:
            return "en"
        if t in OTHER:
            return OTHER[t]
    return None


def reads_english(path):
    """Does a text subtitle read like English? Looks at the first 16 kB."""
    try:
        with open(path, "rb") as f:
            raw = f.read(16384)
    except OSError:
        return None
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = raw.decode("utf-16", "ignore")
    else:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", "replace")
    text = re.sub(r"\{[^}]*\}|<[^>]*>|\d+:\d+:\d+[,.]\d+|-->", " ", text)   # tags and timings
    words = re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?", text.lower())
    if len(words) < 30:
        return None
    return sum(w in EN_WORDS for w in words) / len(words) >= ENGLISH_SHARE


def idx_languages(path):
    """Languages listed in a VobSub .idx file ("id: en, index: 0")."""
    try:
        with open(path, "r", encoding="latin-1", errors="ignore") as f:
            text = f.read(65536)
    except OSError:
        return []
    return [m.lower() for m in re.findall(r"^id:\s*([a-z]{2,3})\s*,", text, re.M | re.I)]


# --------------------------------------------------------------------------- Matroska

EBML_ID, SEGMENT, SEEKHEAD, SEEK, SEEK_ID, SEEK_POS = 0x1A45DFA3, 0x18538067, 0x114D9B74, 0x4DBB, 0x53AB, 0x53AC
TRACKS, TRACK_ENTRY, TRACK_TYPE, CODEC_ID = 0x1654AE6B, 0xAE, 0x83, 0x86
LANGUAGE, LANGUAGE_BCP47, NAME, FLAG_FORCED, FLAG_DEFAULT = 0x22B59C, 0x22B59D, 0x536E, 0x55AA, 0x88
CLUSTER = 0x1F43B675
SUBTITLE_TRACK = 17


class _Reader:
    def __init__(self, f):
        self.f = f

    def _vint(self, keep_marker):
        b = self.f.read(1)
        if not b:
            raise EOFError
        first = b[0]
        length = 1
        mask = 0x80
        while length <= 8 and not first & mask:
            mask >>= 1
            length += 1
        if length > 8:
            raise ValueError("bad EBML number")
        rest = self.f.read(length - 1)
        if len(rest) != length - 1:
            raise EOFError
        value = first if keep_marker else first & (mask - 1)
        unknown = not keep_marker and value == mask - 1
        for c in rest:
            value = (value << 8) | c
            unknown = unknown and c == 0xFF
        return value, (None if unknown else value)

    def element(self):
        """(id, size or None for unknown, data start)"""
        eid, _ = self._vint(True)
        _, size = self._vint(False)
        return eid, size, self.f.tell()


def _children(r, start, size):
    end = start + size if size is not None else None
    r.f.seek(start)
    while end is None or r.f.tell() < end:
        try:
            eid, esize, data = r.element()
        except EOFError:
            return
        yield eid, esize, data
        if esize is None:
            return
        r.f.seek(data + esize)


def _uint(f, size):
    return int.from_bytes(f.read(size), "big") if size else 0


def _text(f, size):
    return f.read(size).split(b"\0")[0].decode("utf-8", "replace").strip()


def mkv_sections(r, wanted):
    """{element id: (data start, size)} of the wanted top-level elements of a Matroska file (Info, Tracks...),
    found before the first Cluster or through the SeekHead."""
    f = r.f
    f.seek(0)
    eid, size, data = r.element()
    if eid != EBML_ID:
        raise ValueError("not a Matroska file")
    f.seek(data + size)
    eid, seg_size, seg = r.element()
    if eid != SEGMENT:
        raise ValueError("no Matroska segment")
    found, seeks = {}, {}
    for eid, esize, data in _children(r, seg, seg_size):
        if eid in wanted:
            found[eid] = (data, esize)
        elif eid == SEEKHEAD and esize:
            for sid, ssize, sdata in list(_children(r, data, esize)):
                if sid != SEEK:
                    continue
                target = pos = None
                for kid, ksize, kdata in list(_children(r, sdata, ssize)):
                    f.seek(kdata)
                    if kid == SEEK_ID:
                        target = _uint(f, ksize)
                    elif kid == SEEK_POS:
                        pos = _uint(f, ksize)
                if target in wanted and pos is not None:
                    seeks.setdefault(target, pos)
            f.seek(data + esize)
        if eid == CLUSTER or len(found) == len(wanted):
            break
    for target, pos in seeks.items():
        if target not in found:
            f.seek(seg + pos)
            try:
                tid, tsize, tdata = r.element()
            except (EOFError, ValueError):           # points past the end (a cut-off file)
                continue
            if tid == target:
                found[tid] = (tdata, tsize)
    return found


def mkv_subtitle_tracks(path):
    """Subtitle tracks of an MKV file: [{lang, name, codec, forced, default}]. Reads only the header."""
    with open(path, "rb") as f:
        r = _Reader(f)
        eid, size, data = r.element()
        if eid != EBML_ID:
            raise ValueError("not a Matroska file")
        f.seek(data + size)
        eid, seg_size, seg = r.element()
        if eid != SEGMENT:
            raise ValueError("no Matroska segment")
        tracks_at = None
        for eid, esize, data in _children(r, seg, seg_size):
            if eid == TRACKS:
                tracks_at = (data, esize)
                break
            if eid == SEEKHEAD and esize:
                for sid, ssize, sdata in list(_children(r, data, esize)):
                    if sid != SEEK:
                        continue
                    target = pos = None
                    for kid, ksize, kdata in list(_children(r, sdata, ssize)):
                        f.seek(kdata)
                        if kid == SEEK_ID:
                            target = _uint(f, ksize)
                        elif kid == SEEK_POS:
                            pos = _uint(f, ksize)
                    if target == TRACKS and pos is not None:
                        f.seek(seg + pos)
                        tid, tsize, tdata = r.element()
                        if tid == TRACKS:
                            tracks_at = (tdata, tsize)
                if tracks_at:
                    break
                f.seek(data + esize)
            if eid == CLUSTER:
                break
        if not tracks_at:
            raise ValueError("no track list found")
        out = []
        for eid, esize, data in list(_children(r, *tracks_at)):
            if eid != TRACK_ENTRY:
                continue
            t = {"type": None, "lang": "eng", "bcp47": None, "name": None, "codec": None,
                 "forced": False, "default": True}
            for kid, ksize, kdata in list(_children(r, data, esize)):
                f.seek(kdata)
                if kid == TRACK_TYPE:
                    t["type"] = _uint(f, ksize)
                elif kid == LANGUAGE:
                    t["lang"] = _text(f, ksize).lower() or "eng"
                elif kid == LANGUAGE_BCP47:
                    t["bcp47"] = _text(f, ksize).lower()
                elif kid == NAME:
                    t["name"] = _text(f, ksize)
                elif kid == CODEC_ID:
                    t["codec"] = _text(f, ksize)
                elif kid == FLAG_FORCED:
                    t["forced"] = bool(_uint(f, ksize))
                elif kid == FLAG_DEFAULT:
                    t["default"] = bool(_uint(f, ksize))
            if t["type"] == SUBTITLE_TRACK:
                lang = (t["bcp47"] or t["lang"]).split("-")[0]
                is_en = lang in ("en", "eng") or "english" in (t["name"] or "").lower()
                out.append({"lang": "en" if is_en else (OTHER.get(lang) or lang), "name": t["name"],
                            "codec": (t["codec"] or "").replace("S_TEXT/", "").replace("S_", ""),
                            "forced": t["forced"]})
        return out


# --------------------------------------------------------------------------- MP4

MP4_EXT = {".mp4", ".m4v", ".mov"}
MP4_SUB_HANDLERS = {b"sbtl", b"subt", b"clcp"}   # not "text": QuickTime keeps chapter names there


def _boxes(data, start=0, end=None):
    """(type, payload start, payload end) of the boxes in data[start:end]."""
    end = len(data) if end is None else end
    i = start
    while i + 8 <= end:
        size = int.from_bytes(data[i:i + 4], "big")
        kind = data[i + 4:i + 8]
        head = 8
        if size == 1:
            size = int.from_bytes(data[i + 8:i + 16], "big")
            head = 16
        elif size == 0:
            size = end - i
        if size < head:
            return
        yield kind, i + head, min(i + size, end)
        i += size


def _mp4_lang(packed):
    if packed in (0, 0x7FFF):
        return "und"
    return "".join(chr(((packed >> s) & 0x1F) + 0x60) for s in (10, 5, 0))


def read_moov(path):
    """The moov box (the track list) of an MP4 / MOV file, as bytes."""
    with open(path, "rb") as f:
        f.seek(0, 2)
        file_end = f.tell()
        pos, moov = 0, None
        while pos + 8 <= file_end:          # walk the top-level boxes; the moov box may come after the media
            f.seek(pos)
            head = f.read(16)
            size, kind = int.from_bytes(head[:4], "big"), head[4:8]
            hl = 8
            if size == 1:
                size, hl = int.from_bytes(head[8:16], "big"), 16
            elif size == 0:
                size = file_end - pos
            if size < hl:
                raise ValueError("damaged MP4 file")
            if kind == b"moov":
                if size > 64 * 1024 * 1024:
                    raise ValueError("track list too large")
                f.seek(pos + hl)
                moov = f.read(size - hl)
                break
            pos += size
        if moov is None:
            raise ValueError("no track list found")
    return moov


def mp4_subtitle_tracks(path):
    """Subtitle tracks of an MP4 / MOV file: [{lang, name, codec, forced}]. Reads only the moov box."""
    moov = read_moov(path)
    out = []
    for kind, a, b in _boxes(moov):
        if kind != b"trak":
            continue
        handler = lang = name = codec = None
        forced = False
        for k2, a2, b2 in _boxes(moov, a, b):
            if k2 == b"udta":
                for k3, a3, b3 in _boxes(moov, a2, b2):
                    if k3 == b"name":
                        name = moov[a3:b3].split(b"\0")[0].decode("utf-8", "replace").strip() or None
            if k2 == b"tkhd":
                pass
            if k2 != b"mdia":
                continue
            for k3, a3, b3 in _boxes(moov, a2, b2):
                if k3 == b"mdhd":
                    ver = moov[a3]
                    off = a3 + (4 + 8 + 8 + 4 + 8 if ver == 1 else 4 + 4 + 4 + 4 + 4)
                    lang = _mp4_lang(int.from_bytes(moov[off:off + 2], "big"))
                elif k3 == b"elng":
                    lang = moov[a3 + 4:b3].split(b"\0")[0].decode("ascii", "ignore").lower() or lang
                elif k3 == b"hdlr":
                    handler = moov[a3 + 8:a3 + 12]
                    hname = moov[a3 + 24:b3].split(b"\0")[0].decode("utf-8", "replace").strip()
                    name = name or hname or None
                elif k3 == b"minf":
                    stsd = moov.find(b"stsd", a3, b3)
                    if stsd > 0:
                        codec = moov[stsd + 16:stsd + 20].decode("ascii", "replace")
        if handler in MP4_SUB_HANDLERS:
            code = (lang or "und").split("-")[0]
            nm = (name or "").lower()
            forced = bool(re.search(r"(?<![a-z])(forced|frc)(?![a-z])", nm))
            is_en = code in ("en", "eng") or "english" in nm
            out.append({"lang": "en" if is_en else (OTHER.get(code) or code), "name": name,
                        "codec": codec, "forced": forced})
    return out


# --------------------------------------------------------------------------- folder check


def _files(path, is_dir):
    """(videos, subtitle files) of an entry, as full paths; samples are skipped."""
    if not is_dir:
        folder = os.path.dirname(path)
        base = os.path.splitext(os.path.basename(path))[0].lower()
        try:
            subs = [os.path.join(folder, n) for n in os.listdir(folder)
                    if os.path.splitext(n)[1].lower() in SUB_EXT and n.lower().startswith(base)]
        except OSError:
            subs = []
        return [path], subs
    videos, subs = [], []
    for root, dirs, files in os.walk(path, onerror=lambda e: None):
        dirs[:] = [d for d in dirs if d.lower() not in scanner.SKIP_DIRS and d.lower() != "sample"]
        for n in files:
            ext = os.path.splitext(n)[1].lower()
            if ext in scanner.VIDEO_EXT and not re.search(r"\bsample\b", n, re.I):
                videos.append(os.path.join(root, n))
            elif ext in SUB_EXT:
                subs.append(os.path.join(root, n))
    return videos, subs


def _belongs(sub, video, single):
    """Is this subtitle file for this video? Always when the entry has one video; otherwise by name or episode."""
    if single:
        return True
    sb, vb = os.path.splitext(os.path.basename(sub))[0].lower(), os.path.splitext(os.path.basename(video))[0].lower()
    if sb.startswith(vb):
        return True
    se, ve = scanner.episode_info(sb + ".x"), scanner.episode_info(vb + ".x")
    return ve[1] is not None and se[1] == ve[1] and (se[0] is None or ve[0] is None or se[0] == ve[0])


def _check_video(video):
    ext = os.path.splitext(video)[1].lower()
    reader = mkv_subtitle_tracks if ext in (".mkv", ".mka", ".webm") else mp4_subtitle_tracks if ext in MP4_EXT else None
    if not reader:
        return {"tracks": None, "error": None}
    try:
        return {"tracks": reader(video), "error": None}
    except (OSError, ValueError, EOFError) as e:
        return {"tracks": None, "error": str(getattr(e, "strerror", None) or e)}


def _sub_info(sub, videos):
    name = os.path.basename(sub)
    ext = os.path.splitext(name)[1].lower()
    owner = next((v for v in videos if _belongs(sub, v, len(videos) == 1)), None)
    vbase = os.path.splitext(os.path.basename(owner))[0] if owner else ""
    lang = lang_of_name(name, vbase)
    how = "name" if lang else None
    if ext == ".idx":
        langs = idx_languages(sub)
        if langs:
            lang = "en" if any(l in ("en", "eng") for l in langs) else OTHER.get(langs[0], langs[0])
            how = "idx"
    if not lang and ext in TEXT_SUB_EXT:
        en = reads_english(sub)
        if en is not None:
            lang, how = ("en" if en else "Other"), "text"
    forced = bool(re.search(r"\bforced\b", name, re.I))   # only the foreign-language parts: not a full subtitle
    return {"file": name, "lang": lang, "how": how, "forced": forced, "video": owner}


def check_entry(e, tick=None):
    """tick() is called before each file is read: it may raise to stop, or pause to let other work run."""
    tick = tick or (lambda: None)
    videos, subs = _files(e["path"], e["is_dir"])
    if e.get("kind") in db.SERIES_KINDS and e.get("season") and str(e["season"]).isdigit():
        season = int(e["season"])          # a season entry may share its folder with the other seasons
        own = [v for v in videos if scanner.episode_info(os.path.basename(v))[0] in (season, None)]
        videos = own or videos
    # .sub files of a VobSub pair are described by their .idx
    idx = {os.path.splitext(s)[0].lower() for s in subs if s.lower().endswith(".idx")}
    subs = [s for s in subs if not (s.lower().endswith(".sub") and os.path.splitext(s)[0].lower() in idx)]
    ext_subs = []
    for s in subs:
        tick()
        ext_subs.append(_sub_info(s, videos))
    per_video = []
    for v in videos:
        tick()
        res = _check_video(v)
        inside_en = bool(res["tracks"]) and any(t["lang"] == "en" and not t["forced"] for t in res["tracks"])
        outside_en = any(s["lang"] == "en" and not s["forced"] and s["video"] == v for s in ext_subs)
        per_video.append({"file": os.path.relpath(v, e["path"]) if e["is_dir"] else os.path.basename(v),
                          "tracks": res["tracks"], "error": res["error"],
                          "english": inside_en or outside_en, "inside_en": inside_en, "outside_en": outside_en})
    n = len(per_video)
    with_en = sum(p["english"] for p in per_video)
    tracks = [t for p in per_video for t in (p["tracks"] or [])]
    inside_langs = {t["lang"] for t in tracks if not t["forced"] or t["lang"] != "en"}
    if "en" not in inside_langs and any(t["lang"] == "en" for t in tracks):
        inside_langs.add("English (forced)")
    inside_langs = sorted(inside_langs, key=lambda l: (l != "en", l))
    outside_langs = sorted({s["lang"] or "?" for s in ext_subs}, key=lambda l: (l != "en", l == "?", l))
    if not n:
        status = "no_video"
    elif with_en == n:
        status = "english"
    elif with_en:
        status = "partly"
    elif any(s["lang"] is None for s in ext_subs) or any(p["error"] for p in per_video) or \
            any(os.path.splitext(p["file"])[1].lower() in DISC_EXT for p in per_video):
        status = "unknown"          # an unreadable file, a disc image (has its own subtitles), or an untagged subtitle
    elif inside_langs or ext_subs:
        status = "other"
    else:
        status = "none"
    for s in ext_subs:
        s["video"] = None if s["video"] is None else os.path.basename(s["video"])
    return {"name": e["name"], "path": e["path"], "title": e["title"], "year": e.get("year"),
            "season": e.get("season"), "kind": e.get("kind"), "status": status, "videos": n, "with_english": with_en,
            "inside": inside_langs, "outside": outside_langs, "inside_en": sum(p["inside_en"] for p in per_video),
            "outside_en": sum(p["outside_en"] for p in per_video), "files": per_video, "subs": ext_subs,
            "readable": sum(p["tracks"] is not None for p in per_video),
            # English only for the foreign-language parts ("forced"), which does not count as English subtitles
            "forced_en": with_en < n and any(t["lang"] == "en" and t["forced"] for p in per_video
                                             for t in (p["tracks"] or [])) or
                         any(s["lang"] == "en" and s["forced"] for s in ext_subs) and with_en < n}


def check(path):
    """Check every title scanner.scan finds in a folder."""
    path, entries = scanner.scan(path)
    with ThreadPoolExecutor(8) as pool:          # network shares answer faster several files at a time
        results = list(pool.map(check_entry, entries))
    return path, results
