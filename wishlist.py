"""Wish list: films to look for, added from Update Collection → Missing films (TMDB franchise films you do not have).

A wish is fulfilled once the catalogue has the film, in any version on any drive: the same IMDb id, or the same
title (TMDB's or the original) with a year at most one off, or a catalogued title that ends with the wished title in
the same year ("The Divergent Series - Insurgent" for "Insurgent"). `prune` removes fulfilled wishes; it runs after
a scan import, after a movie info fetch and whenever the wish list is listed.
"""
import db

FIELDS = ("tmdb_id", "imdb_id", "title", "original_title", "year", "poster", "franchise")


def listing(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM wishlist ORDER BY added_at DESC, id DESC")]


def add(conn, wish):
    """Add a film ({tmdb_id, imdb_id, title, original_title, year, poster, franchise}); one entry per TMDB film."""
    w = {k: wish.get(k) for k in FIELDS}
    if not (w["title"] or "").strip():
        raise ValueError("A wish needs a title.")
    w["title"] = w["title"].strip()[:300]
    w["year"] = str(w["year"])[:4] if w["year"] else None
    w["tmdb_id"] = int(w["tmdb_id"]) if str(w["tmdb_id"] or "").isdigit() else None
    if w["tmdb_id"]:
        row = conn.execute("SELECT id FROM wishlist WHERE tmdb_id = ?", (w["tmdb_id"],)).fetchone()
        if row:
            return row["id"]
    cur = conn.execute(f"INSERT INTO wishlist({', '.join(FIELDS)}, added_at) VALUES({', '.join('?' * len(FIELDS))}, datetime('now'))",
                       [w[k] for k in FIELDS])
    conn.commit()
    return cur.lastrowid


def remove(conn, wish_id):
    n = conn.execute("DELETE FROM wishlist WHERE id = ?", (wish_id,)).rowcount
    conn.commit()
    return n


def _found(conn, w):
    """The catalogued item that fulfils this wish, or None."""
    if w["imdb_id"]:
        r = conn.execute("SELECT id, title, drive FROM items WHERE imdb_id = ? LIMIT 1", (w["imdb_id"],)).fetchone()
        if r:
            return dict(r)
    names = {db.norm(n) for n in (w["title"], w["original_title"]) if n}
    names.discard("")
    if not names:
        return None
    year = int(w["year"]) if str(w["year"] or "").isdigit() else None
    rows = conn.execute("SELECT i.id, i.title, i.drive, i.year, t.title AS imdb_title, t.original_title FROM items i "
                        "LEFT JOIN titles t ON t.imdb_id = i.imdb_id WHERE i.kind NOT IN ('series', 'anime')"
                        + (" AND CAST(substr(i.year, 1, 4) AS INTEGER) BETWEEN ? AND ?" if year else ""),
                        (year - 1, year + 1) if year else ()).fetchall()
    for r in rows:
        have = {db.norm(n) for n in (r["title"], r["imdb_title"], r["original_title"]) if n}
        if names & have:
            return dict(r)
        exact = year and str(r["year"] or "")[:4] == str(year)
        if exact and any(h.endswith(" " + n) for h in have for n in names if len(n) >= 4):
            return dict(r)
    return None


def prune(conn):
    """Remove the wishes the catalogue now has. Returns [{title, year, drive}] of those removed."""
    done = []
    for w in listing(conn):
        it = _found(conn, w)
        if it:
            conn.execute("DELETE FROM wishlist WHERE id = ?", (w["id"],))
            done.append({"title": w["title"], "year": w["year"], "drive": it.get("drive")})
    if done:
        conn.commit()
    return done
