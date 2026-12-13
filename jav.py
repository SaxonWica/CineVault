"""CineVaultX: JAV titles. Folders and files are named by the release code ("SONE-639", "FC2-PPV-4797392",
"hhd800.com@SONE-639.mp4", "MIMK-188ch", "MIDA-246-uncensored-HD"); a scan in CineVaultX turns such entries into
kind 'jav' with the code as title, and the look-up below fills in title, actresses, studio, tags and the cover
from jav.guru (blocked by the internet provider at home: it needs the VPN), or for codes it does not have (many
FC2 uploads) title, date and cover from javmenu.com.
"""
import re

# A site prefix in front of the code: "hhd800.com@", "4k688.com@", "[javsubs91] "
SITE_PREFIX_RX = re.compile(r"^(?:[\w.-]+\.(?:com|net|org|cc|tv|me|xyz|top)@|\[[^\]]*\]\s*)", re.I)
FC2_RX = re.compile(r"^FC2[\s_-]*(?:PPV)?[\s_-]*(\d{5,8})(?!\d)(.*)$", re.I)
# "SONE-639", and amateur labels with a number in front: "200GANA-2995", "107SDHS-046", "250BOINBB-433"
CODE_RX = re.compile(r"^(\d{2,4})?([A-Z]{2,8})[\s_-]?(\d{2,5})(?!\d)(.*)$", re.I)
# Letters that start ordinary names, not studio codes: "EP01-03", "CD1", "Part2", "S01", "x264"
NOT_STUDIO = {"EP", "CD", "DISC", "DISK", "PART", "PT", "VOL", "SEASON", "SE", "EPS", "SP", "OVA", "OAD", "HD",
              "SD", "FHD", "UHD", "MP", "AVI", "MKV", "XVID", "DIVX", "AAC", "AC", "DTS", "HEVC", "AVC", "DVD",
              "BD", "WEB", "TS", "MPEG", "TOP", "NO", "VID", "CLIP", "SCENE", "TAKE", "TRACK"}
UNCENSORED_RX = re.compile(r"(?:^|[\s_.-])(?:uncensored|uncen|UC|U)(?=$|[\s_.-])", re.I)
CHINESE_SUB_RX = re.compile(r"^(?:[\s_-]?(?:ch|c)|[\s_.-]+(?:ch|chs|cht|chinese)(?:[\s_.-]?sub)?)(?=$|[\s_.-])", re.I)
PART_RX = re.compile(r"^[\s_-]*(?:\d{1,2}|[A-D]|cd\d|part\s?\d)$", re.I)


def parse(name):
    """The JAV code in a folder or file name and what the rest says: {code, uncensored, chinese_subs, uhd} or
    None. Only a name that starts with the code counts (after a download site's prefix)."""
    base = re.sub(r"\.(mp4|mkv|avi|wmv|mov|m4v|ts|iso)$", "", (name or "").strip(), flags=re.I)
    base = SITE_PREFIX_RX.sub("", base).strip()
    m = FC2_RX.match(base)
    if m:
        code, rest = f"FC2-PPV-{m.group(1)}", m.group(2)
    else:
        m = CODE_RX.match(base)
        if not m or m.group(2).upper() in NOT_STUDIO or (not m.group(1) and len(m.group(2)) > 6):
            return None
        letters, number, rest = (m.group(1) or "") + m.group(2).upper(), m.group(3), m.group(4)
        if len(number) < 3:
            number = number.zfill(3)
        code = f"{letters}-{number}"
    rest = rest or ""
    if rest and not re.match(r"^($|[\s_.\-\[(]|ch|c(?![a-z]))", rest, re.I):
        return None                 # "SONE639abc", "ABC-123xyz": not a code followed by tags
    return {"code": code,
            "uncensored": bool(UNCENSORED_RX.search(rest)),
            "chinese_subs": bool(CHINESE_SUB_RX.match(rest)),
            "uhd": bool(re.search(r"(?<![a-z0-9])(4k|2160p)(?![a-z0-9])", rest, re.I))}


def tag_entries(entries):
    """Make scanned entries named by a JAV code kind 'jav' with the code as title (the folder's name first, else
    its main video's). Uncensored releases get remark 'Uncensored', "ch"/"-C" releases subtitle 'CN', 4K ones
    quality 2160p. Returns how many entries were changed."""
    n = 0
    for e in entries:
        if e.get("kind") in ("series", "anime") and e.get("season"):
            continue
        name = e.get("name", "").split(" / ")[-1]
        info = parse(name)
        if not info and e.get("main_file"):
            info = parse(e["main_file"].replace("\\", "/").split("/")[-1])
        if not info:
            continue
        e["kind"] = "jav"
        e["title"] = info["code"]
        e["year"] = None
        if info["uncensored"]:
            e["remark"] = "Uncensored"
        if info["chinese_subs"]:
            e["subtitle_hint"] = "CN"
        if info["uhd"] and not e.get("quality"):
            e["quality"] = "2160p"
        n += 1
    return n


# ---------------------------------------------------------------- jav.guru look-up
# jav.guru is a WordPress site: its search API (wp-json/wp/v2/posts?search=) lists posts titled "[CODE] Title",
# and a post's page holds code, release date, director, studio (maker), label, actresses, tags and the cover.
# The home network's internet provider blocks it: the look-up works only through a VPN on that computer.

import html
import json
import os
import threading
import time
from datetime import datetime

import requests

import db

BASE = "https://jav.guru"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/130.0 Safari/537.36")
PAUSE = 1.5            # seconds between titles, so the site's protection does not take us for an attack
BLOCKED = ("jav.guru could not be reached. The internet provider blocks it: connect the VPN on the computer "
           "running CineVault and try again.")
CHALLENGED = "jav.guru asked for a browser check (too many requests?). Wait a few minutes and try again."

_session = requests.Session()
_session.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.8"})


class JavError(Exception):
    pass


def _get(url, **kw):
    try:
        r = _session.get(url, timeout=25, **kw)
    except (requests.ConnectionError, requests.Timeout) as e:
        raise JavError(BLOCKED) from e
    if r.status_code in (403, 429, 503) and ("Just a moment" in r.text[:3000] or "cf-" in r.text[:3000]):
        raise JavError(CHALLENGED)
    if r.status_code >= 400:
        raise JavError(f"jav.guru answered {r.status_code} for {url}")
    return r


def _bracket(title):
    m = re.match(r"^\s*\[([^\]]+)\]\s*(.*)$", title or "")
    return (m.group(1).strip().upper(), m.group(2)) if m else (None, title or "")


def clean_title(rendered):
    """'[SONE-656] (4K) Seduced by …' -> 'Seduced by …'."""
    text = html.unescape(_bracket(html.unescape(rendered or ""))[1])
    text = re.sub(r"^\s*(\((?:4K|HD|FHD|UHD|VR|Uncensored|Leaked)\)\s*)+", "", text, flags=re.I)
    return re.sub(r"\s+", " ", text).strip()


def search(code):
    """jav.guru posts for a code: [{id, code, title, link, date, class_list}] (variants like CODE-SUBS too)."""
    r = _get(f"{BASE}/wp-json/wp/v2/posts",
             params={"search": code, "per_page": 20, "_fields": "id,title,link,date,class_list"})
    try:
        posts = r.json()
    except ValueError as e:
        raise JavError(CHALLENGED) from e
    out = []
    for p in posts if isinstance(posts, list) else []:
        rendered = (p.get("title") or {}).get("rendered") or ""
        out.append({"id": p.get("id"), "code": _bracket(html.unescape(rendered))[0], "title": clean_title(rendered),
                    "link": p.get("link"), "date": p.get("date"), "class_list": p.get("class_list") or []})
    return out


VARIANT_ORDER = ["", "-UNCENSORED", "-UNCENSORED-LEAK", "-MR", "-SUBS"]


def pick(code, posts):
    """The post for exactly this release ("[SONE-639]"); else its variants (mosaic removed, subtitled)."""
    code = code.upper()

    def rank(p):
        c = (p["code"] or "").upper()
        if c == code:
            return 0
        if c.startswith(code + "-"):
            suffix = c[len(code):]
            return 1 + (VARIANT_ORDER.index(suffix) if suffix in VARIANT_ORDER else len(VARIANT_ORDER))
        return None
    ranked = sorted((r, i, p) for i, p in enumerate(posts) if (r := rank(p)) is not None)
    return ranked[0][2] if ranked else None


def _field(page, label):
    """The text after '<strong>Label:</strong>' in the post's info list, links as a list of their texts."""
    m = re.search(r"<strong>\s*(?:<span[^>]*>)?\s*" + label + r"s?\s*:\s*(?:</span>)?\s*</strong>(.*?)</li>",
                  page, re.I | re.S)
    if not m:
        return None
    links = [html.unescape(re.sub(r"<[^>]+>", "", a)).strip()
             for a in re.findall(r"<a\b[^>]*>(.*?)</a>", m.group(1), re.S)]
    links = [a for a in links if a]
    return links or html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() or None


def _slug_names(class_list, prefix):
    out = []
    for c in class_list:
        if c.startswith(prefix + "-"):
            slug = c[len(prefix) + 1:]
            if not slug.isdigit():
                out.append(" ".join(w.capitalize() for w in slug.split("-")))
    return out


def page_details(url, code):
    page = _get(url).text
    info = {}
    released = _field(page, "Release Date")
    if isinstance(released, str) and re.match(r"\d{4}-\d{2}-\d{2}", released):
        info["released"] = released[:10]
    for key, label in (("director", "Director"), ("maker", "Studio"), ("label", "Label"), ("actresses", "Actress"),
                       ("actors", "Actor"), ("series", "Series"), ("tags", "Tags"), ("categories", "Category")):
        v = _field(page, label)
        if v:
            info[key] = v if isinstance(v, list) else [v]
    cover = None
    m = re.search(r'class="large-screenimg"[^>]*>.*?<img[^>]+src="([^"]+)"', page, re.S)
    if m:
        cover = m.group(1)
    if not cover:
        key = re.sub(r"[^a-z0-9]", "", code.lower())
        m = re.search(r'(https?://[^"\'\s]+/' + key + r'pl\.jpg)', page)
        cover = m.group(1) if m else None
    if not cover:
        m = re.search(r'<meta property="og:image" content="([^"]+)"', page)
        cover = m.group(1) if m else None
    info["cover_url"] = cover
    return info


JAVMENU = "https://javmenu.com"


def javmenu_details(code):
    """The fallback for codes jav.guru does not have (many FC2 uploads): javmenu.com's page for the code gives
    a title (often Chinese for FC2), the publish date and a cover. None when it has no page for it."""
    m = re.match(r"FC2-PPV-(\d+)$", code)
    url = f"{JAVMENU}/en/FC2-{m.group(1)}" if m else f"{JAVMENU}/en/{code.lower()}"
    try:
        r = _session.get(url, timeout=25)
    except (requests.ConnectionError, requests.Timeout):
        return None
    if r.status_code != 200:
        return None
    page = r.text
    meta = lambda prop: (re.search(r'<meta (?:property|name)="' + prop + r'" content="([^"]*)"', page) or [None, None])[1]
    og_title = html.unescape(meta("og:title") or "")
    want = re.sub(r"[^A-Z0-9]", "", ("FC2-" + m.group(1)) if m else code)
    have = re.sub(r"[^A-Z0-9]", "", og_title.split(" ")[0].upper())
    if not og_title or have != want:
        return None                # "You May Like": javmenu has no page for this code
    title = re.sub(r"^\S+\s*", "", og_title)
    title = re.sub(r"^FC2-PPV-\d+\s*", "", title).strip()
    desc = html.unescape(meta("description") or "")
    released = re.search(r"Published on (\d{4}-\d{2}-\d{2})", desc)
    cover = meta("og:image")
    if cover and "logo" in cover:
        cover = None
    return {"code": code, "title": title or None, "url": url, "post_code": code,
            "released": released.group(1) if released else None, "cover_url": cover,
            "actresses": [], "maker": [], "label": [], "director": [], "tags": [], "categories": []}


def details(code):
    """Everything jav.guru knows about a release (else javmenu.com's page), or None when neither has it.
    Raises JavError when jav.guru cannot be reached."""
    post = pick(code, search(code))
    if not post:
        time.sleep(0.5)
        return javmenu_details(code)
    cl = post["class_list"]
    info = {"code": code.upper(), "title": post["title"], "url": post["link"], "post_code": post["code"],
            "actresses": _slug_names(cl, "actress"), "maker": _slug_names(cl, "maker"),
            "label": _slug_names(cl, "studio"), "director": _slug_names(cl, "director"),
            "tags": _slug_names(cl, "tag"), "categories": _slug_names(cl, "category")}
    try:
        info.update({k: v for k, v in page_details(post["link"], code).items() if v})
    except JavError:
        pass                       # the search answer alone still gives title, actresses, studio and tags
    return info


def download_cover(url, code):
    """Save the cover in this catalogue's posters folder; returns the file name or None."""
    if not url:
        return None
    name = "jav-" + re.sub(r"[^A-Za-z0-9-]", "", code.upper()) + ".jpg"
    path = os.path.join(db.poster_dir(), name)
    try:
        referer = JAVMENU + "/" if "jav.guru" not in url and "javguru" not in url else BASE + "/"
        r = _session.get(url, timeout=30, headers={"Referer": referer})
    except requests.RequestException:
        return None
    if r.status_code != 200 or not r.headers.get("Content-Type", "").startswith("image/") or len(r.content) < 2000:
        return None
    os.makedirs(db.poster_dir(), exist_ok=True)
    with open(path, "wb") as f:
        f.write(r.content)
    return name


def save(conn, code, info):
    """Store what was found and attach it to every item of that code: matched, cover as poster unless the item
    has one of its own. info None: not found."""
    now = datetime.now().isoformat(timespec="seconds")
    ids = [r["id"] for r in conn.execute("SELECT id FROM items WHERE kind = 'jav' AND upper(title) = ?",
                                         (code.upper(),))]
    if not info:
        conn.execute(f"UPDATE items SET meta_status = 'not_found', meta_tried_at = ? WHERE id IN "
                     f"({','.join('?' * len(ids))})", [now] + ids)
        return False
    cover = download_cover(info.get("cover_url"), code)
    j = lambda k: json.dumps(info.get(k) or [], ensure_ascii=False)
    conn.execute(
        "INSERT INTO jav(code, title, released, maker, label, director, actresses, tags, categories, series, "
        "url, cover_url, cover_file, fetched_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(code) DO UPDATE SET title=excluded.title, released=excluded.released, maker=excluded.maker, "
        "label=excluded.label, director=excluded.director, actresses=excluded.actresses, tags=excluded.tags, "
        "categories=excluded.categories, series=excluded.series, url=excluded.url, cover_url=excluded.cover_url, "
        "cover_file=COALESCE(excluded.cover_file, jav.cover_file), fetched_at=excluded.fetched_at",
        (code.upper(), info.get("title"), info.get("released"), j("maker"), j("label"), j("director"),
         j("actresses"), j("tags"), j("categories"), j("series"), info.get("url"), info.get("cover_url"), cover, now))
    year = int(info["released"][:4]) if info.get("released") else None
    marks = ",".join("?" * len(ids))
    conn.execute(f"UPDATE items SET meta_status = 'matched', match_source = 'jav', meta_tried_at = ?, "
                 f"year = COALESCE(year, ?), updated_at = datetime('now') WHERE id IN ({marks})", [now, year] + ids)
    if cover:
        conn.execute(f"UPDATE items SET poster_file = ? WHERE id IN ({marks}) AND (poster_file IS NULL OR "
                     f"poster_file LIKE 'jav-%')", [cover] + ids)
    return True


def record(conn, code):
    """The stored jav.guru details of a code as a dict (lists decoded), or None."""
    r = conn.execute("SELECT * FROM jav WHERE code = ?", ((code or "").upper(),)).fetchone()
    if not r:
        return None
    d = dict(r)
    for k in ("maker", "label", "director", "actresses", "tags", "categories", "series"):
        try:
            d[k] = json.loads(d[k] or "[]")
        except ValueError:
            d[k] = []
    return d


def lookup_item(conn, item_id):
    """Look one item's code up now (the title window's button). Returns True when found."""
    it = conn.execute("SELECT title, kind, scan_file FROM items WHERE id = ?", (item_id,)).fetchone()
    if not it:
        raise JavError("Title not found.")
    info = parse(it["title"]) or parse(os.path.basename((it["scan_file"] or "").replace("\\", "/")))
    if not info:
        if it["kind"] != "jav":
            raise JavError(f"“{it['title']}” is not a JAV code (like SONE-639 or FC2-PPV-1234567), so it cannot be "
                           "looked up. Edit the title to its code first.")
        info = {"code": it["title"].upper()}
    code = info["code"]
    if code != it["title"] or it["kind"] != "jav":
        conn.execute("UPDATE items SET title = ?, kind = 'jav', year = NULL WHERE id = ?", (code, item_id))
    found = save(conn, code, details(code))
    conn.commit()
    return found


def adopt_codes(conn):
    """Entries catalogued as movie or other whose name is a JAV code (scanned before a code form was known):
    make them kind jav with the code as title, so the look-up includes them."""
    for r in conn.execute("SELECT id, title, scan_file FROM items WHERE kind IN ('movie', 'other')").fetchall():
        info = parse(r["title"]) or parse(os.path.basename((r["scan_file"] or "").replace("\\", "/")))
        if info:
            conn.execute("UPDATE items SET kind = 'jav', title = ?, year = NULL, meta_status = 'pending' "
                         "WHERE id = ?", (info["code"], r["id"]))
    conn.commit()


class Fetcher:
    """Looks up CineVaultX's JAV titles on jav.guru in the background, one code at a time. Same status shape as
    metadata.bulk, so the page's top-bar chip and drive button work for it."""

    def __init__(self):
        self.lock = threading.Lock()
        self.stop_flag = threading.Event()
        self.state = {"running": False, "job": "jav", "done": 0, "total": 0, "matched": 0, "not_found": 0,
                      "current": None, "message": None}

    def status(self):
        with self.lock:
            return dict(self.state)

    def stop(self):
        self.stop_flag.set()

    def start(self, drive=None, retry_not_found=False):
        """Start in the caller's context (CineVaultX's database). False when already running."""
        import contextvars
        with self.lock:
            if self.state["running"]:
                return False
            self.stop_flag.clear()
            self.state = {"running": True, "job": "jav", "done": 0, "total": 0, "matched": 0, "not_found": 0,
                          "current": None, "message": None}
        threading.Thread(target=contextvars.copy_context().run, args=(self._run, drive, retry_not_found),
                         daemon=True).start()
        return True

    def _run(self, drive, retry_not_found):
        message = None
        try:
            with db.connect() as conn:
                adopt_codes(conn)
                sql = ("SELECT DISTINCT upper(title) AS code FROM items WHERE kind = 'jav' AND (meta_status = 'pending'"
                       + (" OR meta_status = 'not_found'" if retry_not_found else "") + ")")
                args = []
                if drive:
                    sql += " AND drive = ?"
                    args.append(drive)
                codes = [r["code"] for r in conn.execute(sql + " ORDER BY code", args)]
            with self.lock:
                self.state["total"] = len(codes)
            for i, code in enumerate(codes):
                if self.stop_flag.is_set():
                    message = "Stopped."
                    break
                with self.lock:
                    self.state["current"] = code
                info = details(code)
                with db.connect() as conn:
                    found = save(conn, code, info)
                with self.lock:
                    self.state["done"] = i + 1
                    self.state["matched" if found else "not_found"] += 1
                if i + 1 < len(codes):
                    time.sleep(PAUSE)
        except JavError as e:
            message = str(e)
        except Exception as e:          # never leave the chip spinning
            message = f"The look-up stopped with an error: {e}"
        with self.lock:
            self.state.update(running=False, current=None, message=message)


fetcher = Fetcher()
