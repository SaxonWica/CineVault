# CineVault

A local web app that catalogues the movies, series and shorts on the user's hard drives (which title is on
which drive), with IMDb / Rotten Tomatoes info and posters. It replaces the HDD sheet of `DivX Movies.xlsx`.

## Run

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python importer.py "DivX Movies.xlsx"   # first import of the HDD sheet (--replace to re-import)
.venv\Scripts\python app.py                           # http://127.0.0.1:5000
py app.py --host 0.0.0.0 --allow-remote-scan          # on the home server (saxonnuc), reachable from the network
```

Environment variables: `CINEVAULT_DATA` (data folder, default `data/`), `CINEVAULT_HOST`, `CINEVAULT_PORT`,
`OMDB_API_KEY`, `TMDB_API_KEY` (keys can also be saved in Settings, stored in the `settings` table),
`CINEVAULT_ALLOW_REMOTE_SCAN=1` (allow folder scanning from other machines).

Command-line options `--host`, `--port` and `--allow-remote-scan` override those variables.

The user runs it on saxonnuc (Windows, Bitdefender) with the python.org Python and no virtual environment:
Bitdefender quarantined pip's generated `.exe` launchers and other files, so use `py -m pip`, never `pip.exe`
or `flask.exe`, and pass settings as command-line options rather than environment variables.

There is no build step and no test suite. Python 3.14, Flask, openpyxl, requests; plain JS front end.

## Layout

| File | Role |
| --- | --- |
| `app.py` | Flask server and the whole JSON API (`/api/...`), plus Excel export |
| `db.py` | SQLite schema (`drives`, `titles`, `items`, `settings`), migrations in `init_db()`, `norm()` |
| `importer.py` | Reads the HDD sheet; items get `source='HDD'` |
| `metadata.py` | OMDb client, title matching, poster download (OMDb link, then TMDB), `BulkFetcher` thread |
| `scanner.py` | Folder scan: detects titles and guesses title/year/quality/edition from names |
| `static/app.js` | Single-page app, hash routing (`#/library`, `#/drive/<label>`, `#/scan`, ...) |
| `static/style.css` | Dark theme, accent `#f0b44c` |
| `data/` | `cinevault.db` and `posters/` (git-ignored; the user's real catalogue) |

## Data model essentials

- `items` is one physical copy on one drive. `titles` is IMDb data keyed by `imdb_id`; several items can share one.
- `items.meta_status`: `pending`, `matched`, `not_found`, `ignored`. `match_source='manual'` marks hand-made
  matches; the re-check of doubtful matches never touches those.
- `items.source`: `HDD` (spreadsheet), `scan` (folder scan) or app-added. `importer.py --replace` deletes and
  re-inserts only `source='HDD'` rows, keeping IMDb matches by (norm title, year).
- The edition lives in `remark` (`3D-HALFSBS`, `3D-OVERUNDER`, `TrueHD`, `TrueHD Atmos`, `WebRip`, `DVD5`...).
  Quality is in `quality` (`2160p` = UltraHD).
- Duplicates (`/api/duplicates`) group by IMDb id or norm(title)+year **and version**: 3D, UHD (2160p),
  TrueHD and regular copies are separate versions and not duplicates of each other. Different resolutions of
  the same version (1080p vs 720p) are duplicates, as the user wants.
- Deleting an item only removes the catalogue entry, never files on disk.

## Conventions

- UI text and messages are plain, specific English; sizes use decimal units (`fmtBytes`).
- New item columns: add to `db.py` schema and to the `ALTER TABLE` migration in `init_db()`, then to
  `ITEM_FIELDS` / `LIST_COLS` in `app.py`.
- Front-end helpers to reuse: `api`, `toast`, `modal`, `esc`, `fmtBytes`, `mountBulkbar` (move/delete bar for
  table views), `SHEET_COLS` (library table columns), `posterHtml`.
- Metadata comes from OMDb and TMDB official APIs only. Do not scrape IMDb or Rotten Tomatoes pages.
  OMDb's free key allows 1,000 lookups a day; the bulk fetcher stops when the quota is reached.

## Testing changes

- Never test writes against `data/cinevault.db`. Copy it and point `CINEVAULT_DATA` at the copy, then use the
  Flask test client: `CINEVAULT_DATA=<copy dir> .venv/Scripts/python -c "import app; c = app.app.test_client(); ..."`.
- Set `PYTHONIOENCODING=utf-8` when printing titles (the Windows console is cp1252).
- Visual checks: headless Edge,
  `msedge --headless=new --window-size=1400,800 --virtual-time-budget=6000 --screenshot=<png> "http://127.0.0.1:5000/#/library"`.
  To drive a page (fill a field, click), write a temporary `static/_t.html` copy of `index.html` with a script
  appended, screenshot it, then delete it.
- Syntax-check the front end with `node -e "new Function(require('fs').readFileSync('static/app.js','utf8'))"`.
- Restart `app.py` after Python changes; a restart stops any running bulk fetch (progress is saved per title).
- UNC paths such as `\\saxonnuc\downloader\...` lose a leading backslash when passed through the Bash tool;
  put them in a script file instead.
