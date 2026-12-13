"""Extra tools -> Sync from server: copy another CineVault's catalogue (database and posters) onto this one, e.g.
the home server's onto a development PC. The source hands out a consistent snapshot (`snapshot`, sqlite's backup
API) and its poster list (`manifest`); this side downloads them in the background (`Job`), keeps a backup of its
own database, then copies the snapshot into its database with the backup API (safe while the server runs) and
mirrors the posters folder. CineVaultX is synced the same way when the tool runs inside it (the source is unlocked
with the phrase). Video files are never copied.
"""
import os
import sqlite3
import tempfile
import threading
import time
import uuid
from datetime import datetime

import requests

import db

INSTANCE = uuid.uuid4().hex          # tells a server it is about to sync from itself
KEEP_BACKUPS = 5


# ---------------------------------------------------------------- source side

def manifest():
    """This catalogue's posters ({name: size}) and database size, for a syncing copy."""
    posters = {}
    pdir = db.poster_dir()
    if os.path.isdir(pdir):
        for e in os.scandir(pdir):
            if e.is_file() and not e.name.startswith("."):
                posters[e.name] = e.stat().st_size
    path = db.db_path()
    return {"instance": INSTANCE, "vault": db.in_vault(), "posters": posters,
            "db_bytes": os.path.getsize(path) if os.path.exists(path) else 0}


def snapshot():
    """A consistent copy of this catalogue's database in a temporary file (the caller deletes it)."""
    fd, tmp = tempfile.mkstemp(suffix=".db", prefix="cv-sync-", dir=db.data_dir())
    os.close(fd)
    with db.connect() as src:
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
        finally:
            dst.close()
    return tmp


# ---------------------------------------------------------------- receiving side

class SyncError(Exception):
    pass


class Job:
    """One sync, run in a thread started in the request's context (so CineVaultX syncs into its own database)."""

    def __init__(self, source, phrase=None):
        self.source = source.rstrip("/")
        self.phrase = phrase
        self.lock = threading.Lock()
        self.cancel = False
        self.state = {"running": True, "step": "Connecting", "done": 0, "total": 0, "current": None,
                      "error": None, "result": None, "started": time.time(), "vault": db.in_vault()}

    def status(self):
        with self.lock:
            return dict(self.state)

    def _set(self, **kw):
        with self.lock:
            self.state.update(kw)

    def run(self):
        token = None
        session = requests.Session()
        try:
            if db.in_vault():
                r = session.post(self.source + "/api/vault/unlock", json={"phrase": self.phrase or ""}, timeout=20)
                if r.status_code != 200:
                    raise SyncError("The server did not unlock CineVaultX with that phrase"
                                    + (f": {r.json().get('error')}" if r.headers.get("Content-Type", "").startswith("application/json") else "."))
                token = r.json()["token"]
                session.headers["X-CineVaultX"] = token
            r = session.get(self.source + "/api/sync/manifest", timeout=20)
            if r.status_code == 403:
                raise SyncError("The server refused: it must run with --allow-remote to hand out its catalogue.")
            if r.status_code == 404:
                raise SyncError("The server does not offer syncing yet: update it first (Settings -> Server -> Update).")
            r.raise_for_status()
            man = r.json()
            if man.get("instance") == INSTANCE:
                raise SyncError("That address is this server itself.")
            self._set(step="Downloading the database", total=man.get("db_bytes") or 0)
            tmp = self._download_db(session)
            try:
                self._set(step="Checking the database")
                check = sqlite3.connect(tmp)
                try:
                    ok = check.execute("PRAGMA integrity_check").fetchone()[0]
                    counts = {t: check.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                              for t in ("drives", "items", "titles")}
                finally:
                    check.close()
                if ok != "ok":
                    raise SyncError(f"The downloaded database is damaged ({ok}); nothing was changed.")
                if self.cancel:
                    raise SyncError("Stopped; nothing was changed.")
                self._set(step="Replacing the local database")
                backup = self._backup_local()
                src = sqlite3.connect(tmp)
                try:
                    with db.connect() as dst:
                        src.backup(dst)
                finally:
                    src.close()
                db.init_db()                         # upgrade it if the server runs an older version
            finally:
                os.remove(tmp)
            posters = self._sync_posters(session, man.get("posters") or {})
            self._set(running=False, step="Done", current=None,
                      result={**counts, **posters, "backup": backup, "vault": db.in_vault()})
        except SyncError as e:
            self._set(running=False, error=str(e), current=None)
        except requests.RequestException as e:
            self._set(running=False, error=f"Could not reach {self.source}: {e}", current=None)
        except Exception as e:                       # never leave the page waiting
            self._set(running=False, error=f"The sync stopped with an error: {e}", current=None)
        finally:
            if token:
                try:
                    session.post(self.source + "/api/vault/lock", timeout=10)
                except requests.RequestException:
                    pass

    def _download_db(self, session):
        fd, tmp = tempfile.mkstemp(suffix=".db", prefix="cv-incoming-", dir=db.data_dir())
        with os.fdopen(fd, "wb") as f, session.get(self.source + "/api/sync/db", stream=True, timeout=60) as r:
            r.raise_for_status()
            got = 0
            for chunk in r.iter_content(1 << 20):
                if self.cancel:
                    break
                f.write(chunk)
                got += len(chunk)
                self._set(done=got)
        if self.cancel:
            os.remove(tmp)
            raise SyncError("Stopped; nothing was changed.")
        return tmp

    def _backup_local(self):
        """Copy the local database to backups/ (the last few are kept). Returns its file name."""
        folder = os.path.join(db.data_dir(), "backups")
        os.makedirs(folder, exist_ok=True)
        name = f"cinevault-before-sync-{datetime.now():%Y%m%d-%H%M%S}.db"
        dst = sqlite3.connect(os.path.join(folder, name))
        try:
            with db.connect() as src:
                src.backup(dst)
        finally:
            dst.close()
        old = sorted(f for f in os.listdir(folder) if f.startswith("cinevault-before-sync-"))
        for f in old[:-KEEP_BACKUPS]:
            os.remove(os.path.join(folder, f))
        return name

    def _sync_posters(self, session, remote):
        """Mirror the posters folder: fetch new or changed ones (by size), delete those the server lacks."""
        pdir = db.poster_dir()
        os.makedirs(pdir, exist_ok=True)
        local = {e.name: e.stat().st_size for e in os.scandir(pdir) if e.is_file()}
        fetch = [n for n, size in remote.items() if local.get(n) != size]
        self._set(step="Copying posters", done=0, total=len(fetch))
        got = failed = 0
        for i, name in enumerate(fetch):
            if self.cancel:
                break
            self._set(current=name)
            try:
                r = session.get(f"{self.source}/posters/{requests.utils.quote(name)}", timeout=30)
                if r.status_code == 200:
                    part = os.path.join(pdir, name + ".part")
                    with open(part, "wb") as f:
                        f.write(r.content)
                    os.replace(part, os.path.join(pdir, name))
                    got += 1
                else:
                    failed += 1
            except requests.RequestException:
                failed += 1
            self._set(done=i + 1)
        removed = 0
        if not self.cancel:
            for name in set(local) - set(remote):
                try:
                    os.remove(os.path.join(pdir, name))
                    removed += 1
                except OSError:
                    pass
        return {"posters_copied": got, "posters_failed": failed, "posters_removed": removed,
                "posters_total": len(remote), "stopped": self.cancel}


_jobs = {}            # False / True (vault) -> the last Job of that catalogue
_jobs_lock = threading.Lock()


def start(source, phrase=None):
    import contextvars
    vault = db.in_vault()
    with _jobs_lock:
        cur = _jobs.get(vault)
        if cur and cur.status()["running"]:
            return None
        job = _jobs[vault] = Job(source, phrase)
    threading.Thread(target=contextvars.copy_context().run, args=(job.run,), daemon=True).start()
    return job


def current():
    with _jobs_lock:
        return _jobs.get(db.in_vault())


def stale_temp_files():
    """Remove snapshot files left by an interrupted sync."""
    for folder in {db.DATA_DIR, db.VAULT_DIR}:
        if os.path.isdir(folder):
            for f in os.listdir(folder):
                if f.startswith(("cv-sync-", "cv-incoming-")) and f.endswith(".db"):
                    try:
                        os.remove(os.path.join(folder, f))
                    except OSError:
                        pass
