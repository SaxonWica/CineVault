"""IMDb's own ratings for the catalogue's titles and episodes, from IMDb's official daily dataset
title.ratings.tsv.gz (https://datasets.imdbws.com/, for personal and non-commercial use; not scraping).

OMDb often has no IMDb rating for newer films ("N/A" months after release) and keeps old vote counts. The file
has every rated title (about 1.7 million lines, 9 MB), published once a day. It is downloaded when IMDb has a
newer one (If-Modified-Since), kept in data/imdb/, and only the ratings of catalogued titles are stored."""
import gzip
import json
import os
import threading
import time
from datetime import datetime
from email.utils import parsedate_to_datetime

import requests

import db

URL = "https://datasets.imdbws.com/title.ratings.tsv.gz"
CHECK_EVERY = 20 * 3600          # IMDb publishes once a day
LOOP_EVERY = 3600                # the server's background check

_lock = threading.Lock()
state = {"running": False, "message": ""}


def file_path():
    return os.path.join(db.DATA_DIR, "imdb", "title.ratings.tsv.gz")


def download(conn, force=False):
    """Fetch the file when IMDb has published a newer one. True when a new file was saved."""
    path = file_path()
    have = os.path.exists(path)
    checked = db.get_setting(conn, "imdb_ratings_checked_at")
    if not force and have and checked and time.time() - float(checked) < CHECK_EVERY:
        return False
    headers = {"User-Agent": "CineVault (personal movie catalogue)"}
    modified = db.get_setting(conn, "imdb_ratings_modified")
    if have and modified:
        headers["If-Modified-Since"] = modified
    new = False
    with requests.get(URL, headers=headers, stream=True, timeout=60) as r:
        if r.status_code != 304:
            r.raise_for_status()
            if have and _older(r.headers.get("Last-Modified"), modified):
                # IMDb's download servers do not all have the newest file at once: never go back to an older one
                db.set_setting(conn, "imdb_ratings_checked_at", str(time.time()))
                conn.commit()
                return False
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".part"
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
            with gzip.open(tmp, "rt", encoding="utf-8") as g:       # a whole, readable file, or keep the old one
                if not g.readline().startswith("tconst\taverageRating\tnumVotes"):
                    raise ValueError("IMDb's ratings file has an unexpected layout")
                for _ in g:
                    pass
            os.replace(tmp, path)
            db.set_setting(conn, "imdb_ratings_modified", r.headers.get("Last-Modified") or "")
            new = True
    db.set_setting(conn, "imdb_ratings_checked_at", str(time.time()))
    conn.commit()
    return new


def _older(a, b):
    """True when HTTP date a is before HTTP date b (both given)."""
    try:
        return bool(a and b) and parsedate_to_datetime(a) < parsedate_to_datetime(b)
    except (TypeError, ValueError):
        return False


def apply(conn):
    """Store the file's rating and vote count on every catalogued title and episode it lists. Returns counts."""
    path = file_path()
    if not os.path.exists(path):
        return None
    titles = {r["imdb_id"]: (r["imdb_rating"], r["imdb_votes"])
              for r in conn.execute("SELECT imdb_id, imdb_rating, imdb_votes FROM titles")}
    eps = {}
    for r in conn.execute("SELECT episode_imdb_id, rating FROM episodes WHERE episode_imdb_id IS NOT NULL"):
        eps[r["episode_imdb_id"]] = r["rating"]
    found = {}
    with gzip.open(path, "rt", encoding="utf-8") as g:
        next(g, None)
        for line in g:
            tid, _, rest = line.partition("\t")
            if tid in titles or tid in eps:
                rating, _, votes = rest.rstrip("\n").partition("\t")
                try:
                    found[tid] = (float(rating), int(votes))
                except ValueError:
                    pass
    filled = updated = ep_filled = 0
    for tid, (rating, votes) in found.items():
        if tid in titles:
            old_rating, old_votes = titles[tid]
            if (old_rating, old_votes) != (rating, votes):
                conn.execute("UPDATE titles SET imdb_rating = ?, imdb_votes = ? WHERE imdb_id = ?", (rating, votes, tid))
                if old_rating is None:
                    filled += 1
                else:
                    updated += 1
        if tid in eps and eps[tid] != rating:
            if eps[tid] is None:
                ep_filled += 1
            conn.execute("UPDATE episodes SET rating = ? WHERE episode_imdb_id = ?", (rating, tid))
    unrated = conn.execute("SELECT COUNT(*) FROM titles WHERE imdb_rating IS NULL").fetchone()[0]
    result = {"filled": filled, "updated": updated, "episodes_filled": ep_filled, "unrated": unrated,
              "at": datetime.now().isoformat(timespec="seconds")}
    db.set_setting(conn, "imdb_ratings_result", json.dumps(result))
    conn.commit()
    return result


def refresh(force=False, always_apply=False):
    """Download a newer file if there is one, then store the ratings (when the file is new, or always_apply:
    after a movie info fetch, for titles just matched). Runs in the caller's thread; one at a time."""
    if not _lock.acquire(blocking=False):
        return None
    try:
        state.update(running=True, message="Checking IMDb's ratings file…")
        with db.connect(db.DB_PATH) as conn:              # the main catalogue, never CineVaultX's
            new = download(conn, force)
            if not (new or always_apply or force):
                state["message"] = ""
                return None
            state["message"] = "Reading IMDb's ratings…"
            result = apply(conn)
        state["message"] = ""
        if result and (result["filled"] or result["updated"] or result["episodes_filled"]):
            print(f"IMDb ratings: {result['filled']} filled, {result['updated']} updated, "
                  f"{result['episodes_filled']} episodes filled")
        return result
    except Exception as e:
        state["message"] = f"Could not update IMDb ratings: {e}"
        print(state["message"])
        return None
    finally:
        state["running"] = False
        _lock.release()


def status():
    with db.connect(db.DB_PATH) as conn:
        last = db.get_setting(conn, "imdb_ratings_result")
        checked = db.get_setting(conn, "imdb_ratings_checked_at")
        modified = db.get_setting(conn, "imdb_ratings_modified")
    return {"running": state["running"], "message": state["message"],
            "modified": modified or None,
            "checked_at": datetime.fromtimestamp(float(checked)).isoformat(timespec="seconds") if checked else None,
            "last": json.loads(last) if last else None}


def start(force=True):
    if state["running"]:
        return False
    threading.Thread(target=refresh, args=(force,), daemon=True).start()
    return True


def loop():
    """At server start and then every hour: fetch IMDb's new file (once a day) and store the ratings."""
    time.sleep(60)
    while True:
        refresh()
        time.sleep(LOOP_EVERY)
