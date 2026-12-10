# CineVault
Digital Movie Catalogue: a local web app that records which movies, series and shorts you own,
and which hard drive each one is on. It fetches movie information and ratings from IMDb,
Rotten Tomatoes and Metacritic.

## Setup (Windows)

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python importer.py "DivX Movies.xlsx"   # import the HDD and Series sheets
.venv\Scripts\python app.py
```

Then open http://127.0.0.1:5000.

To use it from other devices on your network (for example when it runs on an always-on PC), start it with:

```powershell
py app.py --host 0.0.0.0 --allow-remote
```

and open `http://<that computer's name or IP>:5000`. Allow TCP port 5000 in the firewall (Windows Firewall or
your antivirus's firewall). `--allow-remote` (old name `--allow-remote-scan`) lets those devices scan the
server's folders and update or restart the server; leave it out to keep those to the server itself.

## Updating

**Settings → Server → Update and restart server** runs `git pull`, installs new libraries if `requirements.txt`
changed, and restarts CineVault when the code changed. The page reloads by itself once the server is back.
**Restart server** restarts without updating. Your catalogue (`data/`) is never touched by an update.

This works because `py app.py` starts a small supervisor that runs the server as a child process and starts it
again when it asks for a restart. Stopping the supervisor (Ctrl+C, or ending the scheduled task) stops the server
too. `--no-supervisor` runs the server directly, without the restart ability.

## Movie information and ratings

IMDb has no free public API, so CineVault uses [OMDb](https://www.omdbapi.com/apikey.aspx),
which serves IMDb data. One lookup returns the plot, cast, poster, IMDb rating, Rotten Tomatoes score
and Metascore. Get a free key (1,000 lookups a day) and paste it in **Settings**, or set the
`OMDB_API_KEY` environment variable.

- **Settings → Fetch movie information** matches the whole catalogue in the background. Copies of the
  same title share one lookup. If the daily limit is reached it stops, and you can resume the next day.
- On any title, use **Find match** to search IMDb by hand (or paste a `tt…` ID) when the automatic match
  fails or picks the wrong film.
- Posters are downloaded along with the information and saved in `data/posters/`, so the catalogue keeps
  working offline. Some of OMDb's poster links are out of date. For those, CineVault can find the current poster
  on [TMDB](https://www.themoviedb.org/settings/api) by IMDb ID. This is optional: add a free TMDB key in **Settings**
  or set `TMDB_API_KEY`. **Settings → Download missing posters** retries every title that has no poster yet.
- **Change poster** (click the poster on a title's page) sets any poster from an image link or an uploaded file.
  It works for items with no IMDb match too, such as demo or music packs.

## Features

- **Home**: totals, drive usage, highest-rated and recently added titles.
- **Library**: poster grid or table, search across title, collection, director and cast, with filters for
  kind, drive, quality, 3D/edition, collection, genre, decade, IMDb and Rotten Tomatoes ratings.
- **Drives**: capacity, used and free space per drive, and the drive's contents. Over-full drives show in red.
  Switch to **Manage** to maintain the HDD list:
  - Add, edit, rename or delete drives. Renaming updates the drive's titles and its "Move to …" action plans.
  - Record each drive's brand, model, serial number, purchase date, location and notes.
  - Set a status: Active, Spare, Retired or Failed. Retired and failed drives are not counted in the total capacity.
  - **Move titles** moves every title on a drive to another drive, for example after copying an old drive onto a new one.
    It can mark the old drive Retired as it does so.
  - Deleting a drive that still holds titles first moves them to a drive you choose.
- **Collections**: the `[PACK]` groups from the spreadsheet.
- **Duplicates**: titles you own on more than one drive, with the space you could free.
- **Edit**: add, edit and delete titles. The Library's table view works like a spreadsheet: click a column title
  to sort, double-click a cell to edit it, and tick rows to move them to another drive (which also clears their
  "Move to …" action plan) or delete them.
- **Scan folder**: read a folder or a whole disk and record its contents on a drive. Each sub-folder (and each video
  file directly in the folder) becomes one title; a "[PACK] Name" folder becomes a collection. A series folder
  ("Angel S01-05", season sub-folders, or episode-numbered files like S01E01, 1x01, E01) becomes one entry per
  season with its episode range; season 0 is "Specials" and leftovers next to numbered seasons are "Extras". Title, year, quality,
  edition (3D, TrueHD, WebRip) and size are read from the names. A confirmation page lists everything found, shows
  which titles are already in the catalogue, and lets you fix titles, untick rows and choose the drive before
  anything is recorded. Scanning only works from the computer running CineVault (start it with
  `--allow-remote` to allow it from other machines).
- **Rescan drive** (on a drive's page): scan the drive again to bring its list up to date. The confirmation page
  shows what is new, what changed (size, quality, edition, episodes) and what is no longer on the drive. Titles
  found again keep their IMDb info, poster, collection, action plan, notes and catalogue title; only their file
  details are refreshed. Titles no longer found are removed only if you leave them ticked. If the folder turns out
  empty or unreachable, nothing is changed.
- **Export**: download the catalogue, with ratings, as an Excel file.

## Re-importing the spreadsheet

```powershell
.venv\Scripts\python importer.py "DivX Movies.xlsx" --replace
```

Without `--replace`, the importer imports only sheets not imported yet, so adding a sheet to an existing catalogue
is just `importer.py "DivX Movies.xlsx"`. With `--replace` it replaces the items that came from the sheets.
IMDb matches are kept. Titles added in the app or by folder scan are not touched. `--only hdd` or `--only series`
limits it to one sheet.

Two sheets are imported:

- **HDD**: titles on hard drives.
- **Series**: series seasons on numbered discs (Disc ID `S001`...). Each row is one disc's part of a season, with its
  episode range. The discs are listed under **Drives → Discs**, separate from the hard drives.

## Files

| File | Purpose |
| --- | --- |
| `app.py` | Flask server and JSON API |
| `db.py` | SQLite schema and helpers (`data/cinevault.db`) |
| `importer.py` | Excel importer (HDD and Series sheets) |
| `metadata.py` | OMDb client and background bulk fetcher |
| `scanner.py` | Folder scanner: detects titles and guesses their details from folder and file names |
| `static/` | Front end (plain HTML, CSS and JavaScript, no build step) |
| `logo.jpeg` | Sidebar logo, served as-is. Replace the file to change it. `static/favicon.png` is the emblem cropped from it. |
