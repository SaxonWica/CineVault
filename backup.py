"""Settings → Backup and export: full backups of the catalogue database (optionally with the posters) into
data[/vault]/backups/, a list of the backups there (also the ones Sync from server makes), download, delete and
restore. A restore first backs up the current database (cinevault-before-restore-*.db), so it can be undone.

A database backup is a consistent copy made with sqlite's backup API (in steps, so the page can show progress), safe
while the server runs; it is checked with `PRAGMA quick_check` before it counts as done. With posters, the copy and
the posters folder go into one zip (stored, not compressed: posters are JPEGs already)."""

import collections
import contextvars
import os
import re
import shutil
import sqlite3
import threading
import time
import zipfile
from datetime import datetime

import db

PREFIX = "cinevault-backup-"
# Only files with these names are listed, downloaded or deleted, so a name from a request can never leave the folder
NAME_RX = re.compile(r"^cinevault-(?:backup|before-sync|before-restore)-[0-9]{8}-[0-9]{6}(?:-full)?\.(?:db|zip)$")


class BackupError(Exception):
    pass


def folder():
    return os.path.join(db.data_dir(), "backups")


def _kind(name):
    if name.startswith("cinevault-before-sync-"):
        return "sync"
    if name.startswith("cinevault-before-restore-"):
        return "restore"
    return "full" if name.endswith(".zip") else "database"


def list_backups():
    d = folder()
    out = []
    if os.path.isdir(d):
        for e in os.scandir(d):
            if e.is_file() and NAME_RX.match(e.name):
                st = e.stat()
                out.append({"name": e.name, "size": st.st_size, "kind": _kind(e.name),
                            "created": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")})
    out.sort(key=lambda b: b["created"], reverse=True)
    return out


def path_of(name):
    """The full path of a listed backup, or BackupError."""
    if not NAME_RX.match(name or ""):
        raise BackupError("Not a backup file name.")
    p = os.path.join(folder(), name)
    if not os.path.isfile(p):
        raise BackupError("That backup no longer exists.")
    return p


def delete(name):
    os.remove(path_of(name))


class Job:
    """One backup or restore at a time, in a background thread. status(): mode (backup / restore), running, phase,
    done/total, percent, recent (posters just handled, for the page's animation), result or error."""

    # each phase's share of the bar, (from, to) percent, per kind of job
    RANGES = {
        ("backup", False): {"database": (0, 92), "check": (92, 100)},
        ("backup", True): {"database": (0, 25), "check": (25, 30), "posters": (30, 100)},
        ("restore", False): {"check": (0, 10), "safety": (10, 50), "database": (50, 95), "upgrade": (95, 100)},
        ("restore", True): {"check": (0, 5), "safety": (5, 25), "database": (25, 45), "upgrade": (45, 48),
                            "posters": (48, 100)},
    }

    def __init__(self):
        self.lock = threading.Lock()
        self.state = None
        self.cancel = False

    def status(self):
        with self.lock:
            return dict(self.state) if self.state else None

    def _set(self, **kw):
        with self.lock:
            st = self.state
            st.update(kw)
            lo, hi = self.RANGES[(st["mode"], st["posters"])].get(st["phase"], (100, 100))
            frac = st["done"] / st["total"] if st["total"] else 0
            st["percent"] = round(lo + (hi - lo) * min(frac, 1), 1)

    def _begin(self, mode, posters, **extra):
        with self.lock:
            if self.state and self.state.get("running"):
                raise BackupError("A backup is being made." if self.state["mode"] == "backup"
                                  else "A backup is being restored.")
            self.cancel = False
            self.state = {"mode": mode, "running": True, "phase": "check" if mode == "restore" else "database",
                          "done": 0, "total": 0, "percent": 0, "posters": posters, "started": time.time(), **extra}

    def _thread(self, target, *args):
        ctx = contextvars.copy_context()          # CineVaultX: the thread must work on the catalogue it was asked for
        threading.Thread(target=ctx.run, args=(target, *args), daemon=True).start()

    def start(self, posters=False):
        self._begin("backup", posters)
        self._thread(self._run, posters)

    def stop(self):
        self.cancel = True

    def _stopped(self):
        if self.cancel:
            raise BackupError("Stopped; no backup was kept.")

    def _copy(self, src, dst, stoppable=True):
        """Copy one sqlite database into another with the backup API, in steps that move the bar."""
        def step(status, remaining, total):
            if stoppable:
                self._stopped()
            self._set(done=total - remaining, total=total)
        src.backup(dst, pages=256, progress=step)

    def _copy_database(self, dst_path):
        dst = sqlite3.connect(dst_path)
        try:
            with db.connect() as src:
                self._copy(src, dst)
            self._set(phase="check", done=0, total=0)
            ok = dst.execute("PRAGMA quick_check").fetchone()[0]
        finally:
            dst.close()
        if ok != "ok":
            raise BackupError(f"The copy did not pass the database check ({ok}); nothing was kept.")

    def _new_name(self, d, prefix, suffix):
        while True:                               # two backups in one second must not share a name
            name = f"{prefix}{datetime.now():%Y%m%d-%H%M%S}{suffix}"
            if not os.path.exists(os.path.join(d, name)):
                return name
            time.sleep(0.5)

    def _run(self, posters):
        d = folder()
        os.makedirs(d, exist_ok=True)
        name = self._new_name(d, PREFIX, "-full.zip" if posters else ".db")
        final = os.path.join(d, name)
        tmp_db = os.path.join(d, name.rsplit(".", 1)[0] + ".db.part")
        tmp_zip = final + ".part"
        try:
            self._copy_database(tmp_db)
            if not posters:
                os.replace(tmp_db, final)
            else:
                pdir = db.poster_dir()
                files = [e for e in os.scandir(pdir) if e.is_file()] if os.path.isdir(pdir) else []
                self._set(phase="posters", done=0, total=len(files))
                with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_STORED, allowZip64=True) as z:
                    z.write(tmp_db, "cinevault.db")
                    recent = collections.deque(maxlen=8)    # posters just added, for the page's animation
                    for i, e in enumerate(files, 1):
                        self._stopped()
                        z.write(e.path, f"posters/{e.name}")
                        if i % 7 == 0 and _is_image(e.name):
                            recent.append(e.name)
                        if i % 25 == 0 or i == len(files):
                            self._set(done=i, recent=list(recent))
                os.remove(tmp_db)
                os.replace(tmp_zip, final)
            self._finish(result={"name": name, "size": os.path.getsize(final), "posters": posters})
        except Exception as e:  # noqa: BLE001 - reported to the page
            for p in (tmp_db, tmp_zip):
                _remove(p)
            self._fail(e)

    def restore(self, name):
        """Put a backup back as the catalogue (and, from a full backup, its posters)."""
        path = path_of(name)
        self._begin("restore", name.endswith(".zip"), source=name)
        self._thread(self._run_restore, path, name)

    def _run_restore(self, path, name):
        d = folder()
        tmp = os.path.join(d, f"restore-{os.getpid()}-{int(time.time())}.db.part")
        safety = None
        try:
            # 1. the backup's database, checked before anything changes
            if name.endswith(".zip"):
                with zipfile.ZipFile(path) as z:
                    if "cinevault.db" not in z.namelist():
                        raise BackupError("That zip holds no cinevault.db; nothing was changed.")
                    with z.open("cinevault.db") as src, open(tmp, "wb") as out:
                        shutil.copyfileobj(src, out, 4 * 1024 * 1024)
                db_file = tmp
            else:
                db_file = path
            con = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)
            try:
                ok = con.execute("PRAGMA quick_check").fetchone()[0]
                tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            finally:
                con.close()
            if ok != "ok":
                raise BackupError(f"That backup is damaged ({ok}); nothing was changed.")
            if not {"drives", "items"} <= tables:
                raise BackupError("That file is not a CineVault catalogue; nothing was changed.")
            if self.cancel:
                raise BackupError("Stopped; nothing was changed.")
            # 2. the current catalogue is backed up first, so the restore can be undone
            self._set(phase="safety", done=0, total=0)
            safety = self._new_name(d, "cinevault-before-restore-", ".db")
            dst = sqlite3.connect(os.path.join(d, safety))
            try:
                with db.connect() as cur:
                    self._copy(cur, dst)
            finally:
                dst.close()
            if self.cancel:
                _remove(os.path.join(d, safety))
                raise BackupError("Stopped; nothing was changed.")
            # 3. the backup goes in (no stopping from here: a half-copied catalogue is worse than either)
            self._set(phase="database", done=0, total=0, stoppable=False)
            src = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)
            try:
                with db.connect() as live:
                    self._copy(src, live, stoppable=False)
            finally:
                src.close()
            self._set(phase="upgrade", done=0, total=0)
            db.init_db()                          # an older backup gets the columns and tables added since
            with db.connect() as live:
                counts = {t: live.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("drives", "items")}
            # 4. a full backup's posters: written where missing or different (posters added since are kept)
            posters = None
            if name.endswith(".zip"):
                posters = self._restore_posters(path)
            self._finish(result={"restored": name, "safety": safety, "posters": posters, **counts})
        except Exception as e:  # noqa: BLE001 - reported to the page
            self._fail(e)
        finally:
            _remove(tmp)

    def _restore_posters(self, path):
        pdir = db.poster_dir()
        os.makedirs(pdir, exist_ok=True)
        written = 0
        with zipfile.ZipFile(path) as z:
            members = [m for m in z.infolist() if m.filename.startswith("posters/") and not m.is_dir()]
            self._set(phase="posters", done=0, total=len(members))
            recent = collections.deque(maxlen=8)
            for i, m in enumerate(members, 1):
                base = m.filename[len("posters/"):]
                # only plain file names: a crafted zip must not write outside the posters folder
                if base and base == os.path.basename(base) and "\\" not in base and base not in (".", ".."):
                    target = os.path.join(pdir, base)
                    if not (os.path.isfile(target) and os.path.getsize(target) == m.file_size):
                        with z.open(m) as src, open(target + ".part", "wb") as out:
                            shutil.copyfileobj(src, out)
                        os.replace(target + ".part", target)
                        written += 1
                    if i % 7 == 0 and _is_image(base):
                        recent.append(base)
                if i % 25 == 0 or i == len(members):
                    self._set(done=i, recent=list(recent))
        return {"in_backup": len(members), "written": written}

    def _finish(self, result):
        with self.lock:
            self.state.update(running=False, phase="done", percent=100, result=result)

    def _fail(self, e):
        with self.lock:
            self.state.update(running=False, error=str(e) if isinstance(e, BackupError) else f"{self.state['mode'].capitalize()} failed: {e}")


def _is_image(name):
    return name.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


jobs = {False: Job(), True: Job()}        # the normal catalogue's and CineVaultX's


def job():
    return jobs[db.in_vault()]
