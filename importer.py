"""Import the HDD sheet of the Excel catalogue into the CineVault database.

Usage:
    python importer.py "DivX Movies.xlsx"            # first import
    python importer.py "DivX Movies.xlsx" --replace  # re-import, keeping fetched IMDb matches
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


def find_header(ws):
    for idx, row in enumerate(ws.iter_rows(min_row=1, max_row=15, values_only=True), start=1):
        cells = [str(c).strip().lower() if c is not None else "" for c in row]
        if "movie title" in cells and "disc id" in cells:
            return idx, cells
    raise SystemExit("Could not find the header row (expected 'Movie Title' and 'Disc ID').")


def read_hdd(path):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    if "HDD" not in wb.sheetnames:
        raise SystemExit(f"No 'HDD' sheet in {path}. Sheets: {wb.sheetnames}")
    ws = wb["HDD"]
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
            "remark": clean_str(rec.get("remark")),
            "size_bytes": int(size) if isinstance(size, (int, float)) else None,
            "audio": clean_str(rec.get("audio")),
            "subtitle": clean_str(rec.get("subtitle")),
            "collection": collection,
            "note": note,
            "drive": clean_str(rec.get("drive")),
            "action_plan": clean_str(rec.get("action_plan")),
            "source": "HDD",
            "source_row": rec.get("source_row") if isinstance(rec.get("source_row"), int) else None,
        }
        item["kind"] = guess_kind(collection, note, title)
        items.append(item)
    wb.close()
    return items


def import_hdd(path, replace=False):
    db.init_db()
    items = read_hdd(path)
    with db.connect() as conn:
        existing = conn.execute("SELECT COUNT(*) FROM items WHERE source = 'HDD'").fetchone()[0]
        keep = {}
        if existing:
            if not replace:
                raise SystemExit(
                    f"The database already holds {existing} HDD items. "
                    "Run again with --replace to re-import (IMDb matches are kept)."
                )
            # Remember matches so a re-import does not lose fetched metadata.
            for r in conn.execute(
                "SELECT title, year, imdb_id, meta_status FROM items "
                "WHERE source = 'HDD' AND meta_status != 'pending'"
            ):
                keep[(db.norm(r["title"]), r["year"])] = (r["imdb_id"], r["meta_status"])
            conn.execute("DELETE FROM items WHERE source = 'HDD'")

        cols = list(items[0].keys()) + ["imdb_id", "meta_status"]
        sql = f"INSERT INTO items({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})"
        for it in items:
            db.ensure_drive(conn, it["drive"])
            imdb_id, status = keep.get((db.norm(it["title"]), it["year"]), (None, "pending"))
            conn.execute(sql, [it[c] for c in cols[:-2]] + [imdb_id, status])
    return len(items), len(keep)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("xlsx", help="Path to the Excel catalogue")
    ap.add_argument("--replace", action="store_true", help="Replace previously imported HDD items")
    args = ap.parse_args()
    count, kept = import_hdd(args.xlsx, args.replace)
    print(f"Imported {count} items from the HDD sheet." + (f" Kept {kept} IMDb matches." if kept else ""))


if __name__ == "__main__":
    sys.exit(main())
