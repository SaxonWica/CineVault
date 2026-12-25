"""Movie information and ratings from IMDb / Rotten Tomatoes / Metacritic via the OMDb API.

OMDb (https://www.omdbapi.com) serves IMDb data and includes the Rotten Tomatoes
critics score and Metascore in one call. A free key allows 1,000 requests a day; paid keys far more.
"""
import json
import os
import re
import threading
import time
from datetime import datetime
from difflib import SequenceMatcher

import requests

import db

OMDB_URL = "https://www.omdbapi.com/"
TIMEOUT = 15


class OmdbError(Exception):
    pass


class QuotaExceeded(OmdbError):
    pass


def api_key(conn):
    return os.environ.get("OMDB_API_KEY") or db.get_setting(conn, "omdb_api_key")


def _call(key, **params):
    if not key:
        raise OmdbError("No OMDb API key set. Add one in Settings.")
    params = {k: v for k, v in params.items() if v not in (None, "")}
    params["apikey"] = key
    try:
        resp = requests.get(OMDB_URL, params=params, timeout=TIMEOUT)
    except requests.RequestException as e:
        raise OmdbError(f"Could not reach OMDb: {e}") from e
    if resp.status_code == 401:
        data = _json(resp)
        msg = data.get("Error", "Invalid API key")
        if "limit" in msg.lower():
            raise QuotaExceeded(msg)
        raise OmdbError(msg)
    data = _json(resp)
    if data.get("Response") == "False":
        msg = data.get("Error", "Unknown error")
        if "limit" in msg.lower():
            raise QuotaExceeded(msg)
        if "invalid api key" in msg.lower() or "no api key" in msg.lower():
            raise OmdbError(msg)
        return None  # not found / too many results
    return data


def _json(resp):
    try:
        return resp.json()
    except ValueError:
        return {}


def test_key(key):
    data = _call(key, i="tt0111161")  # The Shawshank Redemption
    return bool(data)


def search(key, query, year=None, kind=None, tmdb=None, title=None):
    """Candidates for a manual match. Returns a list of {imdb_id, title, year, type, poster}.

    With a TMDB key, TMDB's results are added: TMDB also knows original and alternative titles,
    so "Getting Acquainted" finds the film IMDb lists as "A Fair Exchange".
    """
    out = _omdb_search(key, query, year, kind, fallbacks=False)
    m = re.fullmatch(r"\s*(tt\d{6,10})\s*", query or "")
    if m and not out and tmdb:                 # an IMDb ID OMDb does not have yet: TMDB may
        rec = tmdb_record(tmdb, m.group(1))
        if rec:
            return [{**_brief(rec), "via": "TMDB"}]
        if title:
            # A new IMDb page neither OMDb nor TMDB links to yet ("Lamaran" 2015, tt40713807): offer TMDB's films
            # of that title, to take their details under the IMDb ID typed.
            return tmdb_unlinked(tmdb, m.group(1), title, year, kind)
    if tmdb and not m and (query or "").strip():
        seen = {r["imdb_id"] for r in out}
        for c in tmdb_candidates(tmdb, query, year, kind):
            if c["imdb_id"] not in seen:
                seen.add(c["imdb_id"])
                alias = c["title"] if c["title"] == c["original_title"] or not c["original_title"] else f"{c['title']} / {c['original_title']}"
                out.append({"imdb_id": c["imdb_id"], "title": alias, "year": c["year"], "type": c["type"],
                            "poster": c["poster"], "via": "TMDB"})
    return out or _omdb_search(key, query, year, kind)   # nothing anywhere: try other spellings on OMDb


def _omdb_search(key, query, year=None, kind=None, fallbacks=True):
    out = []
    m = re.fullmatch(r"\s*(tt\d{6,10})\s*", query or "")
    if m:
        data = _call(key, i=m.group(1))
        if data:
            out.append(_brief(data))
        return out
    data = _call(key, s=query, y=year, type=kind)
    for r in (data or {}).get("Search", []):
        out.append(_brief(r))
    if out or not fallbacks:
        return out
    # Nothing: OMDb may spell it with "&" for "and" (or the other way round), or with apostrophes
    # the catalogue lost ("A Days Pleasure" for "A Day's Pleasure").
    seen = set()
    for variant in spelling_variants(query or ""):
        for r in ((_call(key, s=variant, y=year, type=kind) or {}).get("Search", [])):
            if r.get("imdbID") not in seen:
                seen.add(r.get("imdbID"))
                out.append(_brief(r))
        if out:
            return out
    # Still nothing and the year is known: search its most telling word and keep look-alike titles.
    if year:
        words = sorted((w for w in db.norm(query).split() if len(w) > 3), key=len, reverse=True)
        if words:
            for r in ((_call(key, s=words[0], y=year, type=kind) or {}).get("Search", [])):
                if similarity(r.get("Title", ""), query) >= 0.75:
                    out.append(_brief(r))
    return out


def _brief(r):
    return {
        "imdb_id": r.get("imdbID"),
        "title": r.get("Title"),
        "year": r.get("Year"),
        "type": r.get("Type"),
        "poster": r.get("Poster") if r.get("Poster") not in (None, "N/A") else None,
    }


def _first_year(y):
    m = re.search(r"\d{4}", y or "")
    return int(m.group(0)) if m else None


CJK_RX = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]")
CJK_BRACKETS_RX = re.compile(r"[\(\[（【「『][^\)\]）】」』]*[\)\]）】」』]")


def script_parts(title):
    """A title written in two scripts, "Love is Love 望夫成龙" or "Gorgeous 玻璃樽(未删减版)": the Latin part and the
    Chinese / Japanese / Korean part, each usable on its own (an English title, an original title). [] otherwise."""
    if not CJK_RX.search(title or "") or not re.search(r"[A-Za-z]{2}", title):
        return []
    plain = CJK_BRACKETS_RX.sub(" ", title)                    # "(未删减版)" = uncut version, not part of the name
    latin = re.sub(r"\s+", " ", CJK_RX.sub(" ", plain)).strip(" -:·|/")
    cjk = re.sub(r"\s+", " ", "".join(ch if CJK_RX.match(ch) or ch == " " else " " for ch in plain)).strip()
    return [p for p in (latin, cjk) if p]


def _title_variants(title):
    variants = [title] + script_parts(title)
    if " - " in title:
        parts = [p.strip() for p in re.split(r"\s+-\s+", title)]
        variants.append(": ".join(parts))       # "Die Hard 2 - Die Harder" -> "Die Hard 2: Die Harder"
        variants.append(parts[0])                # "Star Wars - ..." -> "Star Wars"
        variants.append(parts[-1])               # "Rambo - First Blood" -> "First Blood"
    cleaned = re.sub(r"\s*[\(\[].*?[\)\]]", "", title).strip()  # drop "(Extended)" etc.
    variants.append(cleaned)
    return list(dict.fromkeys(v.strip() for v in variants if v.strip()))


# Catalogue titles often lose their apostrophes ("A Days Pleasure", "You Dont Mess With The Zohan"),
# but OMDb matches words literally, so "Days" never finds "Day's". These spellings put them back.
_CONTRACTIONS = {
    "dont": "don't", "cant": "can't", "wont": "won't", "isnt": "isn't", "doesnt": "doesn't", "didnt": "didn't",
    "aint": "ain't", "arent": "aren't", "wasnt": "wasn't", "werent": "weren't", "havent": "haven't",
    "hasnt": "hasn't", "couldnt": "couldn't", "wouldnt": "wouldn't", "shouldnt": "shouldn't",
    "im": "I'm", "ive": "I've", "youre": "you're", "youve": "you've", "youll": "you'll", "theyre": "they're",
    "weve": "we've", "whats": "what's", "thats": "that's", "theres": "there's", "lets": "let's",
}
_NOT_POSSESSIVE = {"is", "as", "us", "was", "has", "his", "this", "its", "yes", "plus", "series", "news", "always",
                   "perhaps", "unless", "less", "across", "famous", "jesus", "christmas", "bus", "gas", "atlas",
                   "chaos", "lens", "kiss", "boss", "miss", "mess", "class", "glass", "grass", "cross", "dress"}
MAX_APOSTROPHE_VARIANTS = 4


def apostrophe_variants(title):
    """Spellings of a title with its lost apostrophes put back, most likely first.

    "A Days Pleasure" -> ["A Day's Pleasure"]; contractions are always fixed, and each plural-looking
    word is tried as a possessive in turn (most titles have one), then all of them at once.
    """
    if "'" in title or "\u2019" in title:
        return []
    words = title.split()
    fixed = []
    for w in words:
        m = re.fullmatch(r"([A-Za-z]+)([.,:!?]*)", w)
        c = m and _CONTRACTIONS.get(m.group(1).lower())
        if c:
            c = c[0].upper() + c[1:] if w[0].isupper() else c   # keep the capital: "Dont" -> "Don't"
            w = c + m.group(2)
        fixed.append(w)
    out = []
    if fixed != words:
        out.append(" ".join(fixed))
    plural = [i for i, w in enumerate(fixed)
              if re.fullmatch(r"[A-Za-z]{2,}s", w) and not w.lower().endswith(("ss", "us", "is")) and w.lower() not in _NOT_POSSESSIVE]
    for i in plural:
        out.append(" ".join(w[:-1] + "'s" if j == i else w for j, w in enumerate(fixed)))
    if len(plural) > 1:
        out.append(" ".join(w[:-1] + "'s" if j in plural else w for j, w in enumerate(fixed)))
    return list(dict.fromkeys(out))[:MAX_APOSTROPHE_VARIANTS]


def and_variants(title):
    """OMDb treats "and" and "&" as different words: "Fast and Furious" -> ["Fast & Furious"]."""
    if re.search(r"\s&\s", title):
        return [re.sub(r"\s&\s", " and ", title)]
    if re.search(r"(?i)\sand\s", title):
        return [re.sub(r"(?i)\sand\s", " & ", title)]
    return []


def spelling_variants(title):
    """Other ways OMDb may spell a catalogue title: "Vol"/"Volume" swapped, "&"/"and" swapped, lost apostrophes put
    back. OMDb's search matches whole words, so "Happy Tree Friends Vol 1 First Blood" finds nothing while IMDb
    calls it "Happy Tree Friends: Volume 1: First Blood"."""
    out = volume_variants(title) + and_variants(title) + apostrophe_variants(title)
    for v in and_variants(title):
        out += apostrophe_variants(v)[:1]
    return list(dict.fromkeys(out))


VOL_RX = re.compile(r"(?i)\bvol(?:\.|\b)\s*(?=\d|[ivx]+\b)")
VOLUME_RX = re.compile(r"(?i)\bvolume\s+(?=\d|[ivx]+\b)")


def volume_variants(title):
    """"X Vol 1 ..." spelt "X Volume 1 ...", and the other way round."""
    t = title or ""
    if VOL_RX.search(t):
        return [VOL_RX.sub("Volume ", t)]
    if VOLUME_RX.search(t):
        return [VOLUME_RX.sub("Vol ", t)]
    return []


_ROMAN = {"ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8", "ix": "9", "x": "10"}


def _key(text):
    words = [_ROMAN.get(w, w) for w in db.norm((text or "").replace("&", " and ")).split()]
    words = ["volume" if w == "vol" else w for w in words]       # "Vol 1" = "Volume 1"
    if words and words[0] in ("the", "a", "an"):
        words = words[1:]
    return " ".join(words)


def similarity(a, b):
    """0..1 likeness of two titles, ignoring case, punctuation, leading articles and roman numerals."""
    ka, kb = _key(a), _key(b)
    if not ka or not kb:
        return 0.0
    return max(SequenceMatcher(None, ka, kb).ratio(),
               SequenceMatcher(None, ka.replace(" ", ""), kb.replace(" ", "")).ratio())  # S.W.A.T. vs SWAT


# Words a title may gain or lose and still name the same film ("Fast and Furious" / "Fast & Furious").
FILLER_WORDS = {"the", "a", "an", "and", "of", "part", "movie", "film"}


def adds_word(candidate, title):
    """True when candidate is title with a meaningful whole word more: "No Man of God" for "Man of God".
    OMDb's exact-title lookup (?t=) answers such near names, which are usually a different film."""
    wc, wt = _key(candidate).split(), _key(title).split()
    n = len(wt)
    if not wt or len(wc) <= n:
        return False
    for i in range(len(wc) - n + 1):
        if wc[i:i + n] == wt:
            return any(w not in FILLER_WORDS for w in wc[:i] + wc[i + n:])
    return False


def _best_similarity(candidate, variants):
    return max(similarity(candidate, v) for v in variants)


def subtitle_head(title):
    """The title before its subtitle: "Beverly Hills Chihuahua 3: Viva la Fiesta!" -> "Beverly Hills Chihuahua 3".
    None when the title has no subtitle."""
    import re
    parts = re.split(r"\s*:\s+|\s+-\s+", title or "", maxsplit=1)
    return parts[0].strip() if len(parts) == 2 and parts[0].strip() else None


def head_match(candidate, variants, year, candidate_year):
    """The catalogued title is the candidate's title without its subtitle, in the same year: sequels and films
    catalogued by their short name. The year must be exact, since a short name alone is ambiguous."""
    head = subtitle_head(candidate)
    return bool(head and year and candidate_year == year and _best_similarity(head, variants) >= 0.97)


def _votes(data):
    return _num(data.get("imdbVotes"), int) or 0


def _acceptable(data, variants, year):
    """Is this OMDb record plausibly the film in the catalogue (not a clip, episode or namesake)?"""
    if not data or data.get("Type") not in ACCEPTED_TYPES:
        return False
    ry = _first_year(data.get("Year"))
    if year and ry and abs(ry - year) > 1:
        return False
    sim = _best_similarity(data.get("Title", ""), variants)
    if sim < MIN_SIMILARITY:
        if not head_match(data.get("Title", ""), variants, year, ry):
            return False
        sim = MIN_SIMILARITY                     # a short name: accepted, but needs IMDb votes like a near match
    # Obscure entries (few votes) are accepted only on an exact title and year match.
    return _votes(data) >= MIN_VOTES or (sim >= 0.97 and (not year or ry == year))


def _lone_namesake(key, data, variants, year):
    """An obscure film (few or no IMDb votes) with the exact title but a year one off, "Malu-Malu Mau" 1988 for IMDb's
    1989: accepted when OMDb's search shows no other film or series of that name, so it cannot be a namesake.
    Such matches still show on the Review page (few votes)."""
    if not data or data.get("Type") not in ACCEPTED_TYPES or not year:
        return False
    ry = _first_year(data.get("Year"))
    if not ry or abs(ry - year) != 1 or _best_similarity(data.get("Title", ""), variants) < 0.97:
        return False
    try:
        found = (_call(key, s=data.get("Title", "")) or {}).get("Search", [])
    except QuotaExceeded:
        raise
    except OmdbError:
        return False
    same_name = [r for r in found if r.get("Type") in ACCEPTED_TYPES and similarity(r.get("Title", ""), data["Title"]) >= 0.97]
    return len(same_name) == 1 and same_name[0].get("imdbID") == data.get("imdbID")


# Automatic matching never picks single TV/podcast episodes or video games.
ACCEPTED_TYPES = ("movie", "series")
MIN_SIMILARITY = 0.85
MIN_VOTES = 1000
MAX_CALLS_PER_TITLE = 12


def find_match(key, title, year=None, kind=None, tmdb=None, season=None):
    """Best-effort automatic match. Returns the full OMDb record or None.

    1. Exact-title lookup as catalogued.
    2. With a TMDB key: TMDB search, which also knows original and alternative titles; its IMDb ID
       is then looked up on OMDb. TMDB lookups do not count against the OMDb quota.
    3. Exact-title lookups for the other spelling variants, accepted only if plausible.
    4. Otherwise search, take the closest titles, and pick the best-known one.
    """
    if kind == "anime":         # a show (with a season) or a film / OVA / special: try the likelier one first
        for k in (("series", "movie") if season else ("movie", "series")):
            data = find_match(key, title, year, k, tmdb)
            if data:
                return data
        return None
    omdb_type = {"series": "series"}.get(kind)
    variants = _title_variants(title)
    variants += [a for v in variants[:1] for a in spelling_variants(v) if a not in variants]
    calls = 0

    for n, variant in enumerate(variants):
        if calls >= MAX_CALLS_PER_TITLE:
            return None
        data = _call(key, t=variant, y=year, type=omdb_type, plot="full")
        calls += 1
        if data and all(adds_word(data.get("Title", ""), v) for v in variants) and not head_match(
                data.get("Title", ""), variants, year, _first_year(data.get("Year"))):
            data = None                   # "No Man of God" for "Man of God": OMDb's near name, not the film
        if _acceptable(data, variants, year):
            return data
        if _lone_namesake(key, data, variants, year):
            return data
        calls += 1 if data else 0
        if n == 0 and tmdb:
            data, used = _match_via_tmdb(key, tmdb, title, year, kind, variants)
            calls += used
            if data:
                return data

    candidates = {}
    for variant in variants[:2]:
        for y in ([year, None] if year else [None]):
            if calls >= MAX_CALLS_PER_TITLE:
                break
            res = _call(key, s=variant, y=y, type=omdb_type) or {}
            calls += 1
            for r in res.get("Search", []):
                ry = _first_year(r.get("Year"))
                if r.get("Type") not in ACCEPTED_TYPES or (year and ry and abs(ry - year) > 1):
                    continue
                sim = _best_similarity(r.get("Title", ""), variants)
                if sim >= MIN_SIMILARITY:
                    candidates[r["imdbID"]] = (sim, ry == year)
            if candidates:
                break
        if candidates:
            break

    best = None
    ranked = sorted(candidates, key=lambda i: candidates[i], reverse=True)[:3]
    for imdb_id in ranked:
        if calls >= MAX_CALLS_PER_TITLE:
            break
        data = _call(key, i=imdb_id, plot="full")
        calls += 1
        if _acceptable(data, variants, year) and (best is None or _votes(data) > _votes(best)):
            best = data
    if best is None and len(ranked) == 1:            # one candidate only: an obscure film with its year one off?
        data = _call(key, i=ranked[0], plot="full")
        if _lone_namesake(key, data, variants, year):
            best = data
    if best is None and year:
        best = _only_one_of_that_name(key, variants, omdb_type)
    return best


def _only_one_of_that_name(key, variants, omdb_type=None):
    """Last resort for a title with a year nothing matched: "IMAX - Wild Australia The Edge" catalogued as 2002 (the
    disc) is IMDb's 1996 film. Accepted whatever the year when OMDb knows exactly one film or series of that exact
    name (remakes and namesakes have several), for names long enough not to be generic. The year difference puts
    the match on the Review page."""
    found = {}
    for v in variants:
        if len(_key(v)) < 12:                      # "IMAX", "Holiday": too generic to trust a single hit
            continue
        for r in (_call(key, s=v, type=omdb_type) or {}).get("Search", []):
            if r.get("Type") in ACCEPTED_TYPES and similarity(r.get("Title", ""), v) >= 0.97:
                found[r["imdbID"]] = r
    if len(found) != 1:
        return None
    data = _call(key, i=next(iter(found)), plot="full")
    return data if data and data.get("Type") in ACCEPTED_TYPES else None


def suspicious_sql():
    """WHERE clause (on items i JOIN titles t) for matches that look wrong and deserve a second look."""
    return ("(i.meta_status = 'matched' AND COALESCE(i.match_source, 'auto') != 'manual' "
            "AND (t.imdb_votes IS NULL OR t.imdb_votes < 1000 "
            "OR t.type NOT IN ('movie', 'series') "
            "OR (i.year IS NOT NULL AND ABS(CAST(substr(t.year, 1, 4) AS INTEGER) - i.year) > 1)))")


def doubt_reasons(meta_status, match_source, item_year, votes, imdb_type, imdb_year):
    """Why an automatic match looks doubtful, in words (empty when it does not). Mirrors suspicious_sql()."""
    if meta_status != "matched" or (match_source or "auto") in ("manual", "jav"):
        return []
    out = []
    if not votes or votes < MIN_VOTES:
        out.append(f"only {votes:,} IMDb votes" if votes else "no IMDb votes")
    if imdb_type and imdb_type not in ("movie", "series"):
        out.append(f"IMDb lists it as {'an' if imdb_type[0] in 'aeiou' else 'a'} {imdb_type}")
    ry = _first_year(str(imdb_year or ""))
    if item_year and ry and abs(ry - item_year) > 1:
        out.append(f"IMDb year {ry}, catalogued as {item_year}")
    return out


def _num(v, cast=float):
    if v in (None, "", "N/A"):
        return None
    try:
        return cast(str(v).replace(",", "").replace("%", "").split("/")[0])
    except ValueError:
        return None


def save_title(conn, data, download_poster=True):
    """Upsert an OMDb record into `titles`. Returns imdb_id."""
    data = correct_year(data, tmdb_key(conn))
    ratings = {r.get("Source"): r.get("Value") for r in data.get("Ratings", [])}
    imdb_id = data["imdbID"]
    poster = data.get("Poster") if data.get("Poster", "N/A") != "N/A" else None
    row = {
        "imdb_id": imdb_id,
        "title": data.get("Title"),
        "year": data.get("Year"),
        "type": data.get("Type"),
        "rated": data.get("Rated"),
        "released": data.get("Released"),
        "runtime": data.get("Runtime"),
        "genre": data.get("Genre"),
        "director": data.get("Director"),
        "writer": data.get("Writer"),
        "actors": data.get("Actors"),
        "plot": data.get("Plot"),
        "language": data.get("Language"),
        "country": data.get("Country"),
        "awards": data.get("Awards"),
        "poster_url": poster,
        "poster_local": 0,
        "imdb_rating": _num(data.get("imdbRating")),
        "imdb_votes": _num(data.get("imdbVotes"), int),
        "rt_rating": _num(ratings.get("Rotten Tomatoes"), int),
        "metascore": _num(data.get("Metascore"), int),
        "box_office": data.get("BoxOffice"),
        "total_seasons": data.get("totalSeasons"),
        "raw_json": json.dumps(data),
        "fetched_at": datetime.now().isoformat(timespec="seconds"),
    }
    for k, v in row.items():
        if v == "N/A":
            row[k] = None
        elif isinstance(v, str) and k not in ("raw_json", "poster_url"):
            row[k] = db.unescape(v)        # OMDb sometimes sends HTML entities: 'Tis Time for &quot;Torture,&quot;
    existing = conn.execute("SELECT poster_url, poster_local, imdb_rating, imdb_votes FROM titles WHERE imdb_id = ?",
                            (imdb_id,)).fetchone()
    # OMDb often has no rating for newer films and keeps old vote counts: a rating from IMDb's own ratings file
    # (imdbratings.py) stays unless OMDb's has at least as many votes (votes only grow)
    if existing and existing["imdb_rating"] is not None and (row["imdb_rating"] is None or
                                                             (row["imdb_votes"] or 0) < (existing["imdb_votes"] or 0)):
        row["imdb_rating"], row["imdb_votes"] = existing["imdb_rating"], existing["imdb_votes"]
    if existing and existing["poster_local"] and os.path.exists(poster_path(imdb_id)):
        # Keep a poster that is already saved (it may be one you chose yourself).
        row["poster_url"], row["poster_local"] = existing["poster_url"], 1
    elif download_poster:
        url = fetch_poster(conn, imdb_id, poster)
        if url:
            row["poster_url"], row["poster_local"] = url, 1
    cols = list(row)
    conn.execute(
        f"INSERT INTO titles({', '.join(cols)}) VALUES({', '.join('?' * len(cols))}) "
        f"ON CONFLICT(imdb_id) DO UPDATE SET {', '.join(f'{c}=excluded.{c}' for c in cols[1:])}",
        [row[c] for c in cols],
    )
    if data.get("Type") != "episode":
        fill_original(conn, imdb_id)
    return imdb_id


def poster_path(name):
    return os.path.join(db.poster_dir(), f"{name}.jpg")


def download_image(url, name):
    """Save an image URL as posters/<name>.jpg. Returns True on success."""
    try:
        resp = requests.get(url, timeout=TIMEOUT)
    except requests.RequestException:
        return False
    if not resp.ok or not resp.headers.get("content-type", "").startswith("image/") or len(resp.content) < 500:
        return False
    save_image_bytes(resp.content, name)
    return True


def save_image_bytes(data, name):
    os.makedirs(db.poster_dir(), exist_ok=True)
    with open(poster_path(name), "wb") as f:
        f.write(data)


# ---------------------------------------------------------------- TMDB poster fallback
# OMDb's poster links sometimes point at images IMDb has since replaced. TMDB's official
# API looks posters up by IMDb ID. Optional: needs a free key from themoviedb.org.

TMDB_FIND = "https://api.themoviedb.org/3/find/{}"
TMDB_IMG = "https://image.tmdb.org/t/p/w500{}"


def tmdb_key(conn):
    return os.environ.get("TMDB_API_KEY") or db.get_setting(conn, "tmdb_api_key")


def _tmdb_request(key, imdb_id):
    params = {"external_source": "imdb_id"}
    headers = {"Accept": "application/json"}
    if key.count(".") == 2:          # v4 read-access token (JWT)
        headers["Authorization"] = f"Bearer {key}"
    else:                            # v3 API key
        params["api_key"] = key
    return requests.get(TMDB_FIND.format(imdb_id), params=params, headers=headers, timeout=TIMEOUT)


TMDB_API = "https://api.themoviedb.org/3"


def _tmdb_get(key, path, **params):
    headers = {"Accept": "application/json"}
    if key.count(".") == 2:          # v4 read-access token (JWT)
        headers["Authorization"] = f"Bearer {key}"
    else:                            # v3 API key
        params["api_key"] = key
    try:
        resp = requests.get(TMDB_API + path, params=params, headers=headers, timeout=TIMEOUT)
    except requests.RequestException:
        return {}
    return _json(resp) if resp.ok else {}


def tmdb_candidates(key, title, year=None, kind=None, limit=5):
    """TMDB search (matches original and alternative titles too), with each result's IMDb ID.

    Returns [{imdb_id, tmdb_id, title, original_title, year, type, poster}]; results without an
    IMDb ID are left out.
    """
    if not key or not (title or "").strip():
        return []
    tv = kind == "series"
    params = {"query": title.strip()}
    if year:
        params["first_air_date_year" if tv else "year"] = year
    out = []
    for r in _tmdb_get(key, "/search/tv" if tv else "/search/movie", **params).get("results", [])[:limit]:
        imdb_id = _tmdb_get(key, f"/{'tv' if tv else 'movie'}/{r['id']}/external_ids").get("imdb_id")
        if not imdb_id:
            continue
        date = r.get("first_air_date" if tv else "release_date") or ""
        out.append({"imdb_id": imdb_id, "tmdb_id": r["id"], "type": "series" if tv else "movie",
                    "title": r.get("name" if tv else "title"), "original_title": r.get("original_name" if tv else "original_title"),
                    "year": date[:4] or None, "poster": TMDB_IMG.format(r["poster_path"]) if r.get("poster_path") else None})
    return out


def _tmdb_alt_titles(key, cand):
    tv = cand["type"] == "series"
    data = _tmdb_get(key, f"/{'tv' if tv else 'movie'}/{cand['tmdb_id']}/alternative_titles")
    return [t.get("title") for t in data.get("results" if tv else "titles", []) if t.get("title")]


def _match_via_tmdb(key, tmdb, title, year, kind, variants):
    """Find the film on TMDB, then fetch its OMDb record by IMDb ID. Returns (record or None, OMDb calls)."""
    calls = 0
    for cand in tmdb_candidates(tmdb, title, year, kind, limit=3):
        cy = _first_year(cand["year"])
        if year and cy and abs(cy - year) > 1:
            continue
        # TMDB's search is loose: the catalogued title must match one of the film's names.
        names = [n for n in (cand["title"], cand["original_title"]) if n]
        if any(head_match(n, variants, year, cy) for n in names):
            pass                          # "Beverly Hills Chihuahua 3" for "...: Viva la Fiesta!" (same year)
        elif max((_best_similarity(n, variants) for n in names), default=0) < MIN_SIMILARITY:
            names = _tmdb_alt_titles(tmdb, cand)
            if max((_best_similarity(n, variants) for n in names), default=0) < MIN_SIMILARITY:
                continue
        data = _call(key, i=cand["imdb_id"], plot="full") or tmdb_record(tmdb, cand["imdb_id"])
        calls += 1
        if data and cy and (_first_year(data.get("Year")) or 0) > cy + 1:
            data = {**data, "Year": str(cy), "_omdb_year": data.get("Year")}   # OMDb took a re-release date
        ry = _first_year((data or {}).get("Year"))
        if data and data.get("Type") in ACCEPTED_TYPES and (not year or not ry or abs(ry - year) <= 1):
            return data, calls
    return None, calls


_find_cache = {}


def _tmdb_find(key, imdb_id):
    """TMDB's /find answer for an IMDb ID ({} when it does not know it), None when TMDB cannot be reached.
    The last few answers are kept: saving a title asks for its year and its original title."""
    if imdb_id in _find_cache:
        return _find_cache[imdb_id]
    try:
        resp = _tmdb_request(key, imdb_id)
    except requests.RequestException:
        return None
    if not resp.ok and resp.status_code != 404:
        return None
    data = _json(resp) if resp.ok else {}
    if len(_find_cache) > 200:
        _find_cache.clear()
    _find_cache[imdb_id] = data
    return data


def tmdb_original(key, imdb_id):
    """(original title, original language code) of a film or series from TMDB: "Ada Apa dengan Cinta?", "id".
    ("", "") when TMDB does not know the IMDb ID, None when TMDB cannot be reached."""
    if not key or not imdb_id:
        return None
    data = _tmdb_find(key, imdb_id)
    if data is None:
        return None
    for group, field in (("movie_results", "original_title"), ("tv_results", "original_name")):
        for r in data.get(group, []):
            return (r.get(field) or "").strip(), (r.get("original_language") or "").strip()
    return "", ""


def fill_original(conn, imdb_id, key=None):
    """Store TMDB's original-language title of one title. False when TMDB could not be asked."""
    key = key or tmdb_key(conn)
    found = tmdb_original(key, imdb_id)
    if found is None:
        return False
    conn.execute("UPDATE titles SET original_title = ?, original_language = ?, original_checked_at = datetime('now') "
                 "WHERE imdb_id = ?", (found[0] or None, found[1] or None, imdb_id))
    return True


def fill_originals(conn, stop=None, pause=0.2):
    """Look up the original title of every title not asked about yet (once; new titles get it when saved).
    Returns how many were filled with a title."""
    key = tmdb_key(conn)
    if not key:
        return 0
    todo = [r[0] for r in conn.execute("SELECT imdb_id FROM titles WHERE original_checked_at IS NULL "
                                       "AND imdb_id LIKE 'tt%' AND COALESCE(type, '') != 'episode'")]
    filled = 0
    for imdb_id in todo:
        if stop and stop():
            break
        if not fill_original(conn, imdb_id, key):
            break                                   # TMDB not answering: try again next start
        conn.commit()
        filled += conn.execute("SELECT original_title IS NOT NULL FROM titles WHERE imdb_id = ?", (imdb_id,)).fetchone()[0]
        time.sleep(pause)
    return filled


def tmdb_year(key, imdb_id):
    """The first release year TMDB has for a film or series, by IMDb ID, or None."""
    if not key or not imdb_id:
        return None
    data = _tmdb_find(key, imdb_id) or {}
    for group, field in (("movie_results", "release_date"), ("tv_results", "first_air_date")):
        for r in data.get(group, []):
            y = _first_year(r.get(field))
            if y:
                return y
    return None


def tmdb_record(key, imdb_id):
    """An OMDb-shaped record built from TMDB, for titles OMDb does not have yet (new releases: OMDb lags behind
    IMDb by weeks). No IMDb rating, votes or Rotten Tomatoes score; "_source" is "TMDB". None when TMDB does not
    know the IMDb ID either."""
    if not key or not imdb_id:
        return None
    try:
        resp = _tmdb_request(key, imdb_id)
    except requests.RequestException:
        return None
    found = _json(resp) if resp.ok else {}
    hit, tv = None, False
    if found.get("movie_results"):
        hit = found["movie_results"][0]
    elif found.get("tv_results"):
        hit, tv = found["tv_results"][0], True
    if not hit:
        return None
    return tmdb_record_by_id(key, hit["id"], imdb_id, tv)


def tmdb_unlinked(key, imdb_id, title, year=None, kind=None, limit=6):
    """TMDB's films (or series) called `title`, offered for an IMDb ID that neither OMDb nor TMDB knows: each as a
    match candidate carrying the typed IMDb ID plus `tmdb_id` / `tmdb_type`. Results TMDB links to another IMDb ID
    are a different film and are left out."""
    out = []
    kinds = ["tv"] if kind == "series" else ["movie"] if kind in ("movie", "episode") else ["movie", "tv"]
    for k in kinds:
        params = {"query": title.strip()}
        res = _tmdb_get(key, f"/search/{k}", **params).get("results", [])
        if year:          # the right year first, without dropping the rest (a disc's year is often off)
            res.sort(key=lambda r: abs(int(((r.get("release_date") or r.get("first_air_date") or "0")[:4]) or 0) - int(year)))
        for r in res[:limit]:
            linked = _tmdb_get(key, f"/{k}/{r['id']}/external_ids").get("imdb_id")
            if linked and linked != imdb_id:
                continue
            date = r.get("first_air_date" if k == "tv" else "release_date") or ""
            name, orig = r.get("name" if k == "tv" else "title"), r.get("original_name" if k == "tv" else "original_title")
            out.append({"imdb_id": imdb_id, "tmdb_id": r["id"], "tmdb_type": k,
                        "title": name if not orig or orig == name else f"{name} / {orig}",
                        "year": date[:4] or None, "type": "series" if k == "tv" else "movie",
                        "poster": TMDB_IMG.format(r["poster_path"]) if r.get("poster_path") else None,
                        "via": "TMDB", "pair": True})
    return out


def tmdb_record_by_id(key, tmdb_id, imdb_id, tv=False):
    """The OMDb-shaped record of TMDB film (or series) `tmdb_id`, under the IMDb ID given."""
    d = _tmdb_get(key, f"/{'tv' if tv else 'movie'}/{tmdb_id}", append_to_response="credits")
    if not d:
        return None
    crew = (d.get("credits") or {}).get("crew") or []
    cast = (d.get("credits") or {}).get("cast") or []
    date = d.get("first_air_date" if tv else "release_date") or ""
    year = date[:4]
    if tv and year:
        last = (d.get("last_air_date") or "")[:4]
        year = f"{year}–" if d.get("in_production") else (f"{year}–{last}" if last and last != year else year)
    try:
        released = datetime.strptime(date, "%Y-%m-%d").strftime("%d %b %Y") if date else None
    except ValueError:
        released = None
    runtime = d.get("runtime") or ((d.get("episode_run_time") or [None])[0])
    names = lambda xs, n=4: ", ".join(dict.fromkeys(x for x in xs if x)) if xs else None
    directors = [c.get("name") for c in crew if c.get("job") == "Director"]
    if tv and not directors:
        directors = [c.get("name") for c in d.get("created_by") or []]
    return {
        "imdbID": imdb_id, "Title": d.get("name" if tv else "title"), "Year": year or None,
        "Type": "series" if tv else "movie", "Released": released,
        "Runtime": f"{runtime} min" if runtime else None,
        "Genre": names([g.get("name") for g in d.get("genres") or []]),
        "Director": names(directors[:3]),
        "Writer": names([c.get("name") for c in crew if c.get("department") == "Writing"][:3]),
        "Actors": names([c.get("name") for c in cast[:4]]),
        "Plot": d.get("overview") or None,
        "Language": names([l.get("english_name") for l in d.get("spoken_languages") or []]),
        "Country": names([c.get("name") for c in d.get("production_countries") or []]),
        "Poster": TMDB_IMG.format(d["poster_path"]) if d.get("poster_path") else None,
        "totalSeasons": str(d["number_of_seasons"]) if tv and d.get("number_of_seasons") else None,
        "Ratings": [], "_source": "TMDB", "_tmdb_id": d.get("id"), "_tmdb_type": "tv" if tv else "movie",
    }


def correct_year(data, tmdb):
    """OMDb sometimes gives a film the year of a re-release ("Shin Godzilla" 2016 comes back as 2025, from a 2025
    US release), while IMDb itself and TMDB say 2016. When TMDB's release year is earlier by more than a year,
    use it. Series keep OMDb's year range ("2019-2023")."""
    if not data or not tmdb or data.get("Type") != "movie" or data.get("_omdb_year"):
        return data
    oy = _first_year(data.get("Year"))
    ty = tmdb_year(tmdb, data.get("imdbID"))
    if oy and ty and oy - ty > 1:
        return {**data, "Year": str(ty), "_omdb_year": data.get("Year")}
    return data


def repair_years(conn):
    """Correct films saved with OMDb's re-release year (see correct_year): only those whose catalogued copies say an
    earlier year, so it is a handful of TMDB look-ups. Returns [(imdb_id, old year, new year)]."""
    tmdb = tmdb_key(conn)
    if not tmdb:
        return []
    rows = conn.execute(
        "SELECT DISTINCT t.imdb_id, t.year FROM titles t JOIN items i ON i.imdb_id = t.imdb_id "
        "WHERE t.type = 'movie' AND i.year IS NOT NULL AND CAST(substr(t.year, 1, 4) AS INTEGER) - i.year > 1").fetchall()
    fixed = []
    for r in rows:
        ty = tmdb_year(tmdb, r["imdb_id"])
        oy = _first_year(r["year"])
        if ty and oy and oy - ty > 1:
            conn.execute("UPDATE titles SET year = ? WHERE imdb_id = ?", (str(ty), r["imdb_id"]))
            fixed.append((r["imdb_id"], r["year"], ty))
    return fixed


def tmdb_poster_url(key, imdb_id):
    if not key:
        return None
    try:
        resp = _tmdb_request(key, imdb_id)
    except requests.RequestException:
        return None
    if not resp.ok:
        return None
    data = resp.json()
    for group in ("movie_results", "tv_results", "tv_episode_results", "tv_season_results"):
        for r in data.get(group, []):
            path = r.get("poster_path") or r.get("still_path")
            if path:
                return TMDB_IMG.format(path)
    return None


def test_tmdb_key(key):
    try:
        resp = _tmdb_request(key, "tt0111161")
    except requests.RequestException as e:
        raise OmdbError(f"Could not reach TMDB: {e}") from e
    if resp.status_code == 401:
        return False
    return resp.ok


def fetch_poster(conn, imdb_id, omdb_url=None):
    """Download a poster for a title, trying OMDb's link, then TMDB. Returns the URL used, or None."""
    if omdb_url and download_image(omdb_url, imdb_id):
        return omdb_url
    url = tmdb_poster_url(tmdb_key(conn), imdb_id)
    if url and download_image(url, imdb_id):
        return url
    return None


def missing_posters(conn):
    return [r["imdb_id"] for r in conn.execute(
        "SELECT DISTINCT t.imdb_id FROM titles t JOIN items i ON i.imdb_id = t.imdb_id "
        "WHERE t.poster_local = 0 OR t.poster_local IS NULL")]


def copies_sql(item):
    """WHERE part (with its parameters) for the other copies of an item: the same title and year, or for a series
    every season with the same title, whatever its year ("Andor" 2022 and 2025)."""
    if db.is_series(item["kind"]):
        return f"id != ? AND kind IN {db.SERIES_SQL} AND norm(title) = ?", [item["id"], db.norm(item["title"])]
    return "id != ? AND norm(title) = ? AND year IS ?", [item["id"], db.norm(item["title"]), item["year"]]


def link_item(conn, item_id, imdb_id, apply_to_copies=True, source="auto"):
    """Attach a title to an item and, optionally, to its copies (or the other seasons of a series) that are
    unmatched, or that carry the match this item had: a wrong match is fixed for all of them at once.
    Copies matched to something else are left alone."""
    item = conn.execute("SELECT id, title, year, kind, imdb_id FROM items WHERE id = ?", (item_id,)).fetchone()
    conn.execute(
        "UPDATE items SET imdb_id = ?, meta_status = 'matched', match_source = ?, "
        "updated_at = datetime('now') WHERE id = ?",
        (imdb_id, source, item_id),
    )
    if apply_to_copies and item:
        where, params = copies_sql(item)
        conn.execute(
            "UPDATE items SET imdb_id = ?, meta_status = 'matched', match_source = ?, "
            f"updated_at = datetime('now') WHERE {where} AND ("
            "  (imdb_id IS NULL AND meta_status IN ('pending', 'not_found')) OR "
            "  (? IS NOT NULL AND imdb_id = ?))",
            [imdb_id, source] + params + [item["imdb_id"], item["imdb_id"]],
        )


def fetch_for_item(conn, item_id):
    """Auto-match one item. Returns imdb_id or None (marks not_found)."""
    item = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    if not item:
        raise OmdbError("Item not found")
    data = find_match(api_key(conn), item["title"], item["year"], item["kind"], tmdb=tmdb_key(conn),
                      season=item["season"])
    if not data:
        conn.execute("UPDATE items SET meta_status = 'not_found', meta_tried_at = datetime('now') WHERE id = ?",
                     (item_id,))
        return None
    imdb_id = save_title(conn, data)
    link_item(conn, item_id, imdb_id)
    return imdb_id


def refresh_title(conn, imdb_id, tmdb_id=None, tmdb_type=None):
    """Fetch a title again; from TMDB when OMDb does not have it (yet). A title paired by hand with a TMDB entry
    that TMDB does not link to the IMDb ID (`tmdb_id`, or the one stored with it) is read from that entry."""
    data = _call(api_key(conn), i=imdb_id, plot="full") or tmdb_record(tmdb_key(conn), imdb_id)
    if not data:
        if not tmdb_id:
            r = conn.execute("SELECT raw_json FROM titles WHERE imdb_id = ?", (imdb_id,)).fetchone()
            try:
                old = json.loads(r["raw_json"]) if r and r["raw_json"] else {}
            except ValueError:
                old = {}
            tmdb_id, tmdb_type = old.get("_tmdb_id"), old.get("_tmdb_type")
        if tmdb_id and tmdb_key(conn):
            data = tmdb_record_by_id(tmdb_key(conn), int(tmdb_id), imdb_id, tmdb_type == "tv")
    if not data:
        raise OmdbError(f"{imdb_id} was found neither on OMDb nor on TMDB")
    return save_title(conn, data)


def _catalogue_twin(known, title, year):
    """The IMDb id of an already matched title in the catalogue with the same year and a nearly identical name
    ("Hannah Montana & Miley Cirus ..." for "... Cyrus ..."): 95% alike and the same numbers, so "Saw II" never
    takes "Saw III". None when there is none or two different ones."""
    if not year:
        return None
    n = db.norm(title)
    numbers = lambda t: re.findall(r"\d+|\b[ivxlc]+\b", t)        # digits and roman numerals must agree
    digits = numbers(n)
    hits = {imdb for k, imdb in known.get(year, ())
            if numbers(k) == digits and SequenceMatcher(None, n, k).ratio() >= 0.95}
    return hits.pop() if len(hits) == 1 else None


class BulkFetcher:
    """Background job that matches pending items, one title group at a time."""

    AUTO_KINDS = ("movie", "series", "anime", "short", "documentary", "music")     # concerts are on IMDb too
    # Titles without a match are tried again on a normal fetch once this many days have passed (matching
    # improves, and OMDb / TMDB add titles), or at once with retry_not_found.
    RETRY_AFTER_DAYS = 30
    WORKERS = 6           # titles looked up at the same time

    def __init__(self):
        self.lock = threading.Lock()
        self.thread = None
        self.stop_flag = threading.Event()
        self.state = {"running": False, "job": "", "done": 0, "matched": 0, "not_found": 0,
                      "total": 0, "message": "", "current": ""}

    def status(self):
        with self.lock:
            return dict(self.state)

    def start(self, drive=None, retry_not_found=False, only_ids=None):
        return self._launch("info", self._run, drive, retry_not_found, only_ids)

    def start_posters(self):
        return self._launch("posters", self._run_posters)

    def _launch(self, job, target, *args):
        with self.lock:
            if self.state["running"]:
                return False
            self.stop_flag.clear()
            self.state = {"running": True, "job": job, "done": 0, "matched": 0, "not_found": 0,
                          "total": 0, "message": "Starting…", "current": ""}
        self.thread = threading.Thread(target=target, args=args, daemon=True)
        self.thread.start()
        return True

    def _run_posters(self):
        """Retry posters for every matched title that has none saved."""
        try:
            with db.connect() as conn:
                todo = [(r["imdb_id"], r["title"], r["poster_url"]) for r in conn.execute(
                    "SELECT imdb_id, title, poster_url FROM titles WHERE imdb_id IN "
                    f"({','.join('?' * len(ids))})", ids)] if (ids := missing_posters(conn)) else []
                has_tmdb = bool(tmdb_key(conn))
            self._set(total=len(todo), message="Downloading posters…")
            for imdb_id, title, url in todo:
                if self.stop_flag.is_set():
                    self._set(message="Stopped.")
                    break
                self._set(current=title or imdb_id)
                with db.connect() as conn:
                    got = fetch_poster(conn, imdb_id, url)
                    if got:
                        conn.execute("UPDATE titles SET poster_url = ?, poster_local = 1 WHERE imdb_id = ?",
                                     (got, imdb_id))
                with self.lock:
                    self.state["matched" if got else "not_found"] += 1
                    self.state["done"] += 1
            else:
                left = self.state["not_found"]
                self._set(message="Finished." + (
                    f" {left} {'title still has' if left == 1 else 'titles still have'} no poster." + (
                        "" if has_tmdb else " Add a TMDB key in Settings to look them up there too.")
                    if left else ""))
        except Exception as e:
            self._set(message=f"Stopped by an unexpected error: {e!r}")
        finally:
            self._set(running=False, current="")

    def stop(self):
        self.stop_flag.set()

    def _set(self, **kw):
        with self.lock:
            self.state.update(kw)

    def _run(self, drive, retry_not_found, only_ids=None):
        try:
            with db.connect() as conn:
                key = api_key(conn)
                tkey = tmdb_key(conn)
                if not key:
                    raise OmdbError("No OMDb API key set. Add one in Settings.")
                sql = (
                    "SELECT MIN(id) AS id, title, year, kind, MAX(season) AS season FROM items "
                    "WHERE (meta_status = 'pending' OR (meta_status = 'not_found' AND (? OR meta_tried_at IS NULL "
                    "  OR meta_tried_at < datetime('now', ?)))) "
                    f"AND kind IN ({','.join('?' * len(self.AUTO_KINDS))})"
                )
                params = [1 if retry_not_found else 0, f"-{self.RETRY_AFTER_DAYS} days"] + list(self.AUTO_KINDS)
                if drive:
                    sql += " AND drive = ?"
                    params.append(drive)
                if only_ids:
                    sql += f" AND id IN ({','.join('?' * len(only_ids))})"
                    params += list(only_ids)
                sql += " GROUP BY norm(title), year ORDER BY title"
                groups = conn.execute(sql, params).fetchall()
            self._set(total=len(groups), message="Fetching…")

            # Several titles are looked up at once: nearly all the time is spent waiting for OMDb and TMDB.
            # Results are saved here, one at a time; Stop lets the lookups already started finish.
            from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
            pool = ThreadPoolExecutor(self.WORKERS)
            todo, running = iter(groups), {}

            known = self._matched_by_year()

            def submit_next():
                while True:
                    g = next(todo, None)
                    if g is None or self.stop_flag.is_set():
                        return
                    twin = _catalogue_twin(known, g["title"], g["year"])
                    if not twin:
                        break
                    with db.connect() as conn:       # a copy already matched under a near-identical name: no lookup
                        link_item(conn, g["id"], twin)
                    with self.lock:
                        self.state["matched"] += 1
                        self.state["done"] += 1
                running[pool.submit(find_match, key, g["title"], g["year"], g["kind"], tmdb=tkey,
                                    season=g["season"])] = g
                self._set(current=g["title"])

            try:
                for _ in range(self.WORKERS):
                    submit_next()
                while running:
                    finished, _ = wait(running, return_when=FIRST_COMPLETED)
                    for f in finished:
                        g = running.pop(f)
                        self._save_result(g, f.result())
                        submit_next()
            finally:
                pool.shutdown(wait=False, cancel_futures=True)
            if not self.stop_flag.is_set():
                self._fetch_episodes(key, drive, only_ids)
            if not self.stop_flag.is_set() and not db.in_vault():
                self._set(message="Updating IMDb ratings…", current="")
                import imdbratings              # OMDb's ratings are often missing or old: IMDb's own file
                imdbratings.refresh(always_apply=True)
            self._set(message="Stopped." if self.stop_flag.is_set() else "Finished.")
            try:                     # newly matched films may fulfil wishes
                import wishlist
                with db.connect() as conn:
                    wishlist.prune(conn)
            except Exception:
                pass
        except QuotaExceeded as e:
            self._set(message=f"Stopped: OMDb's request limit was reached ({e}). Start again later; progress is saved.")
        except OmdbError as e:
            self._set(message=f"Stopped: {e}")
        except Exception as e:  # keep the server alive, report the problem
            self._set(message=f"Stopped by an unexpected error: {e!r}")
        finally:
            self._set(running=False, current="")

    def _fetch_episodes(self, key, drive, only_ids):
        """Episode titles and ratings for every matched series season not looked up yet (one OMDb request
        per season). Counted in the same progress as the titles."""
        import episodes
        with db.connect() as conn:
            todo = episodes.seasons_to_fetch(conn, drive, only_ids)
        if not todo:
            return
        with self.lock:
            self.state["total"] += len(todo)
            self.state["message"] = "Fetching episode ratings…"
        for imdb_id, season, title in todo:
            if self.stop_flag.is_set():
                return
            self._set(current=f"{title} season {season}")
            with db.connect() as conn:
                found = episodes.fetch_season(conn, key, imdb_id, season)
            with self.lock:
                self.state["matched" if found else "not_found"] += 1
                self.state["done"] += 1

    @staticmethod
    def _matched_by_year():
        """{year: [(norm title, imdb id)]} of the catalogue's matched titles, for _catalogue_twin."""
        out = {}
        with db.connect() as conn:
            for r in conn.execute("SELECT DISTINCT norm(title) AS n, year, imdb_id FROM items "
                                  "WHERE imdb_id IS NOT NULL AND year IS NOT NULL AND meta_status = 'matched'"):
                out.setdefault(r["year"], []).append((r["n"], r["imdb_id"]))
        return out

    def _save_result(self, g, data):
        """Record one title's lookup: its match, or no match (tried now)."""
        with db.connect() as conn:
            if data:
                imdb_id = save_title(conn, data)
                link_item(conn, g["id"], imdb_id)
                with self.lock:
                    self.state["matched"] += 1
            else:
                conn.execute(
                    "UPDATE items SET meta_status = 'not_found', meta_tried_at = datetime('now') "
                    "WHERE imdb_id IS NULL AND meta_status IN ('pending','not_found') "
                    "AND norm(title) = ? AND year IS ?",
                    (db.norm(g["title"]), g["year"]),
                )
                with self.lock:
                    self.state["not_found"] += 1
        with self.lock:
            self.state["done"] += 1


bulk = BulkFetcher()
