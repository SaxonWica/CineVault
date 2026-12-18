"""Wish list: films to look for, added from Update Collection → Missing films (TMDB franchise films you do not have).

A wish is fulfilled once the catalogue has the film, in any version on any drive: the same IMDb id, or the same
title (TMDB's or the original) with a year at most one off, or a catalogued title that ends with the wished title in
the same year ("The Divergent Series - Insurgent" for "Insurgent"). `prune` removes fulfilled wishes; it runs after
a scan import, after a movie info fetch and whenever the wish list is listed.

Each wish carries `place`: the drive to put the film on so its franchise stays together (placement).
"""
import os

import db
import drivetag

FIELDS = ("tmdb_id", "imdb_id", "title", "original_title", "year", "poster", "franchise")


def listing(conn):
    out = [dict(r) for r in conn.execute("SELECT * FROM wishlist ORDER BY added_at DESC, id DESC")]
    places = {}
    for w in out:
        f = (w.get("franchise") or "").strip()
        if f and f not in places:
            places[f] = placement(conn, f)
        w["place"] = places.get(f)
    return out


def placement(conn, franchise):
    """Where a missing film of this franchise should go so the franchise stays together: the active hard drive with
    the most of its films (regular versions first: 3D, TrueHD and UHD copies live in their own places, as in
    Organize), the resolution most of them have there and the folder holding most of those, and its free space.
    {drive, films, total, res, folder, free, others: [{drive, films}]} or None when none of its films is on a drive."""
    import organize
    base = franchise[:-len(" Collection")] if franchise.lower().endswith(" collection") else franchise
    names = (base, base + " Collection")       # Missing films names a franchise without TMDB's " Collection"
    rows = conn.execute(
        f"SELECT i.drive, i.quality, i.scan_path, COALESCE(i.imdb_id, lower(i.title) || '|' || COALESCE(i.year, '')) AS film, "
        f"{organize.SPECIAL_SQL} AS special, d.status, d.capacity_bytes FROM items i "
        "LEFT JOIN titles t ON t.imdb_id = i.imdb_id JOIN drives d ON d.label = i.drive "
        f"WHERE d.media = 'hdd' AND COALESCE(i.kind, '') NOT IN {db.SERIES_SQL} "
        "AND (t.tmdb_collection IN (?, ?) OR i.collection IN (?, ?))", names * 2).fetchall()
    regular = [r for r in rows if not r["special"]]
    rows = regular or rows
    if not rows:
        return None
    films = {}
    for r in rows:
        films.setdefault(r["drive"], set()).add(r["film"])
    active = [d for d in films if any(r["status"] == "active" for r in rows if r["drive"] == d)]
    if not active:
        return None
    free = {}
    for d in active:
        cap = next(r["capacity_bytes"] for r in rows if r["drive"] == d)
        used = conn.execute("SELECT COALESCE(SUM(size_bytes), 0) FROM items WHERE drive = ?", (d,)).fetchone()[0]
        free[d] = int(cap - used - cap * organize.MIN_FREE_FRACTION) if cap else None
    best = max(active, key=lambda d: (len(films[d]), free[d] or 0))
    here = [r for r in rows if r["drive"] == best]
    res = {}
    for r in here:
        k = organize.res_class(r["quality"])
        res[k] = res.get(k, 0) + 1
    top = max(sorted(res), key=lambda k: res[k])
    folders = {}
    for r in here:
        rel = drivetag.rel_to_root(r["scan_path"] or "").strip("\\/")
        if rel and organize.res_class(r["quality"]) == top:
            f = os.path.dirname(rel)
            folders[f] = folders.get(f, 0) + 1
    folder = max(sorted(folders), key=lambda f: folders[f]) if folders else None
    return {"drive": best, "films": len(films[best]), "total": len(set().union(*films.values())),
            "res": None if top == "unknown" else top, "folder": folder, "free": free[best],
            "others": sorted(({"drive": d, "films": len(f)} for d, f in films.items() if d != best),
                             key=lambda x: (-x["films"], x["drive"]))}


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
