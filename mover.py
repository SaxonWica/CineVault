"""Organize → Move files: copy a title's folder (or video file) to another drive, check the copy, delete the original.

One title at a time in a background job. Every file is copied in 8 MB pieces; the pieces the spot check uses
(spot_pieces: a whole file up to about 0.8 GB, else its first and last pieces and 100 spread evenly) are hashed
(BLAKE2b) as they are read from the original, so the original is read once; after the copy those pieces are read
back from it and must give the same hashes, and the size must match. Only
when every file of the title checks out is the catalogue moved to the new drive (with the exact new path) and the
original deleted for good.

Safety: both drives must be connected; the title's folder must not be a disk root and must hold no other catalogued
title that is not moving along with it (the seasons of one series folder move together); nothing may be at the
target yet, except an unfinished move of the same title, which carries on (files being written are "*.cvpart", a
folder being filled has ".cvmove.json"); the target disk keeps 1% free. A share of this computer is followed to its
local folder, so the copy runs disk to disk. A title goes into the folder where its Organize group's titles
already are on the target drive (target_folder), else to the same place as on its old drive. Stop (or a restart) leaves the unfinished copy to be resumed, and the
original untouched.
"""
import contextvars
import hashlib
import json
import os
import shutil
import threading
import time

import db
import drivetag
import filedelete

CHUNK = 8 * 1024 * 1024
MARKER = ".cvmove.json"
PART = ".cvpart"


SPOT_PIECES = 100          # a file larger than this many pieces (about 0.8 GB) is spot-checked, a smaller one in full


def spot_pieces(size):
    """The CHUNK-sized pieces of a file of this size that the check compares: all of a small file; of a large one
    the first and last two and 100 spread evenly between (about 0.8 GB, whatever the size)."""
    n = -(-size // CHUNK)
    if n <= SPOT_PIECES + 4:
        return set(range(n))
    return {0, 1, n - 2, n - 1} | {round(k * (n - 1) / (SPOT_PIECES - 1)) for k in range(SPOT_PIECES)}


class Stopped(Exception):
    pass


def _norm(p):
    return os.path.normcase(os.path.abspath(p)).rstrip("\\/")


def _escape_like(s):
    return s.replace("!", "!!").replace("%", "!%").replace("_", "!_")


def _sidecars(path):
    """A loose video's own files next to it: "Film.srt", "Film.en.srt", "Film.nfo" (name + "."), not "Film 2.mkv"."""
    folder, name = os.path.split(path)
    stem = os.path.splitext(name)[0].lower() + "."
    try:
        return sorted(os.path.join(folder, f) for f in os.listdir(folder)
                      if f.lower().startswith(stem) and f != name and os.path.isfile(os.path.join(folder, f))
                      and not f.lower().endswith(PART))
    except OSError:
        return []


def _marker(dst, is_dir):
    """The note an unfinished move leaves: inside the new folder, or next to the new video file."""
    return os.path.join(dst, MARKER) if is_dir else dst + MARKER


def _rmtree(path):
    def writable(func, p, _exc):
        os.chmod(p, 0o666)                           # read-only files would stop the delete
        func(p)
    shutil.rmtree(path, onexc=writable)


def _files_of(src):
    """[(source file, path relative to the title's folder or file's folder)] to copy, and their total size."""
    out = []
    if os.path.isdir(src):
        for root, dirs, files in os.walk(src):
            dirs.sort()
            for f in sorted(files):
                full = os.path.join(root, f)
                out.append((full, os.path.relpath(full, src)))
    else:
        out = [(p, os.path.basename(p)) for p in [src] + _sidecars(src)]
    total = 0
    for full, _ in out:
        total += os.path.getsize(full)
    return out, total


def target_folder(conn, item_id, to, members):
    """Where on drive `to` the item's group already lives: the folder (path below the disk root, "" for the root)
    holding most of the group's titles there, e.g. "1080p\\[PACK] Ghostbusters" for Ghostbusters II when Ghostbusters
    is in it. None when none of them is on that drive yet."""
    ids = [int(m) for m in members or () if int(m) != item_id]
    if not ids:
        return None
    rows = conn.execute(f"SELECT scan_path FROM items WHERE drive = ? AND scan_path IS NOT NULL AND scan_path != '' "
                        f"AND id IN ({','.join('?' * len(ids))})", [to, *ids]).fetchall()
    count = {}
    for r in rows:
        rel = drivetag.rel_to_root(r["scan_path"]).strip("\\/")
        if rel:
            folder = os.path.dirname(rel)
            key = folder.lower()
            n, _ = count.get(key, (0, folder))
            count[key] = (n + 1, folder)
    if not count:
        return None
    return max(sorted(count.items()), key=lambda kv: kv[1][0])[1][1]


def plan(conn, item_id, to, moving=(), members=()):
    """What moving item_id to drive `to` would do, or {'error': ...}. Nothing changes.
    moving: ids moving to the same drive too (seasons sharing one series folder may then go together).
    members: the item's Organize group; the title goes into the folder where the group's titles already are on the
    target drive (target_folder), else to the same place as on its old drive."""
    it = conn.execute("SELECT i.id, i.title, i.year, i.season, i.drive, i.scan_path, d.disk_id, d.last_root "
                      "FROM items i LEFT JOIN drives d ON d.label = i.drive WHERE i.id = ?", (item_id,)).fetchone()
    if not it:
        return {"error": "This title is not in the catalogue any more."}
    name = it["title"] + (f" (season {it['season']})" if it["season"] else "")
    if it["drive"] == to:
        return {"error": f"{name} is already on {to}."}
    target = conn.execute("SELECT label, disk_id, last_root, media FROM drives WHERE label = ?", (to,)).fetchone()
    if not target:
        return {"error": f"Drive {to} is not in the catalogue."}
    where = drivetag.locate(it["scan_path"], it["drive"], it["disk_id"], it["last_root"])
    if where.get("error") or not where.get("exists"):
        return {"error": f"{name}: {where.get('error') or 'its folder was not found'}"}
    rel = drivetag.rel_to_root(it["scan_path"]).strip("\\/")
    if not rel:
        return {"error": f"{name} is recorded as a whole disk, which is never moved."}
    root_to, _ = drivetag.root_now(to, target["disk_id"], target["last_root"])
    if not root_to:
        return {"error": f"Drive {to} is not connected."}
    # Other catalogued titles in (or as) this folder: they must be moving to the same drive in this job.
    prefix = it["scan_path"].rstrip("\\/")
    others = conn.execute(
        "SELECT id, title, season, scan_path FROM items WHERE id != ? AND drive = ? AND (scan_path = ? OR scan_path LIKE ? ESCAPE '!')",
        (it["id"], it["drive"], it["scan_path"], _escape_like(prefix) + "\\%")).fetchall()
    stay = [o for o in others if o["id"] not in moving]
    if stay:
        return {"error": f"{name}: its folder also holds {len(stay)} other catalogued title(s) that are not being moved "
                         f"({', '.join(o['title'] + (f' season {o['season']}' if o['season'] else '') for o in stay[:3])})."}
    src_show = where["path"]
    new_rel = rel
    folder = target_folder(conn, it["id"], to, members)
    if folder is not None:
        own = os.path.basename(rel)
        # a series folder whose seasons already sit in a folder of the same name: that folder (refused below as taken)
        new_rel = folder if os.path.basename(folder).lower() == own.lower() else os.path.join(folder, own)
    dst_show = os.path.join(root_to, new_rel)
    src, dst = filedelete._local(src_show), filedelete._local(dst_show)
    if _norm(drivetag.disk_root(src)) == _norm(drivetag.disk_root(dst)):
        return {"error": f"{name}: {it['drive']} and {to} are the same disk here."}
    is_dir = os.path.isdir(src)
    marker = _marker(dst, is_dir)
    resume = os.path.isfile(marker)                 # an unfinished move of this title: carry on
    if os.path.exists(dst) and not resume:
        return {"error": f"{name}: there is already something at {dst_show} on {to}."}
    try:
        files, size = _files_of(src)
    except OSError as e:
        return {"error": f"{name}: could not read its files ({e.strerror or e})."}
    try:
        usage = shutil.disk_usage(drivetag.disk_root(dst))
    except OSError as e:
        return {"error": f"{name}: could not read the free space of {to} ({e.strerror or e})."}
    already = 0
    if resume:
        for full, r in files:
            done = os.path.join(dst, r) if is_dir else os.path.join(os.path.dirname(dst), r)
            for p in (done, done + PART):
                if os.path.isfile(p):
                    already += os.path.getsize(p)
                    break
    if usage.free - (size - already) < usage.total * 0.01:
        return {"error": f"{name}: {to} has {usage.free / 1e9:.1f} GB free; {size / 1e9:.1f} GB does not fit "
                         "(1% of the disk is kept free)."}
    return {"id": it["id"], "title": it["title"], "name": name, "from": it["drive"], "to": to,
            "src": src, "dst": dst, "src_show": src_show, "dst_show": dst_show, "root_to": root_to, "rel": new_rel,
            "scan_path": it["scan_path"], "with_group": folder is not None,
            "is_dir": is_dir, "files": len(files), "size": size, "resume": resume,
            "along": [o["id"] for o in others]}


class MoveJob:
    def __init__(self):
        self.lock = threading.Lock()
        self.thread = None
        self.cancel = False
        self._window = []                            # (time, bytes) of the last seconds, for the speed
        self.state = {"running": False, "queue": [], "results": [], "done_bytes": 0, "total_bytes": 0,
                      "current": None, "current_done": 0, "phase": None, "speed": 0, "message": None}

    def status(self):
        with self.lock:
            s = dict(self.state)
            s["queue"] = [dict(q) for q in s["queue"]]
            s["results"] = list(s["results"])
            return s

    def _set(self, **kw):
        with self.lock:
            self.state.update(kw)

    def add(self, conn, moves, groups=None, members=None):
        """Queue [(item id, drive)]. groups: {item id: (franchise name, ids of its group)} for moves that bring a
        franchise together (the titles together on the new drive then get the name as collection). members: {item id:
        ids of its Organize group}, so it goes where the group already is on the new drive. Returns
        {queued, errors}. Starts the job when it is not running."""
        groups = groups or {}
        members = members or {}
        with self.lock:
            queued_ids = {q["id"] for q in self.state["queue"]} | ({self.state["current"]["id"]} if self.state["current"] else set())
            queued_ids |= {a for q in self.state["queue"] for a in q["along"]}
        added, errors, covered = [], [], set()
        for item_id, to in moves:
            if item_id in covered or item_id in queued_ids:
                continue
            p = plan(conn, item_id, to, moving={i for i, t in moves if t == to}, members=members.get(item_id))
            if p.get("error"):
                errors.append({"id": item_id, "error": p["error"]})
                continue
            covered |= {p["id"], *p["along"]}
            added.append({**{k: p[k] for k in ("id", "name", "from", "to", "size", "files", "along", "resume")},
                          "group": groups.get(item_id), "members": members.get(item_id) or []})
        # a season moving along with another one's folder is not moved separately
        added = [a for a in added if not any(a["id"] in b["along"] for b in added if b is not a)]
        with self.lock:
            start = bool(added) and not self.state["running"]
            if start:                                   # a new job: forget the last one's results
                self.state.update(queue=[], results=[], done_bytes=0, total_bytes=0, running=True, message=None)
                self._window = []
                self.cancel = False
            self.state["queue"].extend(added)
            self.state["total_bytes"] += sum(a["size"] for a in added)
        if start:
            ctx = contextvars.copy_context()          # CineVaultX: keep the catalogue this request was in
            self.thread = threading.Thread(target=ctx.run, args=(self._run,), daemon=True)
            self.thread.start()
        return {"queued": len(added), "errors": errors}

    def drop(self, item_id):
        """Take a title that is still waiting out of the queue (the one being copied cannot be). True when it was."""
        with self.lock:
            keep = [q for q in self.state["queue"] if q["id"] != item_id]
            if len(keep) == len(self.state["queue"]):
                return False
            self.state["total_bytes"] -= sum(q["size"] for q in self.state["queue"] if q["id"] == item_id)
            self.state["queue"] = keep
        return True

    def stop(self):
        self.cancel = True
        with self.lock:
            dropped = len(self.state["queue"])
            self.state["total_bytes"] -= sum(q["size"] for q in self.state["queue"])
            self.state["queue"] = []
        return dropped

    def _run(self):
        try:
            while True:
                with self.lock:
                    if not self.state["queue"] or self.cancel:
                        break
                    q = self.state["queue"].pop(0)
                    self.state.update(current=q, current_done=0, phase="copy")
                result = {"id": q["id"], "name": q["name"], "from": q["from"], "to": q["to"], "size": q["size"]}
                try:
                    with db.connect() as conn:
                        p = plan(conn, q["id"], q["to"], moving=set(q["along"]) | {q["id"]}, members=q.get("members"))
                        if p.get("error"):
                            raise RuntimeError(p["error"])
                        self._move(p)
                        self._record(conn, p, q.get("group"))
                    import organize                 # a franchise now all on one drive gets its name as collection
                    organize.auto_collections_quietly()
                    result["ok"] = True
                    result["path"] = p["dst_show"]
                    try:
                        if p["is_dir"]:
                            _rmtree(p["src"])
                        else:
                            for f, _ in _files_of(p["src"])[0]:
                                os.remove(f)
                    except OSError as e:
                        result["warning"] = (f"Copied, checked and recorded on {q['to']}, but the original could not be "
                                             f"deleted ({e.strerror or e}): delete {p['src_show']} yourself.")
                except Stopped:
                    result["stopped"] = True
                except (RuntimeError, OSError) as e:
                    result["error"] = str(e) if isinstance(e, RuntimeError) else f"Windows refused: {e.strerror or e} ({getattr(e, 'filename', '') or ''})"
                with self.lock:
                    self.state["results"].append(result)
                    self.state.update(current=None, phase=None)
                if result.get("stopped"):
                    break
        finally:
            with self.lock:
                ok = sum(1 for r in self.state["results"] if r.get("ok"))
                bad = sum(1 for r in self.state["results"] if r.get("error"))
                self.state.update(running=False, current=None, phase=None, speed=0,
                                  message=("Stopped. " if self.cancel else "") + f"{ok} moved" + (f", {bad} failed" if bad else ""))

    def _progress(self, n, io=True, done=True):
        """n bytes copied (done) or read for the check (io only, for the speed)."""
        with self.lock:
            if done:
                self.state["done_bytes"] += n
                self.state["current_done"] += n
            if not io:
                return
            now = time.time()
            w = self._window
            w.append((now, n))
            while w and now - w[0][0] > 5:
                w.pop(0)
            span = max(now - w[0][0], 0.5)
            self.state["speed"] = int(sum(x for _, x in w) / span)

    def _pieces(self, path, which):
        """{piece number: BLAKE2b digest} of the given CHUNK-sized pieces of a file (read for the check)."""
        out = {}
        with open(path, "rb") as f:
            for i in sorted(which):
                if self.cancel:
                    raise Stopped()
                f.seek(i * CHUNK)
                b = f.read(CHUNK)
                out[i] = hashlib.blake2b(b).digest()
                self._progress(len(b), done=False)
        return out

    def _copy_file(self, src, dst):
        """Copy one file to dst through dst.cvpart (resuming one left by an earlier try), then spot-check it: the
        pieces chosen by spot_pieces are hashed as they are read from the original and read back from the copy."""
        size = os.path.getsize(src)
        which = spot_pieces(size)
        if os.path.isfile(dst):                                   # finished by an earlier try: check it again
            if os.path.getsize(dst) != size or self._pieces(src, which) != self._pieces(dst, which):
                raise RuntimeError(f"{dst} is there already but differs from the original. Nothing was deleted.")
            self._progress(size, io=False)
            return
        part = dst + PART
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        offset = os.path.getsize(part) if os.path.isfile(part) else 0
        offset = 0 if offset > size else offset - offset % CHUNK   # carry on from a whole piece
        want = {}
        if offset:                                                # pieces already copied: hashed from the original
            want.update(self._pieces(src, {i for i in which if i * CHUNK < offset}))
            self._progress(offset, io=False)
        with open(src, "rb") as fi, open(part, "r+b" if offset else "wb") as fo:
            fi.seek(offset)
            fo.seek(offset)
            fo.truncate()
            i = offset // CHUNK
            while True:
                if self.cancel:
                    raise Stopped()
                b = fi.read(CHUNK)
                if not b:
                    break
                if i in which:
                    want[i] = hashlib.blake2b(b).digest()
                fo.write(b)
                self._progress(len(b))
                i += 1
            fo.flush()
            os.fsync(fo.fileno())
        self._set(phase="check")
        if os.path.getsize(part) != size:
            raise RuntimeError(f"The copy of {os.path.basename(src)} has the wrong size. Nothing was deleted.")
        if self._pieces(part, which) != want:
            os.remove(part)
            raise RuntimeError(f"The copy of {os.path.basename(src)} differs from the original (spot check failed). "
                               "Nothing was deleted; try again.")
        os.replace(part, dst)
        try:
            shutil.copystat(src, dst)
        except OSError:
            pass
        self._set(phase="copy")

    def _move(self, p):
        files, size = _files_of(p["src"])
        marker = _marker(p["dst"], p["is_dir"])
        os.makedirs(p["dst"] if p["is_dir"] else os.path.dirname(p["dst"]), exist_ok=True)
        if not os.path.isfile(marker):
            with open(marker, "w", encoding="utf-8") as f:
                json.dump({"item": p["id"], "from": p["src_show"]}, f)
            drivetag._set_attr(marker, drivetag.FILE_ATTRIBUTE_HIDDEN)
        if p["is_dir"]:
            for full, rel in files:
                self._copy_file(full, os.path.join(p["dst"], rel))
            for root, dirs, _ in os.walk(p["src"]):              # empty folders too
                for d in dirs:
                    os.makedirs(os.path.join(p["dst"], os.path.relpath(os.path.join(root, d), p["src"])), exist_ok=True)
            got = [(f, os.path.getsize(os.path.join(p["dst"], r))) for f, r in files]
            if sum(s for _, s in got) != size:
                raise RuntimeError("The copied folder's size differs from the original's. Nothing was deleted.")
        else:
            folder = os.path.dirname(p["dst"])
            for full, name in files:
                self._copy_file(full, os.path.join(folder, name))
        drivetag._set_attr(marker, drivetag.FILE_ATTRIBUTE_NORMAL)
        os.remove(marker)

    def _record(self, conn, p, group=None):
        """The title (and the seasons in its folder) are on the new drive now, at the exact new path; a franchise's
        titles together there get its name as collection."""
        rows = conn.execute(f"SELECT id, scan_path FROM items WHERE id IN ({','.join('?' * (1 + len(p['along'])))})",
                            [p["id"], *p["along"]]).fetchall()
        prefix = p["scan_path"].rstrip("\\/")
        for r in rows:                              # seasons inside the moved folder keep their place inside it
            inner = r["scan_path"].rstrip("\\/")[len(prefix):].strip("\\/") if r["scan_path"].lower().startswith(prefix.lower()) else ""
            conn.execute("UPDATE items SET drive = ?, scan_path = ?, action_plan = NULL, updated_at = datetime('now') "
                         "WHERE id = ?", (p["to"], os.path.join(p["dst_show"], inner) if inner else p["dst_show"], r["id"]))
        if group:
            import organize
            organize.fill_collection(conn, group[0], [p["id"], *p["along"], *group[1]], p["to"])
        conn.commit()


job = MoveJob()
