"""Drive tags: a small file at the root of each disk ("CineVault-drive.json") with the id of its drive in the
catalogue. A scan recognises the disk by it whatever its letter or volume name, and "Open folder" finds where the
disk is mounted now (another letter, or a network share) to open a title's folder there.
"""
import ctypes
import json
import os
import re
import string
import subprocess
import sys
import uuid
from datetime import datetime

import db

TAG_NAME = "CineVault-drive.json"
VAULT_TAG_NAME = ".cvx-drive.json"       # CineVaultX's own tag, so its marks never replace the catalogue's
FILE_ATTRIBUTE_HIDDEN, FILE_ATTRIBUTE_NORMAL = 0x2, 0x80


def disk_root(path):
    """The root of the disk or share a path is on: "E:\\Movies\\X" -> "E:\\", "\\\\nas\\share\\X" -> "\\\\nas\\share\\"."""
    drive = os.path.splitdrive(os.path.abspath(path))[0]
    return drive.rstrip("\\/") + os.sep if drive else os.sep


def rel_to_root(path):
    """A path without its disk or share: "E:\\Movies\\X" -> "Movies\\X"."""
    return os.path.splitdrive(path)[1].lstrip("\\/")


def new_id():
    return uuid.uuid4().hex


def tag_name():
    return VAULT_TAG_NAME if db.in_vault() else TAG_NAME


def read_tag(root, name=None):
    """The tag on a disk root ({id, label, written}) or None. name: the tag file (default: this catalogue's)."""
    try:
        with open(os.path.join(root, name or tag_name()), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) and re.fullmatch(r"[0-9a-f]{32}", str(data.get("id", ""))) else None
    except (OSError, ValueError):
        return None


def _set_attr(path, attr):
    if sys.platform == "win32":
        try:
            ctypes.windll.kernel32.SetFileAttributesW(str(path), attr)
        except Exception:
            pass


def write_tag(root, disk_id, label):
    """Write (or rewrite) the tag file, hidden. Raises OSError when the disk is read-only or not reachable."""
    path = os.path.join(root, tag_name())
    if os.path.exists(path):
        _set_attr(path, FILE_ATTRIBUTE_NORMAL)      # Windows refuses to overwrite a hidden file
    data = {"id": disk_id, "label": label, "written": datetime.now().isoformat(timespec="seconds"),
            "about": "Written to recognise this disk. Deleting it is harmless; the next scan writes it again."
            if db.in_vault() else
            "Written by CineVault to recognise this disk. Deleting it is harmless; the next scan writes it again."}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    _set_attr(path, FILE_ATTRIBUTE_HIDDEN)
    return path


def mounted_roots():
    """Disk roots that exist now (drive letters on Windows)."""
    if sys.platform == "win32":
        try:
            mask = ctypes.windll.kernel32.GetLogicalDrives()
        except Exception:
            mask = (1 << 26) - 1
        return [f"{d}:\\" for i, d in enumerate(string.ascii_uppercase) if mask >> i & 1 and d not in "AB"]
    return ["/"] + [os.path.join(base, n) + "/" for base in ("/media", "/mnt", "/Volumes") if os.path.isdir(base)
                    for n in os.listdir(base)]


def find_root(disk_id, hints=()):
    """Where the disk with this id is mounted now: the hint roots first (where it was last seen, network shares),
    then every drive letter. None when it is not connected."""
    seen = set()
    for root in [h for h in hints if h] + mounted_roots():
        key = root.lower()
        if key in seen:
            continue
        seen.add(key)
        tag = read_tag(root)
        if tag and tag["id"] == disk_id:
            return root
    return None


def root_by_label(label):
    """A mounted disk whose volume name is the drive's label (for disks not tagged yet)."""
    if sys.platform != "win32" or not label:
        return None
    import scanner
    for root in mounted_roots():
        if (scanner.volume_label(root) or "").lower() == label.lower():
            return root
    return None


_mounted_cache = {"at": 0, "key": None, "value": {}}
_unreachable = {}     # share root -> time until which it is not tried again (it did not answer)


def mounted_drives(drives, max_age=10):
    """Which catalogue drives are connected now: {label: root}. drives is [{label, disk_id, last_root}].
    A drive counts when its CineVault-drive.json is on a mounted letter or on the share it was last seen at, or
    (not marked yet) when a mounted disk has its label as volume name. Unreachable shares are given up after
    a few seconds. Cached for max_age seconds."""
    import time
    from concurrent.futures import ThreadPoolExecutor, wait
    import scanner

    name = tag_name()                        # the pool's threads do not see this request's catalogue
    key = (name,) + tuple((d["label"], d.get("disk_id"), d.get("last_root")) for d in drives)
    c = _mounted_cache
    if c["key"] == key and time.time() - c["at"] < max_age:
        return c["value"]
    letters = mounted_roots()
    now = time.time()
    roots = [r for r in dict.fromkeys(letters + [d["last_root"] for d in drives if d.get("last_root")])
             if r in letters or _unreachable.get(r, 0) < now]
    pool = ThreadPoolExecutor(8)
    tags = {r: pool.submit(read_tag, r, name) for r in roots}
    labels = {r: pool.submit(scanner.volume_label, r) for r in letters} if sys.platform == "win32" else {}
    wait(list(tags.values()) + list(labels.values()), timeout=4)
    pool.shutdown(wait=False, cancel_futures=True)
    by_id, by_label = {}, {}
    for r, f in tags.items():
        if not f.done() and r not in letters:
            _unreachable[r] = now + 120          # a share that did not answer: skip it for two minutes
        if f.done() and not f.cancelled() and f.result():
            by_id.setdefault(f.result()["id"], r)
    for r, f in labels.items():
        if f.done() and not f.cancelled() and f.result():
            by_label.setdefault(f.result().lower(), r)
    out = {}
    for d in drives:
        root = by_id.get(d.get("disk_id")) if d.get("disk_id") else None
        if not root and not d.get("disk_id"):
            root = by_label.get(d["label"].lower())
        if root:
            out[d["label"]] = root
    c.update(at=time.time(), key=key, value=out)
    return out


def root_now(drive_label, disk_id=None, last_root=None, sample_path=None):
    """(root, how) where a catalogue drive is mounted now: by its tag, else its volume name, else (not marked)
    the root of a recorded path that still exists. (None, None) when it is not connected."""
    old_root = disk_root(sample_path) if sample_path else None
    if disk_id:
        root = find_root(disk_id, [last_root, old_root])
        if root:
            return root, "tag"
    root = root_by_label(drive_label)
    if root:
        return root, "label"
    if not disk_id and sample_path and os.path.exists(sample_path):
        return old_root, "path"
    return None, None


def locate(scan_path, drive_label, disk_id=None, last_root=None):
    """Where a scanned title is now: {path, exists, root, how} or {error}."""
    if not scan_path:
        return {"error": "This title has not been found by a folder scan yet, so its folder is not known. "
                         "Rescan its drive to record where it is."}
    rel = rel_to_root(scan_path)
    root, how = root_now(drive_label, disk_id, last_root, scan_path)
    if not root:
        return {"error": f"Drive {drive_label or '?'} is not connected (or was not found by its CineVault-drive.json "
                         f"or its disk name).", "path": scan_path, "not_mounted": True}
    path = os.path.join(root, rel)
    exists = os.path.exists(path)
    out = {"path": path, "exists": exists, "root": root, "how": how}
    if not exists:
        parent = path
        while parent and not os.path.exists(parent) and os.path.dirname(parent) != parent:
            parent = os.path.dirname(parent)
        out["error"] = (f"Drive {drive_label} is at {root}, but {rel} is not there any more "
                        "(moved or renamed? rescan the drive).")
        out["nearest"] = parent if parent and os.path.exists(parent) else root
    return out


def open_in_explorer(path, select=False):
    """Show a folder (or select a file in its folder) in the file manager of this computer."""
    if sys.platform == "win32":
        if select:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        else:
            os.startfile(os.path.normpath(path))
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", path] if select else ["open", path])
    else:
        subprocess.Popen(["xdg-open", os.path.dirname(path) if select else path])
