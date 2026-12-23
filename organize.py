"""Organize: keep franchises together.

Finds titles that belong together (a TMDB franchise such as "The Hunger Games Collection", one of your
collections, the seasons of a series, or titles with the same name and a sequel number) but are spread
over several hard drives, and proposes which ones to move so each group ends up on one drive.

The plan is worked out one group at a time, cheapest first, keeping track of free space: a group goes to
the drive that already holds most of it, if the rest fits there. When it does not fit, unrelated titles
can be moved off that drive first ("make room"). Discs are left alone, a title already on the target is
not moved (other copies of it stay where they are, as backups), and 3D copies form their own groups.
Resolutions are never combined (the user's folders are by resolution): a franchise is planned separately for its
1080p, 720p, 480p and unknown-resolution titles, and only a copy of the same resolution counts as one on the target.
"""
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

import db
import metadata

MIN_FREE_FRACTION = 0.01      # keep 1% of every drive free
# 3D, TrueHD and UltraHD (2160p) copies are kept in their own places: Organize leaves them alone
# (never grouped, moved or moved away to make room). They still count in each drive's used space.
SPECIAL_SQL = ("(UPPER(COALESCE(i.remark,'')) LIKE '3D%' OR UPPER(COALESCE(i.remark,'')) LIKE 'TRUEHD%' "
               "OR COALESCE(i.quality,'') = '2160p')")
MAX_MAKE_ROOM = 40            # at most this many unrelated titles moved off a drive to make room
HIDDEN_SETTING = "organize_hidden"
TARGET_SETTING = "organize_target"     # {group key: drive} the user picked instead of the recommended one

ARTICLES = {"the", "a", "an"}
STOP = {"the", "a", "an", "of", "and", "in", "on", "to", "for", "at", "by", "with", "from", "is", "my",
        "your", "de", "la", "le", "el", "vs", "part", "how", "what", "who", "when", "i", "you", "it"}
SEQUEL_RX = re.compile(r"^(\d{1,2}|ii|iii|iv|v|vi|vii|viii|ix|x|part|chapter|episode|vol|volume)$")


def name_key(title):
    """What a title's name says about its franchise: "Rocky II" -> "rocky", "The Hunger Games
    Catching Fire" -> "hunger games", "Toy Story 2" -> "toy story". None when the name says nothing."""
    words = db.norm(title).split()
    if words and words[0] in ARTICLES:
        words = words[1:]
    if not words:
        return None
    if len(words) == 1 or SEQUEL_RX.match(words[1]):
        return words[0] if len(words[0]) >= 3 and words[0] not in STOP and not words[0].isdigit() else None
    if words[0] in STOP or words[1] in STOP:
        return None
    return f"{words[0]} {words[1]}"


class _Union:
    def __init__(self):
        self.parent = {}

    def find(self, x):
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def res_class(quality):
    """The resolution a title is kept under: 1080p (also 1080i), 720p, 480p, or "unknown"."""
    q = (quality or "").lower()
    if q.startswith("1080"):
        return "1080p"
    return q if q in ("720p", "480p", "576p") else q or "unknown"


RES_LABEL = {"unknown": "resolution unknown"}


def franchise_name(tmdb_name):
    """TMDB's franchise name as a collection: "Harry Potter Collection" -> "Harry Potter", "Comic 8 - Collection" ->
    "Comic 8"."""
    return re.sub(r"[\s\-–—:,]+$", "", re.sub(r"\s+Collection$", "", (tmdb_name or "").strip()))


def _own_name(conn, ids, drive):
    """The collection most of these titles on that drive already have (the user's own name wins over TMDB's)."""
    row = conn.execute(f"SELECT TRIM(collection) AS c, COUNT(*) AS n FROM items WHERE id IN ({','.join('?' * len(ids))}) "
                       "AND drive = ? AND COALESCE(TRIM(collection), '') != '' GROUP BY TRIM(collection) ORDER BY n DESC LIMIT 1",
                       [*ids, drive]).fetchone()
    return row["c"] if row else None


def fill_collection(conn, name, members, drive):
    """A franchise brought together on one drive: its titles there (members) with no collection of their own get the
    franchise's name as collection ("Harry Potter"). Typed collections are kept. Returns how many were filled."""
    name = (name or "").strip()
    ids = [int(i) for i in members or [] if str(i).isdigit()]
    if not name or not ids or not drive:
        return 0
    name = _own_name(conn, ids, drive) or name
    cur = conn.execute(f"UPDATE items SET collection = ?, updated_at = datetime('now') WHERE id IN ({','.join('?' * len(ids))}) "
                       "AND drive = ? AND COALESCE(TRIM(collection), '') = ''", [name, *ids, drive])
    return cur.rowcount


def _hidden(conn):
    try:
        return set(json.loads(db.get_setting(conn, HIDDEN_SETTING) or "[]"))
    except ValueError:
        return set()


def set_hidden(conn, key, hidden):
    keys = _hidden(conn)
    (keys.add if hidden else keys.discard)(key)
    base = key.rsplit("|", 1)[0]
    if not hidden and base != key and base in keys:
        # hidden before groups were split by resolution: the old key hides every resolution; show this one again
        # and keep the others hidden under their own keys
        keys.discard(base)
        keys |= {g["key"] for g in _groups(_load(conn)[0]).values()
                 if g["key"].rsplit("|", 1)[0] == base and g["key"] != key}
    db.set_setting(conn, HIDDEN_SETTING, json.dumps(sorted(keys)))


def _targets(conn):
    try:
        return dict(json.loads(db.get_setting(conn, TARGET_SETTING) or "{}"))
    except (ValueError, TypeError):
        return {}


def set_target(conn, key, drive):
    """The drive a group is to be brought together on (None/empty: back to the recommendation)."""
    chosen = _targets(conn)
    if drive:
        chosen[key] = drive
    else:
        chosen.pop(key, None)
    db.set_setting(conn, TARGET_SETTING, json.dumps(chosen, sort_keys=True))


def _load(conn):
    items = [dict(r) for r in conn.execute(
        "SELECT i.id, i.title, i.year, i.kind, i.drive, COALESCE(i.size_bytes, 0) AS size, i.season, i.episodes, "
        "i.remark, i.quality, i.collection, i.imdb_id, i.action_plan, "
        "t.tmdb_collection_id, t.tmdb_collection, t.tmdb_checked_at "
        "FROM items i JOIN drives d ON d.label = i.drive LEFT JOIN titles t ON t.imdb_id = i.imdb_id "
        f"WHERE d.media = 'hdd' AND NOT {SPECIAL_SQL}")]
    drives = {}
    for r in conn.execute(
            "SELECT d.label, d.capacity_bytes, d.status, COALESCE(SUM(i.size_bytes), 0) AS used "
            "FROM drives d LEFT JOIN items i ON i.drive = d.label WHERE d.media = 'hdd' GROUP BY d.label"):
        cap = r["capacity_bytes"]
        target_ok = bool(cap) and r["status"] == "active"
        free = (cap - r["used"] - cap * MIN_FREE_FRACTION) if cap else 0
        drives[r["label"]] = {"label": r["label"], "capacity": cap, "used": r["used"], "status": r["status"],
                              "free": max(free, 0), "target": target_ok}
    return items, drives


def _groups(items):
    """Group items that belong together. Returns {key: {name, signals, items}} for groups with 2+ titles."""
    uf = _Union()
    series_ids = {}
    for it in items:
        it["cls"] = "series" if db.is_series(it["kind"]) else "film"
        if it["cls"] == "series" and it["imdb_id"]:
            series_ids.setdefault(db.norm(it["title"]), it["imdb_id"])
    links = {}           # link key -> first item id; each item joins the groups its link keys name
    signals = {}         # item id -> set of reasons

    def link(key, it, reason):
        first = links.setdefault(key, it["id"])
        if first != it["id"]:
            uf.union(first, it["id"])
            signals.setdefault(first, set()).add(reason)
            signals.setdefault(it["id"], set()).add(reason)

    buckets = {}
    for it in items:
        uf.find(it["id"])
        if it["cls"] == "film" and it["tmdb_collection_id"]:
            link(("tmdb", it["tmdb_collection_id"]), it, "TMDB franchise")
            # "The Hunger Games Prequel Collection" belongs with "The Hunger Games Collection"
            base = _franchise_base(it["tmdb_collection"])
            if base:
                link(("tmdbname", base), it, "TMDB franchise")
        if it["collection"]:
            link(("col", it["cls"], db.norm(it["collection"])), it, "your collection")
        if it["cls"] == "series":
            link(("series", it["imdb_id"] or series_ids.get(db.norm(it["title"])) or db.norm(it["title"])), it,
                 "same series")
        nk = name_key(it["title"])
        if nk:
            buckets.setdefault((it["cls"], it["kind"], nk), []).append(it)

    # Similar names only count for titles TMDB knows nothing about (no match, or not looked up yet):
    # once TMDB says two films are not one franchise, a shared first word does not make them one.
    for members in buckets.values():
        unknown = [it for it in members if it["cls"] == "series" or not (it["imdb_id"] and it["tmdb_checked_at"])]
        if not unknown:
            continue
        anchors = unknown + [it for it in members if it not in unknown and it["tmdb_collection_id"]]
        # titles that only share their name (remakes: "Brothers" 2009 and 2024) are not a franchise
        if len({_bare(x["title"]) for x in anchors}) < 2:
            continue
        for it in anchors[1:]:
            uf.union(anchors[0]["id"], it["id"])
            signals.setdefault(anchors[0]["id"], set()).add("similar names")
            signals.setdefault(it["id"], set()).add("similar names")

    groups = {}
    for it in items:
        groups.setdefault(uf.find(it["id"]), []).append(it)
    out = {}
    for whole in groups.values():
        by_res = {}
        for it in whole:                 # 720p and 1080p are never combined: each resolution is its own group
            by_res.setdefault(res_class(it["quality"]), []).append(it)
        for res, members in by_res.items():
            if len(_layout(members)) < 2:
                continue
            name, key = _name_and_key(members)
            reasons = set()
            for it in members:
                reasons |= signals.get(it["id"], set())
            key = f"{key}|{res}"
            out[key] = {"key": key, "name": name, "res": RES_LABEL.get(res, res), "signals": sorted(reasons),
                        "items": members, "whole": whole, "kind": "series" if members[0]["cls"] == "series" else "films"}
    return out


FRANCHISE_EXTRA = {"collection", "prequel", "prequels", "sequel", "sequels", "spin", "off", "spinoff", "animated",
                   "anthology", "series", "saga", "trilogy", "films", "movies", "the"}


def _franchise_base(name):
    words = [w for w in db.norm(name or "").split() if w not in FRANCHISE_EXTRA]
    return " ".join(words) or None


def _bare(title):
    words = db.norm(title).split()
    return " ".join(words[1:] if words and words[0] in ARTICLES else words)


ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8", "ix": "9", "x": "10"}
NOISE = {"episode", "the", "a", "an", "of", "and", "007", "part", "chapter"}
PART_RX = re.compile(r"\b(?:disc|disk|cd|dvd|part|pt)\s*(\d+)\b")


def _tokens(title):
    words = [ROMAN.get(w, w) for w in db.norm(title).split()]
    return {w for w in words if w not in NOISE}


def _parts(title):
    return PART_RX.findall(db.norm(title))


def _same_title(a, b):
    """Two entries are one film (in any format: 720p and 1080p, one file or two discs): same IMDb entry,
    or (not both matched) same season and year and much the same name: "Superman" / "Superman The Movie",
    "Superman 3 - Disc 1" / "Superman III", "Indiana Jones and The Lost Ark" / "Raiders of the Lost Ark"."""
    if (a["season"] or "") != (b["season"] or "") or (a["episodes"] or "") != (b["episodes"] or ""):
        return False
    if a["imdb_id"] and b["imdb_id"]:
        return a["imdb_id"] == b["imdb_id"]
    if a["year"] and b["year"] and a["year"] != b["year"]:
        return False
    pa, pb = _parts(a["title"]), _parts(b["title"])
    if pa and pb and pa != pb and a["drive"] != b["drive"]:
        return False                # "Part 1" and "Part 2" on different drives: two films
    ta, tb = (_tokens(PART_RX.sub(" ", db.norm(x["title"]))) for x in (a, b))
    if not ta or not tb:
        return False
    if len(ta & tb) / len(ta | tb) >= 0.6:
        return True
    small, big = sorted((ta, tb), key=len)
    if small <= big and any(not w.isdigit() for w in small):
        return True                 # one name is contained in the other
    shared = {w for w in ta & tb if not w.isdigit()}
    return bool(a["year"] and b["year"]) and len(shared) >= 2


def _name_and_key(members):
    tmdb = [it for it in members if it["tmdb_collection"]]
    cols = [it["collection"] for it in members if it["collection"]]
    if cols:
        # your collection names the group when it covers more of it than any TMDB franchise does
        best_col = max(set(cols), key=cols.count)
        top_tmdb = max((sum(i["tmdb_collection"] == n for i in tmdb) for n in {i["tmdb_collection"] for i in tmdb}),
                       default=0)
        if cols.count(best_col) > top_tmdb:
            return best_col, f"col:{db.norm(best_col)}"
    if tmdb:
        best = max({it["tmdb_collection"] for it in tmdb}, key=lambda n: sum(i["tmdb_collection"] == n for i in tmdb))
        cid = min(it["tmdb_collection_id"] for it in tmdb if it["tmdb_collection"] == best)
        return franchise_name(best), f"tmdb:{cid}"
    cols = [it["collection"] for it in members if it["collection"]]
    if cols:
        best = max(set(cols), key=cols.count)
        return best, f"col:{db.norm(best)}"
    shortest = min(members, key=lambda it: (len(it["title"]), it["title"]))
    if members[0]["cls"] == "series":
        return shortest["title"], f"series:{db.norm(shortest['title'])}"
    return shortest["title"], f"name:{db.norm(shortest['title'])}"


def _layout(members):
    """The titles (units) of a group, each with its copies. Two entries on the same drive are never
    counted as copies of each other."""
    units = []
    for it in sorted(members, key=lambda x: (x["imdb_id"] is None, x["id"])):
        for copies in units:
            # on one drive, only discs/parts of the same copy ("Disc 1", "Disc 2") go together
            same_drive = [c for c in copies if c["drive"] == it["drive"]]
            if same_drive and not (_parts(it["title"]) and all(_parts(c["title"]) and _parts(c["title"]) != _parts(it["title"])
                                                                for c in same_drive)):
                continue
            if any(_same_title(c, it) for c in copies):
                copies.append(it)
                break
        else:
            units.append([it])
    return {i: copies for i, copies in enumerate(units)}


def _cost(units, drive):
    """Bytes to move so that every unit has a copy on drive, and the copy chosen for each missing unit
    (the biggest: usually the best quality)."""
    moves = []
    for copies in units.values():
        if any(c["drive"] == drive for c in copies):
            continue
        by_drive = {}
        for c in copies:            # a copy can be several parts on one drive: they move together
            by_drive.setdefault(c["drive"], []).append(c)
        moves += max(by_drive.values(), key=lambda cs: (sum(c["size"] for c in cs), -min(c["id"] for c in cs)))
    return sum(m["size"] for m in moves), moves


def analyze(conn, kind="all"):
    items, drives = _load(conn)
    hidden = _hidden(conn)
    chosen_targets = _targets(conn)
    groups = _groups(items)
    in_group = {it["id"] for g in groups.values() for it in g["items"]}
    spread = []
    for g in groups.values():
        if kind != "all" and g["kind"] != kind:
            continue
        units = _layout(g["items"])
        holders = {it["drive"] for it in g["items"]}
        if any(all(any(c["drive"] == d for c in copies) for copies in units.values()) for d in holders):
            continue            # one drive already holds every title of the group
        g["units"] = units
        g["initial_cost"] = min(_cost(units, d)[0] for d in holders)
        spread.append(g)

    planned = set()             # items already given a move in this plan
    results, hidden_list = [], []
    for g in sorted(spread, key=lambda g: (g["initial_cost"], g["name"].lower())):
        dist = {}
        for it in g["items"]:
            d = dist.setdefault(it["drive"], {"drive": it["drive"], "titles": 0, "bytes": 0})
            d["titles"] += 1
            d["bytes"] += it["size"]
        out = {"key": g["key"], "name": g["name"], "res": g["res"], "kind": g["kind"], "signals": g["signals"],
               "titles": len(g["units"]), "entries": len(g["items"]),
               "bytes": sum(it["size"] for it in g["items"]),
               "drives": sorted(dist.values(), key=lambda d: (-d["titles"], -d["bytes"], d["drive"])),
               "members": [_brief(it) for it in sorted(g["items"], key=_order)]}
        if g["key"] in hidden or g["key"].rsplit("|", 1)[0] in hidden:     # also groups hidden before the split
            out["hidden"] = True
            hidden_list.append(out)
            continue

        holders = {it["drive"] for it in g["items"]}
        options = []
        for label, d in drives.items():
            if not d["target"]:
                continue
            cost, moves = _cost(g["units"], label)
            options.append((cost, label not in holders, -len(g["units"]) + len(moves), label, moves))
        options.sort(key=lambda o: o[:4])
        # every drive the group could go to, for the card's drive picker (the drives holding some first)
        out["choices"] = sorted(({"drive": o[3], "move_bytes": o[0], "moves": len(o[4]), "free": drives[o[3]]["free"],
                                  "fits": o[0] <= drives[o[3]]["free"], "holds": o[3] in holders} for o in options),
                                key=lambda c: (not c["holds"], c["move_bytes"], c["drive"]))
        pick = chosen_targets.get(g["key"])
        mine = next((o for o in options if o[3] == pick), None)
        if mine:
            out["chosen"] = pick
        fits = next((o for o in options if o[0] <= drives[o[3]]["free"]), None)
        make_room, status, choice = [], "no_room", None
        if mine:
            # the user's drive: moved there whatever it costs; make room on it when it is full
            if mine[0] <= drives[pick]["free"]:
                status, choice = "ok", mine
            else:
                room = _make_room(pick, mine[0] - drives[pick]["free"], items, in_group, planned, drives)
                choice = mine
                if room is not None:
                    status, make_room = "make_room", room
                else:
                    out["short_by"] = mine[0] - drives[pick]["free"]
        elif options and fits is options[0]:
            status, choice = "ok", fits
        elif options:
            # The drive needing the least moved onto it is full: free up room there, unless moving the
            # group to a drive that has room moves less.
            best = options[0]
            room = _make_room(best[3], best[0] - drives[best[3]]["free"], items, in_group, planned, drives)
            room_cost = None if room is None else best[0] + sum(m["size"] for m in room)
            if fits and (room_cost is None or fits[0] <= room_cost):
                status, choice = "ok", fits
            elif room is not None:
                status, choice, make_room = "make_room", best, room
            else:
                choice = best
                out["short_by"] = best[0] - drives[best[3]]["free"]

        if choice:
            cost, _, _, target, moves = choice
            out.update(target=target, move_bytes=cost, status=status,
                       moves=[dict(_brief(m), to=target) for m in sorted(moves, key=_order)],
                       make_room=make_room,
                       target_free=drives[target]["free"])
            if status != "no_room":
                for m in make_room:
                    drives[m["drive"]]["free"] += m["size"]
                    drives[m["to"]]["free"] -= m["size"]
                    planned.add(m["id"])
                for m in moves:
                    drives[target]["free"] -= m["size"]
                    if m["drive"] in drives:
                        drives[m["drive"]]["free"] += m["size"]
                    planned.add(m["id"])
        else:
            out.update(status="no_room", moves=[], make_room=[], move_bytes=0)
        results.append(out)

    ok = [r for r in results if r["status"] != "no_room"]
    return {
        "groups": results,
        "hidden": hidden_list,
        "summary": {
            "groups": len(results), "hidden": len(hidden_list),
            "movable": len(ok),
            "moves": sum(len(r["moves"]) + len(r["make_room"]) for r in ok),
            "move_bytes": sum(r["move_bytes"] + sum(m["size"] for m in r["make_room"]) for r in ok),
            "no_room": len(results) - len(ok),
        },
        "drives": sorted(({"drive": d["label"], "free": d["free"], "capacity": d["capacity"]}
                          for d in drives.values() if d["target"]), key=lambda d: d["drive"]),
        "tmdb": tmdb_status(conn),
    }


def _order(it):
    season = it["season"] or ""
    return (it["year"] or 9999, int(season) if season.isdigit() else 999, season, it["title"].lower(), it["id"])


def _brief(it):
    return {"id": it["id"], "title": it["title"], "year": it["year"], "season": it["season"],
            "episodes": it["episodes"], "drive": it["drive"], "size": it["size"], "quality": it["quality"],
            "remark": it["remark"], "action_plan": it["action_plan"]}


def _make_room(target, needed, items, in_group, planned, drives):
    """Unrelated titles to move off target (biggest first) so that `needed` bytes fit; each goes to the
    drive with the most free space that takes it. None when that is not possible."""
    free = {k: d["free"] for k, d in drives.items()}
    pool = sorted((it for it in items if it["drive"] == target and it["id"] not in in_group
                   and it["id"] not in planned and it["size"] > 0), key=lambda it: it["size"])
    out, got = [], 0

    def dest_for(it):
        return max((k for k, d in drives.items() if d["target"] and k != target and free[k] >= it["size"]),
                   key=lambda k: free[k], default=None)

    while got < needed and pool:
        if len(out) >= MAX_MAKE_ROOM:
            return None
        # the smallest title that frees enough on its own, else the biggest one and go on
        rest = needed - got
        pick = next((it for it in pool if it["size"] >= rest and dest_for(it)), None)
        if pick is None:
            pick = next((it for it in reversed(pool) if dest_for(it)), None)
            if pick is None:
                return None
        pool.remove(pick)
        dest = dest_for(pick)
        free[dest] -= pick["size"]
        out.append(dict(_brief(pick), to=dest))
        got += pick["size"]
    return out if got >= needed else None



# ---------------------------------------------------------------- Extra tools → Update Collection

_coll_undo = {}
_coll_lock = threading.Lock()


def auto_collections(conn):
    """Once every title of a film franchise (in one resolution) is on one drive, its titles there with no collection
    get the franchise's name: TMDB's franchise or a collection some of them already have (a group only of similar
    names is left to Update Collection). Typed collections are kept. Returns [(name, drive, count)]."""
    done = []
    for e in collection_plan(conn, details=False)["groups"]:
        if not e["likely"]:
            continue
        ids = [m["id"] for m in e["members"]]
        cur = conn.execute(f"UPDATE items SET collection = ?, updated_at = datetime('now') WHERE id IN ({','.join('?' * len(ids))}) "
                           "AND drive = ? AND COALESCE(TRIM(collection), '') = ''", [e["name"], *ids, e["drive"]])
        if cur.rowcount:
            done.append((e["name"], e["drive"], cur.rowcount))
    conn.commit()
    return done


def auto_collections_quietly():
    """auto_collections in its own connection, never raising (called after scans, moves and the TMDB look-up)."""
    try:
        with db.connect() as conn:
            done = auto_collections(conn)
        for name, drive, n in done:
            print(f"Collection set: {name} on {drive} ({n} title{'s' if n > 1 else ''})")
        return done
    except Exception as e:
        print(f"Setting collections skipped: {e}")
        return []


def collection_plan(conn, details=True):
    """Film franchises (grouped as Organize groups them, one resolution at a time) with all of their titles (two or
    more) together on one drive, where some of those titles have no collection yet. One entry per franchise and drive.
    A franchise still spread over drives is left for Organize to bring together first."""
    items, _ = _load(conn)
    out = []
    for g in _groups(items).values():
        if g["kind"] != "films":
            continue
        units = _layout(g["items"])
        per_drive = {}
        for uid, copies in units.items():
            for c in copies:
                per_drive.setdefault(c["drive"], {}).setdefault(uid, []).append(c)
        for drive, by_unit in per_drive.items():
            if len(by_unit) < 2 or len(by_unit) < len(units):
                continue     # only once every title of the franchise (in this resolution) is on this drive
            members = sorted((c for cs in by_unit.values() for c in cs), key=_order)
            todo = [c for c in members if not (c["collection"] or "").strip()]
            if not todo:
                continue
            sure = bool({"TMDB franchise", "your collection"} & set(g["signals"]))
            have = [c["collection"].strip() for c in members if (c["collection"] or "").strip()]
            own = max(set(have), key=have.count) if have else None     # a name already in use there wins
            cid = int(g["key"].split("|")[0][5:]) if g["key"].startswith("tmdb:") else None
            name = own or g["name"]
            here = {c["id"] for c in members}
            out.append({"key": f"{g['key']}@{drive}", "name": name, "own": bool(own), "cid": cid, "res": g["res"], "drive": drive,
                        "titles": len(by_unit), "of": len(units), "signals": g["signals"], "likely": sure,
                        "fill": len(todo),
                        "members": [dict(_brief(c), collection=(c["collection"] or "").strip() or None) for c in members],
                        "elsewhere": _elsewhere(conn, g, cid, here) if details else []})
    out.sort(key=lambda e: (e["name"].lower(), e["res"], e["drive"]))
    return {"groups": out, "tmdb": tmdb_status(conn) if details else None}


def _elsewhere(conn, g, cid, here):
    """The franchise's other copies, wherever they are: other drives, other resolutions, and the 3D, TrueHD and UHD
    versions Organize leaves out (same IMDb id, same title and year, or the same TMDB franchise). For Update Collection,
    which can give them the collection too when the user ticks them."""
    whole = g.get("whole") or g["items"]
    ids = {it["id"] for it in whole} - here
    imdb = {it["imdb_id"] for it in whole if it["imdb_id"]}
    named = {(db.norm(it["title"]), str(it["year"] or "")[:4]) for it in whole}
    q = ("SELECT i.id, i.title, i.year, i.drive, i.quality, i.remark, i.collection, i.imdb_id FROM items i "
         "LEFT JOIN titles t ON t.imdb_id = i.imdb_id WHERE i.kind NOT IN ('series', 'anime') AND (")
    args, ors = [], []
    if ids:
        ors.append(f"i.id IN ({','.join('?' * len(ids))})")
        args += list(ids)
    if imdb:
        ors.append(f"i.imdb_id IN ({','.join('?' * len(imdb))})")
        args += list(imdb)
    if cid:
        ors.append("t.tmdb_collection_id = ?")
        args.append(cid)
    rows = [dict(r) for r in conn.execute(q + " OR ".join(ors) + ")", args)] if ors else []
    if named:                    # copies not matched to IMDb yet, by title and year
        for r in conn.execute("SELECT id, title, year, drive, quality, remark, collection, imdb_id FROM items "
                              "WHERE COALESCE(imdb_id, '') = '' AND kind NOT IN ('series', 'anime')"):
            if (db.norm(r["title"]), str(r["year"] or "")[:4]) in named:
                rows.append(dict(r))
    out, seen = [], set(here)
    for r in sorted(rows, key=lambda r: (str(r["year"] or ""), r["title"] or "", r["drive"] or "")):
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        out.append({"id": r["id"], "title": r["title"], "year": r["year"], "drive": r["drive"], "quality": r["quality"],
                    "remark": r["remark"], "collection": (r["collection"] or "").strip() or None})
    return out


def collection_apply(conn, groups):
    """[{name, drive, ids, extra}]: ids (the franchise's titles on that drive) get the name where they have no collection;
    extra (copies elsewhere the user ticked) get it whatever they had. Returns (count, undo token)."""
    import uuid
    done = []                    # (id, collection before)
    for grp in groups:
        name = (grp.get("name") or "").strip()[:120]
        ids = [int(i) for i in grp.get("ids") or [] if str(i).isdigit()]
        extra = [int(i) for i in grp.get("extra") or [] if str(i).isdigit()]
        if not name:
            continue
        batch = []
        if ids:
            marks = ",".join("?" * len(ids))
            rows = conn.execute(f"SELECT id, collection FROM items WHERE id IN ({marks}) AND drive = ? "
                                "AND COALESCE(TRIM(collection), '') = ''", [*ids, grp.get("drive")]).fetchall()
            batch += [(r["id"], r["collection"]) for r in rows]
        if extra:
            marks = ",".join("?" * len(extra))
            rows = conn.execute(f"SELECT id, collection FROM items WHERE id IN ({marks}) "
                                "AND COALESCE(TRIM(collection), '') != ?", [*extra, name]).fetchall()
            batch += [(r["id"], r["collection"]) for r in rows if r["id"] not in {d[0] for d in batch + done}]
        for i, _ in batch:
            conn.execute("UPDATE items SET collection = ?, updated_at = datetime('now') WHERE id = ? "
                         "AND COALESCE(TRIM(collection), '') != ?", (name, i, name))
        done += batch
    conn.commit()
    token = None
    if done:
        token = uuid.uuid4().hex
        with _coll_lock:
            _coll_undo[token] = {"before": done, "at": time.time()}
            for t in sorted(_coll_undo, key=lambda t: _coll_undo[t]["at"])[:-20]:
                _coll_undo.pop(t, None)
    return len(done), token


def collection_undo(conn, token):
    """Put back the collections a collection_apply changed (empty ones, or the names extra copies had)."""
    with _coll_lock:
        batch = _coll_undo.pop(token or "", None)
    if not batch:
        raise ValueError("This change can no longer be undone (the server restarted, or it was undone already).")
    for i, before in batch["before"]:
        conn.execute("UPDATE items SET collection = ?, updated_at = datetime('now') WHERE id = ?", (before, i))
    conn.commit()
    return len(batch["before"])


# ---------------------------------------------------------------- Update Collection → Missing films

_missing_cache = {}           # TMDB collection id -> (time, TMDB answer); kept 12 hours
MISSING_CACHE_SECONDS = 12 * 3600
_imdb_of_tmdb = {}            # TMDB film id -> IMDb id (or None), as TMDB's external_ids gave it


def franchise_list(conn):
    """Every TMDB franchise with a film in the catalogue: [{cid, name, owned}] (owned = films of it you have)."""
    rows = conn.execute(
        "SELECT t.tmdb_collection_id AS cid, t.tmdb_collection AS name, COUNT(DISTINCT t.imdb_id) AS owned "
        "FROM titles t JOIN items i ON i.imdb_id = t.imdb_id WHERE t.tmdb_collection_id IS NOT NULL "
        "GROUP BY t.tmdb_collection_id ORDER BY t.tmdb_collection COLLATE NOCASE").fetchall()
    return [{"cid": r["cid"], "name": re.sub(r"\s+Collection$", "", r["name"] or ""), "owned": r["owned"]} for r in rows]


def _tmdb_collection(key, cid):
    hit = _missing_cache.get(cid)
    if hit and time.time() - hit[0] < MISSING_CACHE_SECONDS:
        return hit[1]
    data = metadata._tmdb_get(key, f"/collection/{int(cid)}")
    if data:
        _missing_cache[cid] = (time.time(), data)
    return data


def missing_in_franchise(conn, cid):
    """The films of a TMDB franchise and which of them the catalogue has (any drive, any version): owned films are
    found by title and year (IMDb's, the original title, or the catalogued one), else by IMDb ID (one TMDB request
    for each film not found by name). {cid, name, parts: [{tmdb_id, title, year, date, released, owned, item_id,
    imdb_id, poster}], missing} or {error}. Films not released yet are left out unless you have them."""
    key = metadata.tmdb_key(conn)
    if not key:
        return {"error": "Set a TMDB key in Settings first."}
    data = _tmdb_collection(key, cid)
    if not data or not data.get("parts"):
        return {"error": "TMDB did not answer for this franchise. Try again later."}
    own = [dict(r) for r in conn.execute(
        "SELECT i.id, i.title, i.year, i.imdb_id, t.title AS imdb_title, t.year AS imdb_year, t.original_title "
        "FROM items i LEFT JOIN titles t ON t.imdb_id = i.imdb_id "
        "WHERE t.tmdb_collection_id = ? OR i.imdb_id IN (SELECT imdb_id FROM titles WHERE tmdb_collection_id = ?)",
        (cid, cid))]

    def by_name(title, original, year):
        names = {db.norm(n) for n in (title, original) if n}
        for o in own:
            onames = {db.norm(n) for n in (o["title"], o["imdb_title"], o["original_title"]) if n}
            years = {str(y)[:4] for y in (o["year"], o["imdb_year"]) if y}
            if names & onames and (not year or not years or any(abs(int(year) - int(y)) <= 1 for y in years if y.isdigit())):
                return o
        return None

    today = time.strftime("%Y-%m-%d")
    parts = []
    for p in data["parts"]:
        date = p.get("release_date") or ""
        year = date[:4] or None
        o = by_name(p.get("title"), p.get("original_title"), year)
        if not o and not (date and date <= today):
            continue     # not released yet (or no date): left out, as the user wants
        imdb_id = o["imdb_id"] if o else None
        if not o:
            if p["id"] not in _imdb_of_tmdb:
                ext = metadata._tmdb_get(key, f"/movie/{p['id']}/external_ids")
                if ext:          # {} when TMDB did not answer: ask again next time
                    _imdb_of_tmdb[p["id"]] = ext.get("imdb_id") or None
            imdb_id = _imdb_of_tmdb.get(p["id"])
            if imdb_id:
                r = conn.execute("SELECT id, title FROM items WHERE imdb_id = ? LIMIT 1", (imdb_id,)).fetchone()
                o = dict(r) if r else None
        if not o and year:   # a copy not matched to IMDb yet, by its catalogued title and year
            names = list({db.norm(n) for n in (p.get("title"), p.get("original_title")) if n})
            r = conn.execute(
                f"SELECT id, title FROM items WHERE norm(title) IN ({','.join('?' * len(names))}) "
                "AND CAST(substr(year, 1, 4) AS INTEGER) BETWEEN ? AND ? LIMIT 1",
                (*names, int(year) - 1, int(year) + 1)).fetchone()
            o = dict(r) if r else None
        parts.append({"tmdb_id": p["id"], "title": p.get("title"), "original_title": p.get("original_title"), "year": year, "date": date or None,
                      "released": bool(date) and date <= today, "owned": bool(o), "item_id": o["id"] if o else None,
                      "imdb_id": imdb_id, "poster": metadata.TMDB_IMG.format(p["poster_path"]) if p.get("poster_path") else None})
    parts.sort(key=lambda x: (x["date"] or "9999", x["title"] or ""))
    name = re.sub(r"\s+Collection$", "", data.get("name") or "")
    return {"cid": cid, "name": name, "parts": parts,
            "missing": sum(1 for x in parts if not x["owned"])}

# ---------------------------------------------------------------- TMDB franchise look-up

class TmdbCollections:
    """Background job: asks TMDB which franchise each matched film belongs to (one request per film,
    by IMDb ID; TMDB requests do not count against the OMDb quota)."""

    WORKERS = 6

    def __init__(self):
        self.lock = threading.Lock()
        self.state = {"running": False, "done": 0, "total": 0, "found": 0, "message": ""}
        self.stop_flag = threading.Event()

    def status(self):
        with self.lock:
            return dict(self.state)

    def start(self):
        with self.lock:
            if self.state["running"]:
                return False
            self.stop_flag.clear()
            self.state = {"running": True, "done": 0, "total": 0, "found": 0, "message": "Starting…"}
        threading.Thread(target=self._run, daemon=True).start()
        return True

    def stop(self):
        self.stop_flag.set()

    def _set(self, **kw):
        with self.lock:
            self.state.update(kw)

    def _run(self):
        try:
            with db.connect() as conn:
                key = metadata.tmdb_key(conn)
                todo = [r["imdb_id"] for r in conn.execute(
                    "SELECT DISTINCT t.imdb_id FROM titles t JOIN items i ON i.imdb_id = t.imdb_id "
                    "WHERE t.type = 'movie' AND t.tmdb_checked_at IS NULL")]
            if not key:
                self._set(running=False, message="Set a TMDB key in Settings first.")
                return
            self._set(total=len(todo), message="Asking TMDB…")
            local = threading.local()

            def ask(imdb_id):
                s = getattr(local, "s", None) or requests.Session()
                local.s = s
                headers, params = {"Accept": "application/json"}, {}
                if key.count(".") == 2:
                    headers["Authorization"] = f"Bearer {key}"
                else:
                    params["api_key"] = key
                for attempt in range(3):
                    try:
                        r = s.get(f"{metadata.TMDB_API}/movie/{imdb_id}", params=params, headers=headers,
                                  timeout=metadata.TIMEOUT)
                    except requests.RequestException:
                        time.sleep(1 + attempt)
                        continue
                    if r.status_code == 429:
                        time.sleep(2 + attempt * 2)
                        continue
                    if r.status_code == 401:
                        return imdb_id, "bad_key", None
                    if r.status_code == 404:
                        return imdb_id, "ok", None
                    if r.ok:
                        c = (r.json() or {}).get("belongs_to_collection") or None
                        return imdb_id, "ok", c
                    return imdb_id, "error", None
                return imdb_id, "error", None

            done = found = 0
            with db.connect() as conn, ThreadPoolExecutor(self.WORKERS) as pool:
                futures = [pool.submit(ask, i) for i in todo]
                for f in as_completed(futures):
                    if self.stop_flag.is_set():
                        for x in futures:
                            x.cancel()
                        break
                    imdb_id, result, coll = f.result()
                    if result == "bad_key":
                        for x in futures:
                            x.cancel()
                        conn.commit()
                        self._set(running=False, message="TMDB refused the key. Check it in Settings.")
                        return
                    if result == "ok":
                        conn.execute(
                            "UPDATE titles SET tmdb_collection_id = ?, tmdb_collection = ?, "
                            "tmdb_checked_at = datetime('now') WHERE imdb_id = ?",
                            (coll and coll.get("id"), coll and coll.get("name"), imdb_id))
                        found += bool(coll)
                    done += 1
                    if done % 25 == 0:
                        conn.commit()
                        self._set(done=done, found=found)
                conn.commit()
            stopped = self.stop_flag.is_set()
            auto_collections_quietly()          # franchises now known may already be together on one drive
            self._set(running=False, done=done, found=found,
                      message=("Stopped. " if stopped else "Done. ") + f"{found} of {done} films belong to a franchise.")
        except Exception as e:      # keep the job from dying silently
            self._set(running=False, message=f"Stopped by an error: {e}")


COLLECTIONS = TmdbCollections()


def tmdb_status(conn):
    r = conn.execute(
        "SELECT COUNT(DISTINCT t.imdb_id) AS films, "
        "COUNT(DISTINCT CASE WHEN t.tmdb_checked_at IS NOT NULL THEN t.imdb_id END) AS checked "
        "FROM titles t JOIN items i ON i.imdb_id = t.imdb_id WHERE t.type = 'movie'").fetchone()
    return dict(COLLECTIONS.status(), films=r["films"], checked=r["checked"],
                key_set=bool(metadata.tmdb_key(conn)))
