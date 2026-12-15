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
    LANGUAGE, FLAG_DEFAULT, CLUSTER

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
    out = {"video": None, "height": None, "width": None, "audio": [], "subs": []}
    with open(path, "rb") as f:
        r = _Reader(f)
        found = mkv_sections(r, (TRACKS,))
        if TRACKS not in found:
            return out
        out["subs"] = [{k: t[k] for k in ("track", "codec", "lang", "bcp47", "name", "forced", "default")}
                       for t in _mkv_text_tracks(r, found[TRACKS])]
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
        return {"container": None, "video": None, "height": None, "audio": [], "subs": [],
                "error": e.strerror or str(e)}
    key = (os.path.normcase(path), st.st_size, int(st.st_mtime))
    with _lock:
        if key in _cache:
            return _cache[key]
    ext = os.path.splitext(path)[1].lower()
    info = {"container": ext.lstrip("."), "video": None, "height": None, "width": None, "audio": [], "subs": [],
            "error": None}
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
        out.append({"file": name, "lang": "en" if lang == "en" else _lang_code(lang), "label": label,
                    "forced": forced})
    out.sort(key=lambda s: (s["forced"], s["lang"] != "en"))
    return out


# Subtitle tracks inside an MKV file. Text tracks (SRT, ASS/SSA, WebVTT) are read out of the file and served as
# WebVTT; picture subtitles (Blu-ray PGS, DVD VobSub) cannot be shown by a browser and are left to VLC.
MKV_INFO, MKV_CUES, TIMECODE_SCALE, TRACK_NUMBER = 0x1549A966, 0x1C53BB6B, 0x2AD7B1, 0xD7
CONTENT_ENCODINGS, CONTENT_ENCODING, CONTENT_COMPRESSION, COMP_ALGO, COMP_SETTINGS = \
    0x6D80, 0x6240, 0x5034, 0x4254, 0x4255
CUE_POINT, CUE_TRACK_POS, CUE_TRACK, CUE_CLUSTER_POS, CUE_RELATIVE_POS = 0xBB, 0xB7, 0xF7, 0xF1, 0xF0
CLUSTER_TIMECODE, SIMPLE_BLOCK, BLOCK_GROUP, BLOCK, BLOCK_DURATION = 0xE7, 0xA3, 0xA0, 0xA1, 0x9B
TEXT_CODECS = {"S_TEXT/UTF8": "srt", "S_TEXT/ASCII": "srt", "S_TEXT/ASS": "ass", "S_TEXT/SSA": "ass",
               "S_ASS": "ass", "S_SSA": "ass", "S_TEXT/WEBVTT": "vtt"}


class _ChunkFile:
    """A file read in 64 KB pieces with a small cache: walking an MKV's blocks reads a few bytes per block, and
    the pieces let it skip the big video frames without a disk (or network) read per block."""
    def __init__(self, raw, size, piece=64 * 1024):
        self.raw, self.size, self.pos, self.pieces, self.read_bytes = raw, size, 0, {}, 0
        self.PIECE = piece

    def seek(self, pos, whence=0):
        self.pos = pos if whence == 0 else self.pos + pos if whence == 1 else self.size + pos
        return self.pos

    def tell(self):
        return self.pos

    def _piece(self, n):
        p = self.pieces.get(n)
        if p is None:
            if len(self.pieces) > 16:
                self.pieces.clear()
            self.raw.seek(n * self.PIECE)
            p = self.pieces[n] = self.raw.read(self.PIECE)
            self.read_bytes += len(p)
        return p

    def read(self, size=-1):
        if size < 0:
            size = self.size - self.pos
        out = []
        while size > 0 and self.pos < self.size:
            n, off = divmod(self.pos, self.PIECE)
            p = self._piece(n)
            part = p[off:off + size]
            if not part:
                break
            out.append(part)
            self.pos += len(part)
            size -= len(part)
        return b"".join(out)


def _mkv_text_tracks(r, tracks_at):
    """Subtitle tracks from the Tracks element: [{track, codec, lang, name, forced, default, comp}]."""
    f, out = r.f, []
    for eid, esize, data in list(_children(r, *tracks_at)):
        if eid != TRACK_ENTRY:
            continue
        t = {"type": None, "track": None, "codec": "", "lang": "eng", "bcp47": None, "name": None,
             "forced": False, "default": True, "comp": None}
        for kid, ksize, kdata in list(_children(r, data, esize)):
            f.seek(kdata)
            if kid == TRACK_TYPE:
                t["type"] = _uint(f, ksize)
            elif kid == TRACK_NUMBER:
                t["track"] = _uint(f, ksize)
            elif kid == CODEC_ID:
                t["codec"] = _text(f, ksize)
            elif kid == LANGUAGE:
                t["lang"] = _text(f, ksize).lower() or "eng"
            elif kid == subtitles.LANGUAGE_BCP47:
                t["bcp47"] = _text(f, ksize).lower()
            elif kid == subtitles.NAME:
                t["name"] = _text(f, ksize)
            elif kid == subtitles.FLAG_FORCED:
                t["forced"] = bool(_uint(f, ksize))
            elif kid == FLAG_DEFAULT:
                t["default"] = bool(_uint(f, ksize))
            elif kid == CONTENT_ENCODINGS:
                # older mkvmerge versions zlib-compressed text subtitles; others strip a common header
                for _, s1, d1 in [c for c in _children(r, kdata, ksize) if c[0] == CONTENT_ENCODING]:
                    for k2, s2, d2 in [c for c in _children(r, d1, s1) if c[0] == CONTENT_COMPRESSION]:
                        algo, settings = 0, b""
                        for k3, s3, d3 in list(_children(r, d2, s2)):
                            f.seek(d3)
                            if k3 == COMP_ALGO:
                                algo = _uint(f, s3)
                            elif k3 == COMP_SETTINGS:
                                settings = f.read(s3)
                        t["comp"] = (algo, settings)
        if t["type"] == subtitles.SUBTITLE_TRACK and t["track"] is not None:
            out.append(t)
    return out


def _sub_lang(t):
    lang = (t["bcp47"] or t["lang"] or "und").split("-")[0]
    return "en" if lang in ("en", "eng") or "english" in (t["name"] or "").lower() else lang


def _mkv_open(f):
    """(segment data start, segment end, {Info, Tracks, Cues: (start, size)}, first cluster position)."""
    r = _Reader(f)
    found = mkv_sections(r, (MKV_INFO, TRACKS, MKV_CUES))
    f.seek(0)
    eid, size, data = r.element()
    f.seek(data + size)
    eid, seg_size, seg = r.element()
    seg_end = seg + seg_size if seg_size is not None else None
    first, p = None, seg
    while seg_end is None or p < seg_end:
        f.seek(p)
        try:
            eid, esize, data = r.element()
        except (EOFError, ValueError):
            break
        if eid == CLUSTER:
            first = p
            break
        if esize is None:
            break
        p = data + esize
    return r, seg, seg_end, found, first


def _lang_label(lang):
    return "English" if lang == "en" else "Subtitles" if lang in ("und", "") else \
        subtitles.OTHER.get(lang, lang.upper() if len(lang) <= 3 else lang.capitalize())


def _lang_code(name):
    """A two-letter code for a language name or code ("Chinese", "chi" -> "zh"); "und" when unknown."""
    if not name:
        return "und"
    full = subtitles.OTHER.get(name.lower(), name)
    return next((k for k, v in subtitles.OTHER.items() if v == full and len(k) == 2), name.lower()[:3])


def inner_subs(info):
    """The subtitle tracks inside an MKV file (from probe()): [{track, lang, label, forced, default, text}]. text
    says the browser can show it once read out of the file (SRT/ASS/WebVTT); picture subtitles (PGS, VobSub)
    cannot be shown and have text False."""
    out = []
    for t in info.get("subs") or []:
        lang = _sub_lang(t)
        label = _lang_label(lang)
        if t["name"] and t["name"].strip().lower() not in (label.lower(), lang, "english", "forced",
                                                           "english-forced", "english forced"):
            label += f" · {t['name'].strip()[:40]}"
        out.append({"track": t["track"], "lang": "en" if lang == "en" else _lang_code(lang),
                    "label": label + (" (forced)" if t["forced"] or "forced" in (t["name"] or "").lower() else ""),
                    "forced": t["forced"] or "forced" in (t["name"] or "").lower(), "default": t["default"],
                    "text": t["codec"] in TEXT_CODECS})
    return out


def _ass_text(payload):
    """The Text field of a Matroska ASS/SSA event (ReadOrder, Layer, Style, Name, MarginL/R/V, Effect, Text)."""
    parts = payload.split(",", 8)
    text = parts[8] if len(parts) == 9 else payload
    if re.search(r"\{[^}]*\\p[1-9]", text):          # vector drawings, not words
        return ""
    text = re.sub(r"\{[^}]*\}", "", text)
    return text.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ").strip()


def _subtitle_cue_spots(r, found, seg, wanted):
    """{track: [(cluster position, position of the block inside the cluster or None)]} from the Cues, for the
    wanted tracks that the Cues list (mkvmerge lists every subtitle line; other muxers only video key frames)."""
    f, spots = r.f, {}
    if MKV_CUES not in found:
        return spots
    for eid, esize, data in list(_children(r, *found[MKV_CUES])):
        if eid != CUE_POINT:
            continue
        for k, s, d in list(_children(r, data, esize)):
            if k != CUE_TRACK_POS:
                continue
            track = cpos = rel = None
            for k2, s2, d2 in list(_children(r, d, s)):
                f.seek(d2)
                if k2 == CUE_TRACK:
                    track = _uint(f, s2)
                elif k2 == CUE_CLUSTER_POS:
                    cpos = seg + _uint(f, s2)
                elif k2 == CUE_RELATIVE_POS:
                    rel = _uint(f, s2)
            if track in wanted and cpos is not None:
                spots.setdefault(track, []).append((cpos, rel))
    return spots


def read_inner_subs(raw, size, wanted, progress=None):
    """Read the text subtitle tracks `wanted` (track numbers) out of an MKV file object:
    {track: [[start ms, end ms, text]]}. When the Cues list those tracks' blocks (mkvmerge), only those blocks are
    read; otherwise every Cluster is walked, reading only the block headers, and all text tracks come back since
    the walk costs the same. progress(done bytes, total bytes) is called now and then."""
    import zlib
    f = _ChunkFile(raw, size)
    r, seg, seg_end, found, first = _mkv_open(f)
    f.pieces.clear()
    if TRACKS not in found or first is None:
        return {}
    texts = {t["track"]: t for t in _mkv_text_tracks(r, found[TRACKS]) if t["codec"] in TEXT_CODECS}
    wanted = {n for n in wanted if n in texts}
    if not wanted:
        return {}
    scale = 1_000_000
    if MKV_INFO in found:
        for eid, esize, data in list(_children(r, *found[MKV_INFO])):
            if eid == TIMECODE_SCALE:
                f.seek(data)
                scale = _uint(f, esize) or scale
    spots = _subtitle_cue_spots(r, found, seg, wanted)
    direct = all(spots.get(n) for n in wanted)
    if not direct:
        f.PIECE, f.pieces = 1024 * 1024, {}          # the walk reads most of the file: big pieces, fewer reads
    tracks = {n: texts[n] for n in (wanted if direct else texts)}
    out = {n: [] for n in tracks}
    seen = set()

    def block(data, bsize, cluster_tc, duration):
        f.seek(data)
        head = f.read(min(bsize, 12))
        if not head:
            return
        first_byte, length = head[0], 1
        while length <= 8 and not first_byte & (0x80 >> (length - 1)):
            length += 1
        if length > 8 or len(head) < length + 3:
            return
        track = first_byte & (0xFF >> length)
        for c in head[1:length]:
            track = (track << 8) | c
        if track not in tracks or (track, data) in seen:
            return
        seen.add((track, data))
        rel = int.from_bytes(head[length:length + 2], "big", signed=True)
        if head[length + 2] & 0x06:                   # laced: not used for subtitles
            return
        f.seek(data + length + 3)
        payload = f.read(bsize - length - 3)
        comp = tracks[track]["comp"]
        if comp:
            try:
                payload = zlib.decompress(payload) if comp[0] == 0 else comp[1] + payload if comp[0] == 3 \
                    else payload
            except zlib.error:
                return
        text = payload.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n").strip("\0").strip()
        if TEXT_CODECS[tracks[track]["codec"]] == "ass":
            text = _ass_text(text)
        if not text:
            return
        start = (cluster_tc + rel) * scale // 1_000_000
        end = start + duration * scale // 1_000_000 if duration else None
        out[track].append([start, end, text])

    def element(kid, ksize, kdata, tc):
        if kid == SIMPLE_BLOCK:
            block(kdata, ksize, tc, None)
        elif kid == BLOCK_GROUP:
            blk, dur = None, None
            for k2, s2, d2 in list(_children(r, kdata, ksize)):
                if k2 == BLOCK:
                    blk = (d2, s2)
                elif k2 == BLOCK_DURATION:
                    f.seek(d2)
                    dur = _uint(f, s2)
            if blk:
                block(blk[0], blk[1], tc, dur)

    def cluster(pos, only_tc=False):
        """Walk the Cluster at pos; returns (its timecode, where the next top-level element starts)."""
        f.seek(pos)
        eid, esize, data = r.element()
        if eid != CLUSTER:
            raise ValueError("no cluster there")
        cend = data + esize if esize is not None else None
        tc, p = 0, data
        while cend is None or p < cend:
            f.seek(p)
            try:
                kid, ksize, kdata = r.element()
            except (EOFError, ValueError):
                return tc, None
            if kid >= 0x10000000 or ksize is None:       # the next top-level element (unknown-size cluster)
                return tc, p
            if kid == CLUSTER_TIMECODE:
                f.seek(kdata)
                tc = _uint(f, ksize)
                if only_tc:
                    return tc, None
            elif not only_tc:
                element(kid, ksize, kdata, tc)
            p = kdata + ksize
        return tc, cend

    if direct:
        todo = sorted({s for n in wanted for s in spots[n]}, key=lambda s: (s[0], s[1] or 0))
        times, walked = {}, set()
        for i, (cpos, rel) in enumerate(todo):
            if progress and i % 200 == 0:
                progress(i, len(todo))
            try:
                if rel is None:
                    if cpos not in walked:
                        walked.add(cpos)
                        cluster(cpos)
                    continue
                if cpos not in times:
                    times[cpos] = cluster(cpos, only_tc=True)[0]
                f.seek(cpos)
                _, _, cdata = r.element()
                f.seek(cdata + rel)
                kid, ksize, kdata = r.element()
                element(kid, ksize, kdata, times[cpos])
            except (EOFError, ValueError):
                continue
    else:
        pos = first
        while pos is not None and (seg_end is None or pos < seg_end):
            if progress:
                progress(pos, size)
            f.seek(pos)
            try:
                eid, esize, data = r.element()
            except (EOFError, ValueError):
                break
            if eid != CLUSTER:
                if esize is None:
                    break
                pos = data + esize
                continue
            try:
                pos = cluster(pos)[1]
            except (EOFError, ValueError):
                break
    for cues in out.values():
        cues.sort(key=lambda c: c[0])
        for i, c in enumerate(cues):                  # no duration: until the next line, at most 5 s
            if c[1] is None:
                nxt = cues[i + 1][0] if i + 1 < len(cues) else c[0] + 5000
                c[1] = min(nxt, c[0] + 5000)
    return out


def _vtt_time(ms):
    h, ms = divmod(int(ms), 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def cues_to_vtt(cues):
    lines = ["WEBVTT", ""]
    for start, end, text in cues:
        text = re.sub(r"&(?![a-z]+;|#\d+;)", "&amp;", text).replace("-->", "→")
        text = re.sub(r"\n\s*\n", "\n", text)
        lines += [f"{_vtt_time(start)} --> {_vtt_time(max(end, start + 1))}", text, ""]
    return "\n".join(lines)


# Lines read out of a file are kept in data/subcache/ (one JSON file per video version), since walking a file
# without subtitle cues reads most of it. One reading per file at a time; the phone page asks for the likely track
# as soon as a title is opened (prepare_inner), so it is usually ready when Play is pressed.
_sub_mem, _sub_locks, _sub_jobs = {}, {}, {}
_sub_guard = threading.Lock()
_sub_queue = []
_sub_wake = threading.Event()


def _sub_cache_dir():
    import db
    return os.path.join(db.DATA_DIR, "subcache")


def _file_key(path):
    st = os.stat(path)
    return f"{os.path.normcase(os.path.abspath(path))}|{st.st_size}|{int(st.st_mtime)}", st.st_size


def _cache_file(key):
    import hashlib
    return os.path.join(_sub_cache_dir(), hashlib.sha1(key.encode("utf-8")).hexdigest() + ".json")


def _cached(key):
    import json
    with _sub_guard:
        if key in _sub_mem:
            return _sub_mem[key]
    try:
        with open(_cache_file(key), encoding="utf-8") as fh:
            data = json.load(fh).get("tracks") or {}
    except (OSError, ValueError):
        data = {}
    with _sub_guard:
        _sub_mem[key] = data
    return data


def _store(key, tracks):
    import json
    with _sub_guard:
        data = dict(_sub_mem.get(key) or {})
        data.update({str(n): c for n, c in tracks.items()})
        _sub_mem[key] = data
    folder = _sub_cache_dir()
    try:
        os.makedirs(folder, exist_ok=True)
        tmp = _cache_file(key) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"key": key, "tracks": data}, fh, ensure_ascii=False)
        os.replace(tmp, _cache_file(key))
        names = sorted((e for e in os.scandir(folder) if e.name.endswith(".json")), key=lambda e: e.stat().st_mtime)
        for e in names[:-1000]:                       # keep the last 1,000 videos
            os.remove(e.path)
    except OSError:
        pass


def inner_cues(path, track):
    """The lines of one text subtitle track inside a video: [[start ms, end ms, text]], read once and cached."""
    key, size = _file_key(path)
    if str(track) in _cached(key):
        return _cached(key)[str(track)]
    with _sub_guard:
        lock = _sub_locks.setdefault(key, threading.Lock())
    with lock:
        if str(track) in _cached(key):
            return _cached(key)[str(track)]
        job = _sub_jobs[key] = {"done": 0, "total": 0}

        def progress(done, total):
            job["done"], job["total"] = done, total
        try:
            with open(path, "rb", buffering=0) as raw:
                found = read_inner_subs(raw, size, {track}, progress)
        finally:
            _sub_jobs.pop(key, None)
        found.setdefault(track, [])                   # nothing found: remember that too
        _store(key, found)
    return _cached(key).get(str(track), [])


def inner_state(path, track):
    """{ready} or {ready: False, percent} for a track being read (None when nobody started it)."""
    try:
        key, _ = _file_key(path)
    except OSError:
        return {"ready": False, "percent": None}
    if str(track) in _cached(key):
        return {"ready": True}
    job = _sub_jobs.get(key)
    pct = round(job["done"] * 100 / job["total"]) if job and job["total"] else None
    return {"ready": False, "percent": pct}


def prepare_inner(path, track):
    """Read a track in the background (one file after another), unless it is cached or queued."""
    try:
        key, _ = _file_key(path)
    except OSError:
        return
    if str(track) in _cached(key):
        return
    with _sub_guard:
        if (path, track) in _sub_queue:
            return
        _sub_queue.append((path, track))
        del _sub_queue[:-6]                           # only the last few titles opened
        if not getattr(prepare_inner, "worker", None):
            prepare_inner.worker = threading.Thread(target=_sub_worker, daemon=True, name="subtitle-reader")
            prepare_inner.worker.start()
    _sub_wake.set()


def _sub_worker():
    while True:
        _sub_wake.wait()
        with _sub_guard:
            job = _sub_queue.pop(0) if _sub_queue else None
            if not _sub_queue:
                _sub_wake.clear()
        if job:
            try:
                inner_cues(*job)
            except Exception as e:                    # an unreadable file must not stop the worker
                print(f"Subtitle reading failed for {job[0]}: {e}", flush=True)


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
