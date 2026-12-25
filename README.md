# CineVault

A local web app that catalogues the movies, series and shorts on your hard drives: which title is on which drive,
with IMDb and Rotten Tomatoes information, posters, subtitles and episode lists. It scans your drives to build the
catalogue, keeps it up to date, helps you organise franchises and series across drives, and can stream your films
to a phone or Chromecast at home.

Everything runs on your own computer: a Flask server with a SQLite database and a plain JavaScript front end.
Nothing is uploaded anywhere; movie information comes from the official OMDb and TMDB APIs.

![Library](docs/screenshots/library.png)

## Contents

- [Setup](#setup)
- [Running it on a home server](#running-it-on-a-home-server)
- [Updating](#updating)
- [Movie information and posters](#movie-information-and-posters)
- [Features](#features)
- [Importing a spreadsheet](#importing-a-spreadsheet)
- [Files](#files)

## Setup

Requires Python 3.12 or newer (developed on 3.14) on Windows. Most features work on other systems; disk health and
opening Explorer are Windows only.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python app.py
```

Then open http://127.0.0.1:5000 and use **Scan drive** to read your first drive.

| Option / variable | Meaning |
| --- | --- |
| `--host`, `CINEVAULT_HOST` | Address to listen on (default `127.0.0.1`) |
| `--port`, `CINEVAULT_PORT` | Port (default `5000`) |
| `--allow-remote`, `CINEVAULT_ALLOW_REMOTE_SCAN=1` | Let other computers scan folders and update or restart the server |
| `CINEVAULT_DATA` | Data folder (default `data/`): the database and posters |
| `OMDB_API_KEY`, `TMDB_API_KEY`, `OPENSUBTITLES_API_KEY` | API keys (they can also be saved in **Settings**) |

Command-line options override the environment variables.

## Running it on a home server

To use CineVault from every device at home, run it on an always-on PC:

```powershell
py app.py --host 0.0.0.0 --allow-remote
```

and open `http://<that computer's name or IP>:5000`. Allow the port in the firewall. Without `--allow-remote`,
anything that reads or changes files (scanning, renaming, moving, deleting, streaming) only works in a browser on
the server itself.

To start it at log-on without a window, create a scheduled task that runs `pyw app.py --host 0.0.0.0 --allow-remote`
with highest privileges (needed for the SMART disk health readings). Started without a console, CineVault writes its
messages to `data/cinevault.log`.

## Updating

**Settings → Server → Update** runs `git pull`, installs new libraries when `requirements.txt` changed, and restarts
the server. **Restart** restarts without updating. **Change log** lists the changes by day, and can check what an
update would bring before you run it. Your catalogue (`data/`) is never touched by an update.

This works because `app.py` is a small supervisor that runs the server as a child process and starts it again when
it asks to restart. `--no-supervisor` runs the server directly. While files are being moved, a restart or update
asks first, because it would interrupt the copy (an interrupted move carries on later).

## Movie information and posters

CineVault uses [OMDb](https://www.omdbapi.com/apikey.aspx) (IMDb data: plot, cast, IMDb rating, Rotten Tomatoes
score, Metascore) and, optionally, [TMDB](https://www.themoviedb.org/settings/api) (posters, original titles,
franchises, films not on OMDb yet). Paste the keys in **Settings**. OMDb's free key allows 1,000 look-ups a day;
the fetch stops at the limit and carries on the next day.

- **Fetch movie info** (Settings, or a drive's page) matches the catalogue in the background, several titles at once.
  Progress shows in the top bar on every page, with a Stop button. Copies of one title share a look-up, and titles
  not found are tried again after 30 days.
- Matching handles years that are one off, titles in two scripts ("Love is Love 望夫成龙"), titles without their
  subtitle, re-release years, brand-new films that only TMDB knows, and anime (series first when there is a season).
- **Doubtful matches** (Review page) lists matches worth a second look side by side, with the likely-correct ones
  ticked, so you can confirm many at once. **Match…** on a title searches by hand or takes a pasted IMDb ID;
  **Remove the match** stops look-ups for home videos and demos.
- Posters are saved in `data/posters/`, so the catalogue works offline. **Change poster** sets any image.
- Original titles come from TMDB and are shown and searchable ("Original title: … (Korean)").

## Features

### Home

![Home](docs/screenshots/home.png)

### Library

- Poster grid or spreadsheet-like table. Search across title, original title, collection, director and cast; paste
  an IMDb ID or link to find what is matched to it.
- Filters for kind (movie, series, anime, short, documentary, music), drive, quality, edition (3D, TrueHD, UHD,
  WebRip), language, subtitles, collection, genre, decade and ratings.
- All seasons of a series are one row; all copies of a film are one poster card listing each copy.
- Titles on a drive that is connected right now get a green frame.
- The table edits like a spreadsheet: sort by any column, double-click a cell to edit, tick rows to move them to
  another drive, set their kind or movie-info status, or delete them (catalogue only).
- Export the catalogue, with ratings, to Excel.
- Back up the database (optionally with the posters) from Settings, and download, restore or delete backups.

![Library table](docs/screenshots/table.png)

### Title window

![Title window](docs/screenshots/title.png)

- IMDb details, ratings, poster, original title, the copies on other drives and what a folder scan found.
- **Open folder** opens the title's folder in Explorer on the drive's current letter, and **Play in VLC** starts the
  film or the season's episodes (or downloads a playlist on another computer).
- **Episodes** of a season: the files on disk with their quality and subtitles, next to IMDb's episode list with
  ratings; missing episodes and odd qualities are highlighted.
- **Find subtitles** searches OpenSubtitles.com by IMDb ID and file hash, ranks the results by how well they fit the
  file (hash match, release group, source, frame rate), saves the chosen one next to the video, checks its length
  against the film's running time, and can remove it again.

### Drives

- Capacity, used and free space per drive, drive brand, model, serial number, purchase date, location and status
  (Active, Spare, Retired, Failed). Connected drives show in green.
- Each drive gets a small hidden tag file at its root, so CineVault recognises it on any drive letter or network share.
- **Disk health** (Edit drive): Windows' own health status and, when [smartmontools](https://www.smartmontools.org/)
  is installed, SMART readings (reallocated and pending sectors, temperature, power-on hours) with a verdict and
  what changed since the last check. It fills in the brand, model, serial and purchase date it can work out.
- Discs (numbered DVDs) are listed separately from hard drives.

### Scan drive

- Pick one of your drives and CineVault reads all of it again from its root: every title's files, sizes, quality,
  edition, language and subtitles. A confirmation page shows what is new, what changed and what is no longer
  there; nothing changes until you confirm. Titles found again keep their IMDb match, poster, collection and notes.
- A new drive is scanned from a folder you choose and recorded under a new drive label.
- Names are read carefully: `Title [Year]`, release names, `[PACK]` collections, numbered packs, series folders
  (season sub-folders, `S01E01`, `1x01`, `E01`), category folders ("Movies", "1080p TrueHD"), disc images
  (ISO, NRG), performer-year-title music videos, language codes and `NoSub`.
- Subtitles are checked inside MKV and MP4 files (CineVault's own header readers, no ffprobe needed) and as files
  next to the video.
- Scans run in the background with a progress bar and a Stop button. A scan also removes films from the Wish List
  once you own them.

### Duplicates

![Duplicates](docs/screenshots/duplicates.png)

- Titles you own more than once, grouped by IMDb ID and version (3D, UHD, TrueHD and regular copies are different
  versions; 1080p and 720p of the same version are duplicates), with the space you could free.
- **Delete files** deletes the files of one copy for good, after checking that the copy you keep is really there
  and that the folder holds nothing else that is catalogued.

### Organize

![Organize](docs/screenshots/organize.png)

- Finds franchises (TMDB collections), series and title families spread over several drives, one resolution at a
  time, and plans moves that bring each group onto one drive, taking free space into account (it can also move
  unrelated titles to make room). 3D, TrueHD and UHD copies are left where they are.
- Shows which moves can be done now (both drives connected) and which drives to connect for the rest.
- **Move files** copies each title to the target drive, into the folder where the rest of its group already is,
  checks the copy (size plus hashes of pieces spread through every file), records the new location and then
  deletes the original. One title at a time in the background, with speed and time left; the Moves page lists
  the queue, and waiting titles can be cancelled. A stopped or interrupted move carries on where it left off.
- Bringing a franchise together fills in its collection name.

### Extra tools

![Extra tools](docs/screenshots/tools.png)

- **Update Collection**: sets the franchise name as the collection of films that are together on one drive, with
  the option to include the same films elsewhere (other drives, 3D, UHD). Undo is available.
- **Missing films**: per franchise you own films of, the TMDB films you do not have in any version (unreleased
  films are left out). Add any of them to the Wish List.
- **Wish List**: films to look for, each with the drive to put it on so its franchise stays together (resolution,
  folder and free space), filterable by that drive. Copy one title or the whole list for searching. A film leaves
  the list by itself once a scan finds it.
- **Renamer**: renames folders to `Title [Year]` plus tags (3D, TrueHD, 2160p, WebR), with undo.
- **IMDb folder names**: renames matched folders to IMDb's title and year, keeping their tags, with undo.
- **IMDb titles**: sets IMDb's title and year on catalogue entries that differ, with undo.
- **Subtitle check**: which titles in a folder have English subtitles, inside the file or next to it.
- **Sync from server**: makes this computer's catalogue a copy of another CineVault's (database and posters),
  keeping a backup of the old database. Video files are never copied.

Tools that change files on disk show a pulsing red frame.

![Missing films](docs/screenshots/missing.png)

![Wish List](docs/screenshots/wishlist.png)

### Phone page

Open `/m/` on a phone (Android or iPhone; it can be added to the home screen):

- Browse the titles on connected drives by kind, genre and rating.
- Play in the browser when the phone supports the file, in VLC otherwise, or cast to a Chromecast; subtitles from
  files next to the video or from text tracks inside MKV files are converted on the fly.
- Download films with their subtitles and poster into the phone for offline viewing; downloads pause and resume.
- Playback positions are remembered.

Casting and downloads need the page over HTTPS, for example through
[Tailscale](https://tailscale.com/kb/1242/tailscale-serve) (`tailscale serve`) in front of the server. Nothing is
transcoded: what neither the phone nor the Chromecast can play is handed to VLC.

## Importing a spreadsheet

`importer.py` imports an existing Excel catalogue with an **HDD** sheet (titles per hard drive) and a **Series**
sheet (series seasons on numbered discs):

```powershell
.venv\Scripts\python importer.py "My Movies.xlsx"             # sheets not imported yet
.venv\Scripts\python importer.py "My Movies.xlsx" --replace   # replace the rows from the sheets, keeping IMDb matches
.venv\Scripts\python importer.py "My Movies.xlsx" --only hdd  # one sheet only (hdd or series)
```

Titles added in the app or by a scan are never touched by an import.

## Files

| File | Purpose |
| --- | --- |
| `app.py` | Supervisor, Flask server and the JSON API, Excel export |
| `db.py` | SQLite schema and migrations |
| `scanner.py` | Folder scanner: finds titles and reads their details from names |
| `metadata.py` | OMDb / TMDB client, matching, posters, background fetch |
| `episodes.py` | Episode files of a season and IMDb's episode list |
| `subtitles.py` | Subtitle check inside MKV / MP4 and next to videos |
| `subsearch.py` | OpenSubtitles.com search and download |
| `organize.py` | Organize plans, Update Collection and Missing films |
| `mover.py` | Moving files between drives with a hash check |
| `filedelete.py` | Deleting a duplicate copy's files safely |
| `wishlist.py` | Wish List |
| `drivetag.py` | Drive tag files and finding where a drive is mounted now |
| `health.py` | Disk health (Windows storage API and smartctl) |
| `renamer.py` | Renamer, IMDb folder names, IMDb titles |
| `stream.py` | Phone page: codecs, what plays where, subtitles, streaming |
| `sync.py` | Sync from another CineVault server |
| `importer.py` | Excel importer |
| `static/` | Front end (plain HTML, CSS and JavaScript, no build step); `static/m/` is the phone page |
| `data/` | Your catalogue: `cinevault.db` and `posters/` (not in git) |
