"""Drive page → Check space on disk: where a drive's space goes, compared with the catalogue.

The catalogue's free space is the capacity minus the catalogued titles' sizes, so anything else on the disk is
invisible to it: folders and files that are not titles, leftovers of an unfinished move ("*.cvpart"), the Recycle
Bin, restore points in "System Volume Information". This walks the whole disk once (read-only) and reports the disk's
own numbers, what the catalogued titles take, and everything else, biggest first."""
import os
import shutil

import db
import drivetag

SYSTEM_DIRS = {"$recycle.bin": "Recycle Bin (every account's, emptied from that account or with Disk Cleanup)",
               "system volume information": "Windows restore points and file history (System Protection)"}


def _size(path, errors):
    """Bytes in a folder tree (or one file); folders that cannot be read are noted in errors."""
    try:
        if not os.path.isdir(path) or os.path.islink(path):
            return os.path.getsize(path)
    except OSError as e:
        errors.append(path)
        return 0
    total = 0
    stack = [path]
    while stack:
        p = stack.pop()
        try:
            with os.scandir(p) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        else:
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        errors.append(e.path)
        except OSError:
            errors.append(p)
    return total


def _drive_root(conn, label):
    d = conn.execute("SELECT label, capacity_bytes, disk_id, last_root, last_scan_path FROM drives WHERE label = ?",
                     (label,)).fetchone()
    if not d:
        raise ValueError(f"Unknown drive {label}")
    rows = conn.execute("SELECT id, title, scan_path, COALESCE(size_bytes, 0) AS size FROM items WHERE drive = ?",
                        (label,)).fetchall()
    sample = next((r["scan_path"] for r in rows if r["scan_path"]), d["last_scan_path"])
    root, _ = drivetag.root_now(label, d["disk_id"], d["last_root"], sample)
    if not root:
        raise ValueError(f"{label} is not connected to the computer running CineVault.")
    return d, rows, root


def empty_recycle_bin(conn, label):
    """Delete everything in the drive's $RECYCLE.BIN for good: every account's part, also those of other computers
    and accounts that no Recycle Bin window shows. Only that folder at the disk root is touched (a share of this
    computer is followed to its own disk). Windows makes a fresh one when something is next deleted there."""
    import filedelete
    _d, _rows, root = _drive_root(conn, label)
    local = filedelete._local(root.rstrip("\\/") + "\\")
    name = next((e.name for e in os.scandir(local) if e.name.lower() == "$recycle.bin" and e.is_dir()), None)
    if not name:
        return {"drive": label, "path": os.path.join(root, "$RECYCLE.BIN"), "freed": 0, "left": 0, "found": False}
    path = os.path.join(local, name)
    errors = []
    before = _size(path, errors)
    free_before = shutil.disk_usage(local).free

    def writable(func, p, _exc):
        try:
            os.chmod(p, 0o666)                  # read-only/system files would stop the delete
            func(p)
        except OSError:
            errors.append(p)
    with os.scandir(path) as it:
        entries = list(it)
    for e in entries:                           # one folder per account (S-1-5-21-…), plus desktop.ini
        try:
            if e.is_dir(follow_symlinks=False):
                shutil.rmtree(e.path, onexc=writable)
            else:
                os.chmod(e.path, 0o666)
                os.remove(e.path)
        except OSError:
            errors.append(e.path)
    left_errors = []
    left = _size(path, left_errors) if os.path.exists(path) else 0
    return {"drive": label, "path": os.path.join(root, name), "found": True, "before": before, "left": left,
            "freed": max(shutil.disk_usage(local).free - free_before, 0), "disk_free": shutil.disk_usage(local).free,
            "problems": len(errors) + len(left_errors)}


def check(conn, label):
    d, rows, root = _drive_root(conn, label)
    usage = shutil.disk_usage(root)

    # catalogued places on this disk, relative to its root, and every folder above them
    titled = {}
    for r in rows:
        if r["scan_path"]:
            titled.setdefault(drivetag.rel_to_root(r["scan_path"]).rstrip("\\/").lower(), []).append(r)
    above = set()
    for rel in titled:
        parts = rel.split("\\")
        for i in range(1, len(parts)):
            above.add("\\".join(parts[:i]))

    errors, other, on_disk, found = [], [], 0, set()

    def walk(folder, rel):
        nonlocal on_disk
        try:
            entries = list(os.scandir(folder))
        except OSError:
            other.append({"path": folder, "bytes": None, "note": "could not be read", "kind": "unreadable"})
            return
        for e in entries:
            erel = f"{rel}\\{e.name}" if rel else e.name
            key = erel.lower()
            if key in titled:                     # a catalogued title: its whole folder or file
                found.add(key)
                on_disk += _size(e.path, errors)
                continue
            try:
                is_dir = e.is_dir(follow_symlinks=False)
            except OSError:
                is_dir = False
            if is_dir and key in above:           # holds titles further down
                walk(e.path, erel)
                continue
            n = _size(e.path, errors)
            note = SYSTEM_DIRS.get(e.name.lower()) if not rel else None
            kind = "system" if note else "folder" if is_dir else "file"
            if not note and (e.name.lower().endswith((".cvpart", ".cvmove.json")) or (is_dir and _has_parts(e.path))):
                note, kind = "left by an unfinished move (*.cvpart): moving that title again resumes it", "move"
            other.append({"path": e.path, "bytes": n, "note": note, "kind": kind})

    walk(root.rstrip("\\/") + "\\", "")
    small = sum(o["bytes"] or 0 for o in other if o["kind"] != "system" and (o["bytes"] or 0) < 1_000_000)
    other_bytes = sum(o["bytes"] or 0 for o in other)
    other = [o for o in other if o["bytes"] is None or o["kind"] == "system" or o["bytes"] >= 1_000_000]
    other.sort(key=lambda o: -(o["bytes"] or 0))
    missing = [{"id": r["id"], "title": r["title"], "path": r["scan_path"]}
               for rel, rs in titled.items() if rel not in found for r in rs]
    catalogued = sum(r["size"] for r in rows)
    return {"drive": label, "root": root,
            "disk_total": usage.total, "disk_used": usage.used, "disk_free": usage.free,
            "capacity": d["capacity_bytes"], "catalogued": catalogued,
            "catalogue_free": (d["capacity_bytes"] - catalogued) if d["capacity_bytes"] else None,
            "titles_on_disk": on_disk,
            "other_bytes": other_bytes, "small_bytes": small, "other": other[:200], "other_count": len(other),
            "missing": missing[:50], "missing_count": len(missing),
            "unreadable": len(errors) + sum(1 for o in other if o["bytes"] is None)}


def _has_parts(folder):
    for top, _dirs, files in os.walk(folder):
        if any(f.lower().endswith(".cvpart") or f.lower() == ".cvmove.json" for f in files):
            return True
    return False
