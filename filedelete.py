"""Delete the files of one catalogued copy (Duplicates page): its recorded folder, or the video file it is.

Safety first: the copy kept must still be on disk (or, only when asked with offline=True, on a drive that is not
connected now, which cannot be checked; a connected drive missing it still stops the delete), the target must be a title's own folder or file (not a disk
root, not holding other catalogued titles), and files go to the Recycle Bin when Windows keeps one for that disk.
A share of this computer (\\\\saxonnuc\\JK4TBB) is followed to its local folder, so the Recycle Bin of the disk
is used; another computer's share cannot be recycled and is deleted for good, which the page says beforehand.
"""
import ctypes
import os
import shutil
import sys

import drivetag
import health

DRIVE_FIXED = 3


def _local(path):
    """The path on this computer's own disk when it is on one of its shares, else the path as given."""
    if path.startswith("\\\\"):
        parts = path.strip("\\").split("\\")
        if len(parts) >= 2:
            local, problem = health.local_path("\\\\" + "\\".join(parts[:2]) + "\\")
            if local and not problem:
                return os.path.join(local, *parts[2:])
    return path


def recyclable(path):
    """Does Windows keep a Recycle Bin for the disk this (local) path is on?"""
    if sys.platform != "win32" or path.startswith("\\\\"):
        return False
    try:
        return ctypes.windll.kernel32.GetDriveTypeW(os.path.splitdrive(path)[0] + "\\") == DRIVE_FIXED
    except Exception:
        return False


def folder_size(path):
    if os.path.isfile(path):
        return os.path.getsize(path), 1
    total = n = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
                n += 1
            except OSError:
                pass
    return total, n


def plan(conn, item_id, keep_id, offline=False):
    """What deleting item_id's files would do, or {'error': ...}. Nothing is deleted.
    offline: the kept copy may be on a drive that is not connected (then it is taken on the catalogue's word)."""
    q = ("SELECT i.id, i.title, i.year, i.drive, i.imdb_id, i.scan_path, d.disk_id, d.last_root "
         "FROM items i LEFT JOIN drives d ON d.label = i.drive WHERE i.id = ?")
    it, keep = conn.execute(q, (item_id,)).fetchone(), conn.execute(q, (keep_id,)).fetchone()
    if not it or not keep or it["id"] == keep["id"]:
        return {"error": "Choose one copy to delete and another one to keep."}
    import db
    same = (it["imdb_id"] and it["imdb_id"] == keep["imdb_id"]) or (
        db.norm(it["title"]) == db.norm(keep["title"]) and it["year"] == keep["year"])
    if not same:
        return {"error": "These two entries are not copies of the same title."}
    where = drivetag.locate(it["scan_path"], it["drive"], it["disk_id"], it["last_root"])
    if where.get("error"):
        return {"error": where["error"]}
    kept = drivetag.locate(keep["scan_path"], keep["drive"], keep["disk_id"], keep["last_root"])
    keep_offline = False
    if offline and (kept.get("not_mounted") or not keep["scan_path"]) and keep["drive"] and keep["drive"] != it["drive"] \
            and drivetag.root_now(keep["drive"], keep["disk_id"], keep["last_root"], keep["scan_path"])[0] is None \
            and (keep["disk_id"] or not (keep["scan_path"] and os.path.exists(drivetag.disk_root(keep["scan_path"])))):
        # Not connected (found by its tag nowhere, or for an unmarked drive its recorded disk root is gone too: a
        # letter that answers might be that drive missing the folder), so it cannot be checked; the user accepted that.
        keep_offline = True
        kept = {"path": keep["scan_path"] or ""}
    elif offline and kept.get("not_mounted") and keep["scan_path"]:
        root = drivetag.disk_root(keep["scan_path"])
        return {"error": f"The copy you keep is recorded at {keep['scan_path']}, but it is not there although {root} "
                         f"is connected. If that is another disk using the letter of {keep['drive']}, rescan "
                         f"{keep['drive']} once with \"mark the disk\" so CineVault knows it by its tag. Nothing is deleted."}
    elif kept.get("error") or not kept.get("exists"):
        return {"error": f"The copy you keep on {keep['drive']} was not found on disk "
                         f"({kept.get('error') or kept.get('path')}). Nothing is deleted while it cannot be checked."}
    path = where["path"]
    rel = drivetag.rel_to_root(it["scan_path"]).strip("\\/")
    if not rel:
        return {"error": "This copy is recorded as a whole disk, which is never deleted."}
    if not keep_offline and os.path.normcase(os.path.abspath(path)) == os.path.normcase(os.path.abspath(kept["path"])):
        return {"error": "Both entries point to the same folder on disk."}
    # Other catalogued titles recorded in (or as) this folder would lose their files too.
    prefix = it["scan_path"].rstrip("\\/")
    others = conn.execute(
        "SELECT title FROM items WHERE id != ? AND drive = ? AND (scan_path = ? OR scan_path LIKE ? ESCAPE '!')",
        (it["id"], it["drive"], it["scan_path"],
         prefix.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "\\%")).fetchall()
    if others:
        return {"error": f"This folder also holds {len(others)} other catalogued title(s) "
                         f"({', '.join(r['title'] for r in others[:3])}), so it is not deleted."}
    local = _local(path)
    size, files = folder_size(local)
    return {"id": it["id"], "title": it["title"], "drive": it["drive"], "path": path, "local_path": local,
            "is_dir": os.path.isdir(local), "size": size, "files": files, "recycle": recyclable(local),
            "keep": {"id": keep["id"], "drive": keep["drive"], "path": kept["path"], "offline": keep_offline}}


def _recycle(path):
    """Move to the Recycle Bin with SHFileOperation (no dialogs). True when it worked."""
    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", ctypes.c_void_p), ("wFunc", ctypes.c_uint), ("pFrom", ctypes.c_wchar_p),
                    ("pTo", ctypes.c_wchar_p), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", ctypes.c_int),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", ctypes.c_wchar_p)]
    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 4, 0x10, 0x40, 0x400
    op = SHFILEOPSTRUCTW(None, FO_DELETE, os.path.abspath(path) + "\0", None,
                         FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOERRORUI, 0, None, None)
    return ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0 and not op.fAnyOperationsAborted


def delete(conn, item_id, keep_id, offline=False):
    """Delete the copy's files (checked again first) and its catalogue entry. Returns the plan plus 'recycled'."""
    p = plan(conn, item_id, keep_id, offline)
    if p.get("error"):
        return p
    local = p["local_path"]
    if p["recycle"]:
        if not _recycle(local):            # promised the Recycle Bin: never fall back to deleting for good
            return {**p, "error": "Windows could not move it to the Recycle Bin, so nothing was deleted."}
        p["recycled"] = True
    else:
        if os.path.isdir(local):
            shutil.rmtree(local)
        else:
            os.remove(local)
        p["recycled"] = False
    if os.path.exists(local):
        return {**p, "error": "Windows did not delete everything; some files are still there."}
    conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
    conn.commit()
    return p
