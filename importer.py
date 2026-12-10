"""Import the Excel catalogue into the CineVault database.

Imports the HDD sheet (movies on hard drives) and the Series sheet (series seasons on numbered discs).

Usage:
    python importer.py "DivX Movies.xlsx"                  # import every sheet not imported yet
    python importer.py "DivX Movies.xlsx" --only series    # just one sheet (hdd or series)
    python importer.py "DivX Movies.xlsx" --replace        # re-import, keeping fetched IMDb matches
"""
import argparse
import re
import sys

import openpyxl

import db

# Header text in the sheet -> our column name.
HDD_COLUMNS = {
    "no": "source_row",
    "movie title": "title",
    "year": "year",
    "quality": "quality",
    "type": "container",
    "remark": "remark",
    "size": "size_bytes",
    "audio": "audio",
    "subtitle": "subtitle",
    "note": "note",
    "disc id": "drive",
    "action plan": "action_plan",
}

# Guess the kind of content from its collection / note. Editable afterwards in the app.
KIND_RULES = [
    ("series", re.compile(r"band of brothers|story of india", re.I)),
    ("short", re.compile(r"short|looney tunes|peanuts", re.I)),
    ("documentary", re.compile(r"documentar|documenter|national geographic|imax|landscape|earthscape", re.I)),
    ("music", re.compile(r"music|cirque du soleil", re.I)),
    ("other", re.compile(r"hd demo", re.I)),
]


def clean_remark(v):
    """The edition from the sheet; "TrueHD Atmos" is catalogued as just "TrueHD"."""
    s = clean_str(v)
    return "TrueHD" if s and re.match(r"truehd.*atmos", s, re.I) else s


def clean_str(v):
    if v is None:
        return None
    if isinstance(v, (int, float)) and v == 0:
        return None
    s = str(v).strip()
    return s or None


def clean_year(v):
    if isinstance(v, (int, float)):
        return int(v) if 1870 < v < 2100 else None
    m = re.search(r"\b(18[89]\d|19\d\d|20\d\d)\b", str(v or ""))
    return int(m.group(1)) if m else None


def guess_kind(collection, note, title):
    hay = " ".join(x for x in (collection, note) if x)
    for kind, rx in KIND_RULES:
        if rx.search(hay):
            return kind
    if re.search(r"\bS\d{1,2}E\d{1,2}\b", title or "", re.I):
        return "series"
    return "movie"


def find_header(ws, required=("movie title", "disc id")):
    for idx, row in enumerate(ws.iter_rows(min_row=1, max_row=15, values_only=True), start=1):
        cells = [str(c).strip().lower() if c is not None else "" for c in row]
        if all(r in cells for r in required):
            return idx, cells
    raise SystemExit(f"Could not find the header row in sheet {ws.title!r} (expected {', '.join(required)}).")


def open_sheet(wb, name):
    if name not in wb.sheetnames:
        raise SystemExit(f"No {name!r} sheet. Sheets: {wb.sheetnames}")
    return wb[name]


def read_hdd(wb):
    ws = open_sheet(wb, "HDD")
    header_row, cells = find_header(ws)
    colmap = {i: HDD_COLUMNS[c] for i, c in enumerate(cells) if c in HDD_COLUMNS}

    items = []
    for row in ws.iter_rows(min_row=header_row + 1, values_only=True):
        rec = {name: row[i] if i < len(row) else None for i, name in colmap.items()}
        title = clean_str(rec.get("title"))
        if not title:
            continue
        note = clean_str(rec.get("note"))
        collection = None
        if note and note.upper().startswith("[PACK]"):
            collection, note = note[6:].strip() or None, None
        size = rec.get("size_bytes")
        item = {
            "title": title,
            "year": clean_year(rec.get("year")),
            "quality": clean_str(rec.get("quality")),
            "container": clean_str(rec.get("container")),
            "remark": clean_remark(rec.get("remark")),
            "size_bytes": int(size) if isinstance(size, (int, float)) else None,
            "audio": clean_str(rec.get("audio")),
            "subtitle": clean_str(rec.get("subtitle")),
            "collection": collection,
            "note": note,
            "drive": clean_str(rec.get("drive")),
            "action_plan": clean_str(rec.get("action_plan")),
            "source_row": rec.get("source_row") if isinstance(rec.get("source_row"), int) else None,
        }
        item["kind"] = guess_kind(collection, note, title)
        items.append(item)
    return items


def read_series(wb):
    """The Series sheet: one row per disc holding part of a season (Disc ID S001, S002 ...)."""
    ws = open_sheet(wb, "Series")
    header_row, cells = find_header(ws)
    col = {c: i for i, c in enumerate(cells) if c}
    get = lambda row, name: row[col[name]] if name in col and col[name] < len(row) else None

    items = []
    for row in ws.iter_rows(min_row=header_row + 1, values_only=True):
        title = clean_str(get(row, "movie title"))
        if not title:
            continue
        season = clean_str(get(row, "season"))
        m = re.search(r"\d+", season or "")
        episodes = get(row, "episode")
        if isinstance(episodes, float) and episodes.is_integer():
            episodes = int(episodes)
        no = get(row, "no")
        items.append({
            "title": title,
            "kind": "series",
            "season": m.group(0) if m else season,
            "episodes": clean_str(episodes),
            "note": clean_str(get(row, "note")),
            "drive": clean_str(get(row, "disc id")),
            "source_row": no if isinstance(no, int) else None,
        })
    return items


# Sheet name -> (reader, items.source value, media type of the drives it refers to)
SHEETS = {
    "hdd": (read_hdd, "HDD", "hdd"),
    "series": (read_series, "Series", "disc"),
}


def import_sheet(wb, sheet, replace=False):
    """Import one sheet. Returns (items imported, IMDb matches kept), or None if skipped."""
    reader, source, media = SHEETS[sheet]
    with db.connect() as conn:
        conn.execute("DELETE FROM settings WHERE key = ?", (f"import_skip_{sheet}",))   # asked for it again
    items = reader(wb)
    if not items:
        return 0, 0
    with db.connect() as conn:
        existing = conn.execute("SELECT COUNT(*) FROM items WHERE source = ?", (source,)).fetchone()[0]
        keep = {}
        if existing:
            if not replace:
                return None
            # Remember matches so a re-import does not lose fetched metadata.
            for r in conn.execute(
                "SELECT title, year, season, imdb_id, meta_status, match_source FROM items "
                "WHERE source = ? AND meta_status != 'pending'", (source,)
            ):
                keep[(db.norm(r["title"]), r["year"])] = (r["imdb_id"], r["meta_status"], r["match_source"])
            conn.execute("DELETE FROM items WHERE source = ?", (source,))

        cols = sorted({k for it in items for k in it}) + ["source", "imdb_id", "meta_status", "match_source"]
        sql = f"INSERT INTO items({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})"
        for it in items:
            db.ensure_drive(conn, it.get("drive"), media)
            imdb_id, status, match_source = keep.get((db.norm(it["title"]), it.get("year")), (None, "pending", None))
            conn.execute(sql, [it.get(c) for c in cols[:-4]] + [source, imdb_id, status, match_source])
    return len(items), len(keep)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("xlsx", help="Path to the Excel catalogue")
    ap.add_argument("--replace", action="store_true", help="Replace items imported earlier from the same sheets")
    ap.add_argument("--only", choices=sorted(SHEETS), action="append",
                    help="Import only this sheet (repeatable). Default: every supported sheet.")
    args = ap.parse_args()
    db.init_db()
    wb = openpyxl.load_workbook(args.xlsx, read_only=True, data_only=True)
    try:
        for sheet in args.only or list(SHEETS):
            name = SHEETS[sheet][1]
            if not args.only:
                with db.connect() as conn:
                    skipped = db.get_setting(conn, f"import_skip_{sheet}")
                if skipped:
                    print(f"{name} sheet: skipped, its entries were deleted in CineVault "
                          f"(use --only {sheet} to import it again).")
                    continue
            result = import_sheet(wb, sheet, args.replace)
            if result is None:
                print(f"{name} sheet: already imported, skipped (use --replace to re-import it).")
            else:
                count, kept = result
                print(f"{name} sheet: imported {count} items." + (f" Kept {kept} IMDb matches." if kept else ""))
    finally:
        wb.close()


if __name__ == "__main__":
    sys.exit(main())
