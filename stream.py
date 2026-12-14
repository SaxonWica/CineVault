"""Mobile page: which videos of a title can be played where (phone browser, Chromecast, VLC), streaming with
seeking, and SRT subtitles as WebVTT for the browser and the Chromecast.

Codecs come from the file headers (Matroska tracks, MP4 sample descriptions); nothing is converted, so a file
plays only where its video and default audio codec are supported. VLC plays everything else.
"""
import ipaddress
import os
import re
import socket
import threading

import subtitles
from subtitles import _Reader, _children, _uint, _text, mkv_sections, TRACKS, TRACK_ENTRY, TRACK_TYPE, CODEC_ID, \
    LANGUAGE, FLAG_DEFAULT

MKV_VIDEO, MKV_AUDIO, MKV_HEIGHT, MKV_CHANNELS = 0xE0, 0xE1, 0xBA, 0x9F
MKV_WIDTH = 0xB0

MKV_CODECS = [("V_MPEG4/ISO/AVC", "h264"), ("V_MPEGH/ISO/HEVC", "hevc"), ("V_MPEG4/ISO/ASP", "mpeg4"),
              ("V_MS/VFW", "vfw"), ("V_VP9", "vp9"), ("V_VP8", "vp8"), ("V_AV1", "av1"), ("V_MPEG2", "mpeg2"),
              ("V_MPEG1", "mpeg1"), ("A_AAC", "aac"), ("A_EAC3", "eac3"), ("A_AC3", "ac3"), ("A_DTS", "dts"),
              ("A_TRUEHD", "truehd"), ("A_MPEG/L3", "mp3"), ("A_MPEG/L2", "mp2"), ("A_FLAC", "flac"),
              ("A_OPUS", "opus"), ("A_VORBIS", "vorbis"), ("A_PCM", "pcm")]
MP4_CODECS = {"avc1": "h264", "avc3": "h264", "hvc1": "hevc", "hev1": "hevc", "dvh1": "hevc", "dvhe": "hevc",
              "mp4v": "mpeg4", "av01": "av1", "vp09": "vp9", "mp4a": "aac", "ac-3": "ac3", "ec-3": "eac3",
              "Opus": "opus", "fLaC": "flac", "dtsc": "dts", "dtsh": "dts", "dtsl": "dts", "dtse": "dts",
              "mlpa": "truehd", ".mp3": "mp3"}
NAMES = {"h264": "H.264", "hevc": "HEVC (x265)", "mpeg4": "MPEG-4 (XviD/DivX)", "vfw": "AVI-style video",
         "vp9": "VP9", "vp8": "VP8", "av1": "AV1", "mpeg2": "MPEG-2", "mpeg1": "MPEG-1", "aac": "AAC",
         "eac3": "Dolby Digital Plus", "ac3": "Dolby Digital", "dts": "DTS", "truehd": "Dolby TrueHD", "mp3": "MP3",
         "mp2": "MP2", "flac": "FLAC", "opus": "Opus", "vorbis": "Vorbis", "pcm": "PCM"}
MIME = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime", ".mkv": "video/x-matroska",
        ".webm": "video/webm", ".avi": "video/x-msvideo", ".ts": "video/mp2t", ".m2ts": "video/mp2t",
        ".mpg": "video/mpeg", ".mpeg": "video/mpeg", ".wmv": "video/x-ms-wmv", ".divx": "video/x-msvideo"}
STREAMABLE = {".mp4", ".m4v", ".mov", ".mkv", ".webm"}      # containers a browser or Chromecast can open
CAST_VIDEO = {"h264", "vp8", "vp9"}                         # a Chromecast (2nd/3rd gen, 1080p)
CAST_VIDEO_HEVC = CAST_VIDEO | {"hevc"}                     # Chromecast Ultra / with Google TV
CAST_AUDIO = {"aac", "mp3", "opus", "vorbis", "flac"}


def _mkv_codec(cid):
    return next((name for prefix, name in MKV_CODECS if cid.startswith(prefix)), cid.lower() or None)


def _probe_mkv(path):
    out = {"video": None, "height": None, "width": None, "audio": []}
    with open(path, "rb") as f:
        r = _Reader(f)
        found = mkv_sections(r, (TRACKS,))
        if TRACKS not in found:
            return out
        for eid, esize, data in list(_children(r, *found[TRACKS])):
            if eid != TRACK_ENTRY:
                continue
            t = {"type": None, "codec": "", "lang": "eng", "default": True, "height": None, "width": None,
                 "channels": None}
            for kid, ksize, kdata in list(_children(r, data, esize)):
                f.seek(kdata)
                if kid == TRACK_TYPE:
                    t["type"] = _uint(f, ksize)
                elif kid == CODEC_ID:
                    t["codec"] = _text(f, ksize)
                elif kid == LANGUAGE:
                    t["lang"] = _text(f, ksize).lower() or "eng"
                elif kid == FLAG_DEFAULT:
                    t["default"] = bool(_uint(f, ksize))
                elif kid in (MKV_VIDEO, MKV_AUDIO):
                    for k2, s2, d2 in list(_children(r, kdata, ksize)):
                        f.seek(d2)
                        if k2 == MKV_HEIGHT:
                            t["height"] = _uint(f, s2)
                        elif k2 == MKV_WIDTH:
                            t["width"] = _uint(f, s2)
                        elif k2 == MKV_CHANNELS:
                            t["channels"] = _uint(f, s2)
            if t["type"] == 1 and not out["video"]:
                out["video"], out["height"], out["width"] = _mkv_codec(t["codec"]), t["height"], t["width"]
            elif t["type"] == 2:
                out["audio"].append({"codec": _mkv_codec(t["codec"]), "channels": t["channels"],
                                     "lang": t["lang"], "default": t["default"]})
    return out


def _probe_mp4(path):
    moov = subtitles.read_moov(path)
    out = {"video": None, "height": None, "width": None, "audio": []}
    for kind, a, b in subtitles._boxes(moov):
        if kind != b"trak":
            continue
        handler = fourcc = lang = None
        height = width = channels = None
        enabled = True
        for k2, a2, b2 in subtitles._boxes(moov, a, b):
            if k2 == b"tkhd":
                enabled = bool(moov[a2 + 3] & 1)
                height = int.from_bytes(moov[b2 - 4:b2 - 2], "big")
                width = int.from_bytes(moov[b2 - 8:b2 - 6], "big")
            elif k2 == b"mdia":
                for k3, a3, b3 in subtitles._boxes(moov, a2, b2):
                    if k3 == b"mdhd":
                        ver = moov[a3]
                        off = a3 + (4 + 8 + 8 + 4 + 8 if ver == 1 else 4 + 4 + 4 + 4 + 4)
                        lang = subtitles._mp4_lang(int.from_bytes(moov[off:off + 2], "big"))
                    elif k3 == b"hdlr":
                        handler = moov[a3 + 8:a3 + 12]
                    elif k3 == b"minf":
                        stsd = moov.find(b"stsd", a3, b3)
                        if stsd > 0:
                            fourcc = moov[stsd + 16:stsd + 20].decode("ascii", "replace")
                            channels = int.from_bytes(moov[stsd + 36:stsd + 38], "big")
        codec = MP4_CODECS.get(fourcc, fourcc)
        if handler == b"vide" and not out["video"]:
            out["video"], out["height"], out["width"] = codec, height, width
        elif handler == b"soun":
            out["audio"].append({"codec": codec, "channels": channels, "lang": lang, "default": enabled})
    return out


_cache = {}
_lock = threading.Lock()


def probe(path):
    """{container, video, height, audio: [{codec, channels, lang, default}], error}; cached per file version."""
    try:
        st = os.stat(path)
    except OSError as e:
        return {"container": None, "video": None, "height": None, "audio": [], "error": e.strerror or str(e)}
    key = (os.path.normcase(path), st.st_size, int(st.st_mtime))
    with _lock:
        if key in _cache:
            return _cache[key]
    ext = os.path.splitext(path)[1].lower()
    info = {"container": ext.lstrip("."), "video": None, "height": None, "width": None, "audio": [], "error": None}
    try:
        if ext in (".mkv", ".webm"):
            info.update(_probe_mkv(path))
        elif ext in subtitles.MP4_EXT:
            info.update(_probe_mp4(path))
    except (OSError, ValueError, EOFError, IndexError) as e:
        info["error"] = str(getattr(e, "strerror", None) or e)
    with _lock:
        _cache[key] = info
    return info


def quality_of(width, height):
    """The catalogue's quality name for a picture size. Width decides first, since films are often cropped
    (1920x800 is 1080p, 1280x536 is 720p); DVDs (720x576, 720x480) are 480p like the catalogue's SD copies."""
    w, h = width or 0, height or 0
    if not (w or h):
        return None
    if w >= 3200 or h >= 1900:
        return "2160p"
    if w >= 1800 or h >= 1000:
        return "1080p"
    if w >= 1200 or h >= 700:
        return "720p"
    return "480p"


def main_audio(info):
    """The audio track a player starts with: the first default one, else the first."""
    return next((a for a in info["audio"] if a["default"]), info["audio"][0] if info["audio"] else None)


def cast_verdict(info, hevc=False):
    """(yes | no, reason) for the default Chromecast receiver, which plays the file as it is."""
    ext = "." + (info.get("container") or "")
    if ext not in STREAMABLE:
        return "no", f"can't play {ext.upper().lstrip('.')} files"
    allowed = CAST_VIDEO_HEVC if hevc else CAST_VIDEO
    if not info.get("video"):
        return "no", "the video format could not be read"
    if info["video"] not in allowed:
        extra = " (a Chromecast with Google TV can)" if info["video"] == "hevc" and not hevc else ""
        return "no", f"can't play {NAMES.get(info['video'], info['video'])} video{extra}"
    if not hevc and (info.get("height") or 0) > 1100:
        return "no", "4K needs a Chromecast with Google TV"
    a = main_audio(info)
    if a and a["codec"] not in CAST_AUDIO:
        return "no", f"can't play {NAMES.get(a['codec'], a['codec'])} sound"
    return "yes", None


def describe(info):
    """"MKV · H.264 1080p · DTS 5.1 (eng)" for the page."""
    parts = [(info.get("container") or "?").upper()]
    if info.get("video"):
        h = info.get("height")
        parts.append(NAMES.get(info["video"], info["video"]) + (f" {h}p" if h else ""))
    a = main_audio(info)
    if a:
        ch = {1: " mono", 2: " stereo", 6: " 5.1", 8: " 7.1"}.get(a["channels"] or 0, "")
        parts.append(NAMES.get(a["codec"], a["codec"] or "?") + ch)
        if len(info["audio"]) > 1:
            parts[-1] += f" (+{len(info['audio']) - 1} more)"
    return " · ".join(parts)


# --------------------------------------------------------------------------- subtitles

def text_subs(video, sub_names):
    """The SRT / VTT files next to a video that the browser and the Chromecast can show: [{file, lang, label}]."""
    out = []
    base = os.path.splitext(os.path.basename(video))[0]
    for name in sub_names:
        if os.path.splitext(name)[1].lower() not in (".srt", ".vtt"):
            continue
        lang = subtitles.lang_of_name(name, base)
        if not lang:
            en = subtitles.reads_english(os.path.join(os.path.dirname(video), name))
            lang = "en" if en else None
        forced = bool(re.search(r"\bforced\b", name, re.I))
        label = ("English" if lang == "en" else lang or "Subtitles") + (" (forced)" if forced else "")
        out.append({"file": name, "lang": "en" if lang == "en" else (lang or "und")[:2].lower(), "label": label,
                    "forced": forced})
    out.sort(key=lambda s: (s["forced"], s["lang"] != "en"))
    return out


TS_RX = re.compile(r"(\d{1,2}:\d{2}:\d{2}),(\d{1,3})")


def to_vtt(path):
    """A subtitle file as WebVTT text."""
    with open(path, "rb") as f:
        raw = f.read(8 * 1024 * 1024)
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = raw.decode("utf-16", "replace")
    else:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", "replace")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if text.lstrip().startswith("WEBVTT"):
        return text
    lines = []
    for line in text.split("\n"):
        if "-->" in line:
            line = TS_RX.sub(lambda m: f"{m.group(1)}.{m.group(2).ljust(3, '0')}", line)
        lines.append(line)
    body = re.sub(r"\{\\[^}]*\}", "", "\n".join(lines))        # SSA-style tags some SRT files carry
    return "WEBVTT\n\n" + body.strip() + "\n"


# --------------------------------------------------------------------------- addresses

def lan_addresses():
    """This computer's home-network IPv4 addresses (not loopback, not Tailscale's 100.64.0.0/10)."""
    found = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except OSError:
        pass
    try:                                    # the address used for the default route
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            found.insert(0, s.getsockname()[0])
    except OSError:
        pass
    cgnat = ipaddress.ip_network("100.64.0.0/10")
    out = []
    for a in dict.fromkeys(found):
        ip = ipaddress.ip_address(a)
        if ip.is_private and not ip.is_loopback and ip not in cgnat and not ip.is_link_local:
            out.append(a)
    return out
