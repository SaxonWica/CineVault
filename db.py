"""SQLite storage for CineVault."""
import contextvars
import functools
import os
import re
import sqlite3
import unicodedata

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("CINEVAULT_DATA", os.path.join(BASE_DIR, "data"))
DB_PATH = os.path.join(DATA_DIR, "cinevault.db")
POSTER_DIR = os.path.join(DATA_DIR, "posters")
# CineVaultX: a second, separate catalogue (its own database, posters and drive tags) that a request uses only when
# it carries a valid unlock token (app.py sets the flag per request). Threads started for a request copy it along.
VAULT_DIR = os.path.join(DATA_DIR, "vault")
_vault = contextvars.ContextVar("cinevault_vault", default=False)
# Settings that belong to the computer, not to a catalogue: CineVaultX reads and writes them in the main database.
SHARED_SETTINGS = {"omdb_api_key", "tmdb_api_key", "opensubtitles_api_key", "opensubtitles_user",
                   "opensubtitles_password", "smartctl_path", "tailnet"}


def in_vault():
    return _vault.get()


def set_vault(on):
    """Use the CineVaultX catalogue (on) or the normal one in this context; returns a token for reset_vault."""
    return _vault.set(bool(on))


def reset_vault(token):
    _vault.reset(token)


def data_dir():
    return VAULT_DIR if in_vault() else DATA_DIR


def db_path():
    return os.path.join(data_dir(), "cinevault.db")


def poster_dir():
    return os.path.join(data_dir(), "posters")

SCHEMA = """
CREATE TABLE IF NOT EXISTS drives (
    label          TEXT PRIMARY KEY,
    capacity_bytes INTEGER,
    notes          TEXT,
    brand          TEXT,
    model          TEXT,
    serial         TEXT,
    purchased      TEXT,
    status         TEXT NOT NULL DEFAULT 'active',  -- active | spare | retired | failed
    location       TEXT,
    media          TEXT NOT NULL DEFAULT 'hdd',     -- hdd | disc (DVD/CD from the old DivX sheets)
    disk_id        TEXT,                            -- id in CineVault-drive.json at the disk's root (drivetag.py)
    last_root      TEXT,                            -- where the disk was mounted at the last scan (a drive letter or share)
    last_scan_path TEXT,                            -- the folder the last scan of this drive read (to offer it on a rescan)
    health         TEXT,                            -- JSON of the last disk health check (health.py)
    health_at      TEXT,                            -- when that check ran
    scan_folder    TEXT                             -- Scan drive reads only this folder (below the root, e.g. "Anime"); empty: all of it
);

-- Metadata from IMDb (via OMDb), shared by every copy of the same title.
CREATE TABLE IF NOT EXISTS titles (
    imdb_id      TEXT PRIMARY KEY,
    title        TEXT,
    year         TEXT,
    type         TEXT,
    rated        TEXT,
    released     TEXT,
    runtime      TEXT,
    genre        TEXT,
    director     TEXT,
    writer       TEXT,
    actors       TEXT,
    plot         TEXT,
    language     TEXT,
    country      TEXT,
    awards       TEXT,
    poster_url   TEXT,
    poster_local INTEGER DEFAULT 0,
    imdb_rating  REAL,
    imdb_votes   INTEGER,
    rt_rating    INTEGER,
    metascore    INTEGER,
    box_office   TEXT,
    total_seasons TEXT,
    raw_json     TEXT,
    fetched_at   TEXT,
    tmdb_collection_id INTEGER,  -- TMDB franchise ("The Hunger Games Collection"), for Organize
    tmdb_collection    TEXT,
    tmdb_checked_at    TEXT,
    original_title     TEXT,         -- TMDB's title in the original language ("Ada Apa dengan Cinta?")
    original_language  TEXT,         -- its ISO 639-1 code ("id")
    original_checked_at TEXT
);

-- One row per physical copy you own.
CREATE TABLE IF NOT EXISTS items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL,
    year        INTEGER,
    kind        TEXT NOT NULL DEFAULT 'movie',  -- movie | series | anime | short | documentary | music | other
    quality     TEXT,
    container   TEXT,
    remark      TEXT,
    size_bytes  INTEGER,
    audio       TEXT,
    subtitle    TEXT,
    collection  TEXT,
    note        TEXT,
    drive       TEXT,
    action_plan TEXT,
    season      TEXT,
    episodes    TEXT,
    imdb_id     TEXT REFERENCES titles(imdb_id) ON DELETE SET NULL,
    poster_file TEXT,  -- custom poster for an item with no IMDb match
    keep_name INTEGER DEFAULT 0,  -- 1: keep the catalogued title and folder name (IMDb titles / IMDb folder names skip it)
    match_source TEXT, -- auto | manual
    meta_status TEXT NOT NULL DEFAULT 'pending', -- pending | matched | not_found | ignored
    source      TEXT,
    source_row  INTEGER,
    scan_path   TEXT,  -- where the last folder scan found it (for troubleshooting)
    scan_name   TEXT,  -- the folder or file name as found on disk
    scan_file   TEXT,  -- its main video file
    scanned_at  TEXT,
    files       TEXT,  -- series seasons: JSON list of the episode files a scan found (path, size, episode, quality, subs)
    meta_tried_at TEXT,  -- when automatic matching last tried it (not_found titles are tried again after a while)
    created_at  TEXT DEFAULT (datetime('now')),
    updated_at  TEXT DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_items_drive ON items(drive);
CREATE INDEX IF NOT EXISTS idx_items_imdb ON items(imdb_id);
CREATE INDEX IF NOT EXISTS idx_items_collection ON items(collection);
-- the library's "other copies" count looks copies up by title and year
CREATE INDEX IF NOT EXISTS idx_items_title_year ON items(title COLLATE NOCASE, year);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- IMDb episodes of a series season, from OMDb's season look-up (imdb_id is the series')
CREATE TABLE IF NOT EXISTS episodes (
    imdb_id     TEXT NOT NULL,
    season      INTEGER NOT NULL,
    episode     INTEGER NOT NULL,
    title       TEXT,
    released    TEXT,
    rating      REAL,
    episode_imdb_id TEXT,
    PRIMARY KEY (imdb_id, season, episode)
);
CREATE TABLE IF NOT EXISTS episode_seasons (
    imdb_id     TEXT NOT NULL,
    season      INTEGER NOT NULL,
    fetched_at  TEXT,
    found       INTEGER,   -- episodes OMDb listed (0: OMDb has no such season)
    PRIMARY KEY (imdb_id, season)
);

-- Wish list: films to look for (Update Collection → Missing films); removed once the catalogue has them
CREATE TABLE IF NOT EXISTS wishlist (
    id             INTEGER PRIMARY KEY,
    tmdb_id        INTEGER UNIQUE,
    imdb_id        TEXT,
    title          TEXT NOT NULL,
    original_title TEXT,
    year           TEXT,
    poster         TEXT,
    franchise      TEXT,
    added_at       TEXT
);

-- CineVaultX: what jav.guru says about a JAV release code (lists as JSON arrays)
CREATE TABLE IF NOT EXISTS jav (
    code        TEXT PRIMARY KEY,
    title       TEXT,
    released    TEXT,
    maker       TEXT,
    label       TEXT,
    director    TEXT,
    actresses   TEXT,
    tags        TEXT,
    categories  TEXT,
    series      TEXT,
    url         TEXT,
    cover_url   TEXT,
    cover_file  TEXT,
    fetched_at  TEXT
);
"""


# Kinds that have seasons and episodes. Anime is one kind for shows, OVAs, specials and films alike; it behaves
# as a series everywhere (a film or OVA without a season is a one-entry series, like a Kamen Rider film).
SERIES_KINDS = ("series", "anime")
SERIES_SQL = "('series', 'anime')"


def is_series(kind):
    return kind in SERIES_KINDS


def norm(text):
    """Lowercase, strip accents and punctuation: 'Spider-Man: No Way' -> 'spider man no way'."""
    if text is None:
        return ""
    text = unicodedata.normalize("NFKD", str(text))
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"[^\w\s]", " ", text.lower())
    return re.sub(r"\s+", " ", text).strip()


# SQL's norm(): library search runs it over every row's title, cast and director, several times per page (the count,
# the sizes, the page itself). Those texts seldom change, so the answers are remembered (about 20 MB at most).
_norm_sql = functools.lru_cache(maxsize=200_000)(norm)


# The disc of a film split over several discs: "Arisan Disc 1.iso", "Arisan - Disc 2", "Movie.CD1.avi"; on a VCD a
# bare number at the end counts too ("Selendang Rocker 2.nrg"). Discs of one film are parts, never duplicates.
DISC_RX = re.compile(r"(?i)(?:^|[\s._-])(?:disc|disk|cd|dvd)[\s._-]?(\d{1,2})$")
TRAILING_NO_RX = re.compile(r"\s(\d)$")
DISC_IMAGE_EXTS = (".iso", ".nrg", ".img")


def disc_number(name, remark=None):
    """The disc number in a title or scanned file name, else None."""
    if not name:
        return None
    base = name
    if os.path.splitext(base)[1].lower() in DISC_IMAGE_EXTS + (".avi", ".mkv", ".mp4", ".mpg", ".dat", ".vob"):
        base = os.path.splitext(base)[0]
    base = base.strip()
    m = DISC_RX.search(base)
    if m:
        return int(m.group(1))
    if (remark or "").upper() == "VCD":
        m = TRAILING_NO_RX.search(base)
        if m:
            return int(m.group(1))
    return None


def connect(path=None):
    """A connection to this context's catalogue (CineVaultX's when in_vault()), or to the database at path."""
    path = path or db_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.create_function("norm", 1, _norm_sql, deterministic=True)
    conn.create_function("discno", 2, disc_number, deterministic=True)
    return conn


def init_db():
    os.makedirs(poster_dir(), exist_ok=True)
    with connect() as conn:
        conn.executescript(SCHEMA)
        # Upgrade databases created before drive details existed.
        have = {r["name"] for r in conn.execute("PRAGMA table_info(drives)")}
        for col, ddl in DRIVE_UPGRADES:
            if col not in have:
                conn.execute(f"ALTER TABLE drives ADD COLUMN {col} {ddl}")
        have = {r["name"] for r in conn.execute("PRAGMA table_info(items)")}
        if "poster_file" not in have:
            conn.execute("ALTER TABLE items ADD COLUMN poster_file TEXT")
        if "match_source" not in have:
            conn.execute("ALTER TABLE items ADD COLUMN match_source TEXT")
        if "keep_name" not in have:
            conn.execute("ALTER TABLE items ADD COLUMN keep_name INTEGER DEFAULT 0")
        have_t = {r["name"] for r in conn.execute("PRAGMA table_info(titles)")}
        for col, ddl in (("tmdb_collection_id", "INTEGER"), ("tmdb_collection", "TEXT"), ("tmdb_checked_at", "TEXT"),
                         ("original_title", "TEXT"), ("original_language", "TEXT"), ("original_checked_at", "TEXT")):
            if col not in have_t:
                conn.execute(f"ALTER TABLE titles ADD COLUMN {col} {ddl}")
        for col in ("scan_path", "scan_name", "scan_file", "scanned_at", "meta_tried_at", "files"):
            if col not in have:
                conn.execute(f"ALTER TABLE items ADD COLUMN {col} TEXT")
        # The edition is just "TrueHD", with or without Atmos.
        conn.execute("UPDATE items SET remark = 'TrueHD' WHERE remark LIKE 'TrueHD %Atmos'")
        if not conn.execute("SELECT 1 FROM settings WHERE key = 'disc_titles_v1'").fetchone():
            for r in conn.execute("SELECT id, title, scan_name, remark FROM items WHERE scan_name IS NOT NULL "
                                  "AND UPPER(COALESCE(container,'')) IN ('ISO', 'NRG', 'IMG')").fetchall():
                n = disc_number(r["scan_name"], r["remark"])
                if n and disc_number(r["title"], r["remark"]) is None:
                    conn.execute("UPDATE items SET title = ? WHERE id = ?", (f"{r['title']} - Disc {n}", r["id"]))
            # a first disc whose file was renamed without its number ("Selendang Rocker [2009].nrg" next to
            # "... Disc 2"): the one numberless disc image of that IMDb title on that drive is Disc 1
            imgs = conn.execute("SELECT id, title, remark, drive, imdb_id FROM items WHERE imdb_id IS NOT NULL "
                                "AND UPPER(COALESCE(container,'')) IN ('ISO', 'NRG', 'IMG')").fetchall()
            sets = {}
            for r in imgs:
                sets.setdefault((r["drive"], r["imdb_id"]), []).append(r)
            for group in sets.values():
                nos = {disc_number(r["title"], r["remark"]) for r in group}
                bare = [r for r in group if disc_number(r["title"], r["remark"]) is None]
                if len(bare) == 1 and len(group) > 1 and 1 not in nos:
                    conn.execute("UPDATE items SET title = ? WHERE id = ?", (f"{bare[0]['title']} - Disc 1", bare[0]["id"]))
            conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES('disc_titles_v1', '1')")


        if not conn.execute("SELECT 1 FROM settings WHERE key = 'entities_v1'").fetchone():
            # OMDb sent some titles, plots and episode names with HTML entities ("&quot;Torture,&quot;"): decode them
            for table, key, cols in (("titles", "imdb_id", ("title", "plot", "original_title", "director", "writer",
                                                             "actors", "awards")),
                                     ("items", "id", ("title",)), ("episodes", "rowid", ("title",))):
                for col in cols:
                    for r in conn.execute(f"SELECT {key} AS k, {col} AS v FROM {table} WHERE {col} LIKE '%&%;%'").fetchall():
                        if unescape(r["v"]) != r["v"]:
                            conn.execute(f"UPDATE {table} SET {col} = ? WHERE {key} = ?", (unescape(r["v"]), r["k"]))
            conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES('entities_v1', '1')")


ENTITY_RX = re.compile(r"&(?:#\d{1,6}|#x[0-9a-fA-F]{1,6}|[a-zA-Z]{2,8});")


def unescape(text):
    """Text with HTML entities decoded ("&quot;" -> '"', "&#39;" -> "'"); a plain "&" is left alone."""
    import html
    return html.unescape(text) if isinstance(text, str) and ENTITY_RX.search(text) else text


DRIVE_STATUSES = ("active", "spare", "retired", "failed")
DRIVE_TEXT_FIELDS = ("notes", "brand", "model", "serial", "purchased", "location")
DRIVE_UPGRADES = [
    ("brand", "TEXT"), ("model", "TEXT"), ("serial", "TEXT"), ("purchased", "TEXT"),
    ("status", "TEXT NOT NULL DEFAULT 'active'"), ("location", "TEXT"),
    ("media", "TEXT NOT NULL DEFAULT 'hdd'"), ("disk_id", "TEXT"), ("last_root", "TEXT"),
    ("last_scan_path", "TEXT"), ("health", "TEXT"), ("health_at", "TEXT"), ("scan_folder", "TEXT"),
]
DRIVE_MEDIA = ("hdd", "disc")


def get_setting(conn, key, default=None):
    if in_vault() and key in SHARED_SETTINGS:
        with connect(DB_PATH) as main:
            row = main.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn, key, value):
    if in_vault() and key in SHARED_SETTINGS:
        with connect(DB_PATH) as main:
            set_setting_in(main, key, value)
        return
    set_setting_in(conn, key, value)


def set_setting_in(conn, key, value):
    conn.execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def capacity_from_label(label):
    """'4TB-A' -> 4e12 bytes, '1.5TB-A' -> 1.5e12 (nominal, as printed on the drive)."""
    # anywhere in the label: "4TB-A", "JK4TB-SERIES-A"
    m = re.search(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(TB|GB)(?![a-z])", label or "", re.I)
    if not m:
        return None
    n = float(m.group(1))
    return int(n * (10**12 if m.group(2).upper() == "TB" else 10**9))


def ensure_drive(conn, label, media="hdd"):
    """Add a drive (or disc) to the list if it is not there yet."""
    if not label:
        return
    conn.execute(
        "INSERT OR IGNORE INTO drives(label, capacity_bytes, media) VALUES(?, ?, ?)",
        (label, capacity_from_label(label), media),
    )
