# CineVault

A local web app that catalogues the movies, series and shorts on the user's hard drives (which title is on
which drive), with IMDb / Rotten Tomatoes info and posters. It replaces the HDD sheet of `DivX Movies.xlsx`.

## Run

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python importer.py "DivX Movies.xlsx"   # import sheets not imported yet (--replace, --only hdd|series)
.venv\Scripts\python app.py                           # http://127.0.0.1:5000
py app.py --host 0.0.0.0 --allow-remote               # on the home server (saxonnuc), reachable from the network
```

Environment variables: `CINEVAULT_DATA` (data folder, default `data/`), `CINEVAULT_HOST`, `CINEVAULT_PORT`,
`OMDB_API_KEY`, `TMDB_API_KEY`, `OPENSUBTITLES_API_KEY` (keys can also be saved in Settings, stored in the `settings` table),
`CINEVAULT_ALLOW_REMOTE_SCAN=1` (allow folder scanning and server update/restart from other machines).

Command-line options `--host`, `--port` and `--allow-remote` (alias `--allow-remote-scan`) override those variables.

`python app.py` is a supervisor: it runs the server as a child process (`CINEVAULT_SUPERVISED=1`) and starts it
again when the child exits with code 75. Settings → Server uses that: `/api/system/update` runs `git pull --ff-only`
(plus `py -m pip install` when requirements.txt changed) and restarts; `/api/system/restart` just restarts. The
child exits when the supervisor dies. Settings → Server → Change log (`/api/system/changelog`) lists `git log` by day with build
numbers; `check=1` runs `git fetch` and lists what an update would bring (`pending`). `run_cmd` decodes output as UTF-8. `--no-supervisor` runs the server directly. While Organize → Move files runs, restart and update answer 409 with the
move (`_move_running`) and the page asks first ("… anyway" posts `force`); an update that finds a move started meanwhile
does not restart. When testing a restart, kill only
the test server's processes, never the user's.

The user runs it on saxonnuc (Windows, Bitdefender) with the python.org Python and no virtual environment:
Bitdefender quarantined pip's generated `.exe` launchers and other files, so use `py -m pip`, never `pip.exe`
or `flask.exe`, and pass settings as command-line options rather than environment variables.

On saxonnuc a scheduled task (`CineVault`, at log-on, highest privileges, so smartctl can read SMART) starts
`pyw C:\CineVault\app.py --host 0.0.0.0 --allow-remote` without a window. Started windowless, `app.py` writes its
messages (not request lines) to `data/cinevault.log` (`log_to_file_without_console`; over 5 MB -> `.log.old`).

There is no build step and no test suite. Python 3.14, Flask, openpyxl, requests; plain JS front end.

## Layout

| File | Role |
| --- | --- |
| `app.py` | Flask server and the whole JSON API (`/api/...`), plus Excel export |
| `db.py` | SQLite schema (`drives`, `titles`, `items`, `settings`), migrations in `init_db()`, `norm()` |
| `importer.py` | Reads the HDD sheet (`source='HDD'`) and Series sheet (`source='Series'`, discs) |
| `metadata.py` | OMDb client, title matching, poster download (OMDb link, then TMDB), `BulkFetcher` thread |
| `imdbratings.py` | IMDb ratings and votes from IMDb's official daily `title.ratings.tsv.gz` (OMDb's are often missing or old) |
| `scanner.py` | Folder scan: detects titles and guesses title/year/quality/edition from names |
| `organize.py` | Organize page: groups franchises/series spread over drives and plans moves; TMDB franchise look-up job |
| `drivetag.py` | CineVault-drive.json at each disk root: recognise a disk on any letter, find a title's folder now |
| `health.py` | Disk health for Edit drive: share -> local folder -> volume -> physical disk; Windows storage API plus smartctl when installed |
| `renamer.py` | Extra tools → Renamer: suggests `Title [Year] <tag>` folder names, TMDB check, rename and undo |
| `stream.py` | Phone page: codecs from file headers, what plays where (phone, Chromecast, VLC), SRT -> WebVTT, home addresses |
| `static/m/` | Phone page (`/m/`): its own HTML/JS/CSS, manifest, service worker, icons; installable over HTTPS |
| `jav.py` | CineVaultX: JAV release codes in folder/file names (`parse`, `tag_entries`) and the jav.guru look-up (`details`, `save`, `fetcher`) |
| `wishlist.py` | Extra tools → Wish List: films to look for (table `wishlist`), removed once the catalogue has them (`prune`) |
| `sync.py` | Extra tools → Sync from server: copy another CineVault's database and posters onto this one |
| `backup.py` | Settings → Backup and export: database (or database + posters zip) backups in `data/backups/`, list, download, delete, restore |
| `episodes.py` | A season's episode files (`items.files`, recorded by scans) and IMDb's episodes with ratings (OMDb season look-up) |
| `mover.py` | Organize → Move files: copy a title to another drive, check by hash, record the new path, delete the original |
| `filedelete.py` | Duplicates → Delete files: safety checks, then a permanent delete (no Recycle Bin) |
| `subsearch.py` | Find subtitles: OpenSubtitles.com REST API search (IMDb id + file hash) and download next to the video |
| `subtitles.py` | Extra tools → Subtitle check: English subtitles inside MKV/MP4 (own header readers) or as files next to the video |
| `static/app.js` | Single-page app, hash routing (`#/library`, `#/drive/<label>`, `#/scan`, ...) |
| `static/style.css` | Dark theme, accent `#f0b44c` (CineVaultX: `body.vaultx`, crimson `#dc143c`) |
| `data/` | `cinevault.db` and `posters/` (git-ignored; the user's real catalogue); `vault/` holds CineVaultX's |

## Data model essentials

- `items` is one physical copy on one drive. `titles` is IMDb data keyed by `imdb_id`; several items can share one.
- `items.meta_status`: `pending`, `matched`, `not_found`, `ignored`. The bulk fetch also retries `not_found` items
  whose `meta_tried_at` is empty or older than `BulkFetcher.RETRY_AFTER_DAYS` (30); "Retry ... now" retries them all.
  A running movie info / poster fetch shows in the top bar on every page (`watchJobs`, `#jobChip`: progress, Stop,
  then the outcome for 20 s); it is started from Settings or a drive page (`startFetch`; the drive page's button
  always retries that drive's no-match titles; a fetch with nothing to do says so). `match_source='manual'` marks hand-made
  matches; the re-check of doubtful matches never touches those.
  The library table's selection bar sets many at once (Movie info… -> `POST /api/items/bulk_meta`: `ignored` drops
  any match and stops look-ups, for demos and home videos; `pending` fetches unmatched ones again).
- `items.source`: `HDD` / `Series` (spreadsheet sheets), `scan` (folder scan) or app-added. `importer.py --replace`
  deletes and re-inserts only that sheet's rows, keeping IMDb matches by (norm title, year).
- `drives.media`: `hdd` or `disc`. Discs (`S001`..., from the Series sheet) are kept out of the sidebar and the
  Drives cards and listed on `#/discs`; the Manage table shows both.
- Series rows: `season` (e.g. "3") and `episodes` (a range like "13-24"). A copy or duplicate must match title,
  year, season and episodes, so different seasons or episode ranges are never counted as copies.
- The edition lives in `remark` (`3D-HALFSBS`, `3D-OVERUNDER`, `3D-ANAGLYPH` (red-blue / red-cyan), `TrueHD` (never `TrueHD Atmos`: scans, the importer and `init_db()` all turn it into `TrueHD`), `WebRip`, `DVD5`...).
  Quality is in `quality` (`2160p` = UltraHD).
- Duplicates (`/api/duplicates`) group by IMDb id or norm(title)+year **and version**: 3D, UHD (2160p),
  TrueHD and regular copies are separate versions and not duplicates of each other. Different resolutions of
  the same version (1080p vs 720p) are duplicates, as the user wants. A copy not matched yet takes the IMDb id
  of a matched copy with the same norm title and year (`GKEY_WITH`/`GKEY_JOIN`), so a newly scanned drive pairs up. The page (`#/duplicates?drive=<label>`) is a
  card on Extra tools, not in the sidebar; the drive filter keeps titles with a copy on that drive.
- Deleting a drive that holds titles (`deleteDrive`, `DELETE /api/drives/<label>`) offers two choices: move them to
  another drive (`?move_to=`), or delete them with it (`?with_items=1`, `delete_items`; needs a tick; answers
  `removed_items`). Neither touches the disk. Without either the server answers 409.
- Deleting an item only removes the catalogue entry, never files on disk. The one exception is Duplicates (cards view)
  → "Delete files…" (`/api/items/<id>/delete_files?keep=` / POST, `local_only`, `filedelete.py`): shown when that copy
  and another are on connected drives; the server re-checks that the kept copy is on disk, the target is not a disk
  root and holds no other catalogued title, then deletes it for good (never to the Recycle Bin, as the user chose: a
  recycled copy keeps taking the disk's space; a share of this computer is followed to its local disk). The confirm window pulses red (`body.sensitive`, `.danger-modal`). It is also offered when
  the kept copy is on another drive that is not connected (`offline=1` / `{offline: true}`): taken on the catalogue's word, the confirm needs an extra tick. A connected
  drive missing the kept folder still stops it (an unmarked drive counts as offline only when its recorded root is gone).
- Kind `anime` covers anime shows, OVAs, specials and films alike and behaves as a series everywhere (grouping,
  `SERIES_KEY`, copies, rescans, Organize, folder-name and subtitle tools, the phone page): use `db.SERIES_KINDS` /
  `db.SERIES_SQL` / `db.is_series()` (JS `isSeriesKind`) rather than `kind == 'series'`. A film or OVA without a season
  is a one-entry series, like a Kamen Rider film. Matching (`find_match(kind='anime', season=)`) tries IMDb series
  first when the item has a season, films first when it has none, then the other. A scan starting in a folder whose
  path says anime (`scanner.is_anime_path`, also `JK4TBANIME`) makes its movie/series/short entries anime; the scan
  page's "Set kind of ticked" and the library's "Set kind…" change many at once.
- The library asks `/api/items` with `group=series`: all seasons of a series (`SERIES_KEY`: IMDb id, else the
  IMDb id of a matched season with the same norm title, else norm title) come back as one row with
  `series_key` and `group_*` fields; `?series=<key>` lists its seasons (sort `season`). The poster view asks
  `group=titles`, which also makes every copy of a film (IMDb id, else norm title + year; any version, any
  drive) one card with `film_copies` (quality, remark, drive per copy); the table view keeps `group=series`
  and lists each copy.
- Library (not a drive's own page): cards and table rows of titles with a copy or season on a connected drive get a
  gentle green frame (`availAttr`: `data-on-drives` / `data-avail`, updated by `markMounted` every 30 s; grouped
  entries carry `group_drives`, every drive of the group).
- Search (`q`): words of 3+ letters match anywhere, shorter words and numbers only whole words; apostrophes
  are ignored and a single word also matches hyphenated titles without the hyphen ("heman").
  While a search waits for results the search box spins and shows a sliding bar (`searchBusy`, class `searching`,
  from the first key until page 1 of the results loads) and the result line says "Searching for …".
  A new search cancels the library request still loading (`libAbort`), so an older answer neither stops the spinner
  nor draws over the newer one. SQL `norm()` is cached (`db._norm_sql`, lru_cache): search runs it over every row's
  title, cast and director for each query of the page. The "other copies" count adds three indexed counts (same IMDb
  id + same title and year - both; index `idx_items_title_year`) instead of an OR that read every item per row.
- Category folders: a folder inside the scanned one that holds separate titles ("Series", "Movies", "1080p TrueHD",
  "Gundam" with several shows) is looked through, up to 3 levels (`scanner.is_category`: no year or season in its
  name, no film of its own, no season/episode/part sub-folders, sub-folders mostly titles; seasons of one show with
  different release suffixes stay a series). Its quality/edition pass to the titles inside, and a "... Collection" /
  trilogy / saga name becomes their collection. So scanning a drive root gives the same titles as its main folder.
  A "[PACK] X" folder is a collection of titles, unless most of what it holds are episode-numbered videos
  (`scanner._pack_is_one_series`: "[PACK] Band of Brothers" with E01...E10), then it is one series.
  Inside a pack (1.5TB-A): numbered entries ("05 - The Mysterious Island", `ORDER_RX`) lose the number, and without
  a year get the pack's name in front ("Land Before Time - The Mysterious Island") so matching finds the right film;
  a sub-folder that looks like a series is one series per volume (`VOLUME_RX`: "Mr Bean Vol 2" -> Mr Bean); a
  sub-folder of dated films (`is_film_shelf`: Charlie Chaplin Vol. 1) gives one title per video file.
  "<performer> - <year> - <title>" names (`PERFORMER_YEAR_RX`: "elvis presley - 1956 - love me tender - xvid.avi")
  are read as title and year only when the performer is the pack/collection's name, also with a running number
  before the year ("Three Stooges - 001 - 1934 - Woman Haters.avi" in "[PACK] The Three Stooges Complete Collection");
  all-lowercase titles get capitals and bracketed remarks go to `note` ("(Shemp)", "(Color DVD)"; a 3D one stays the
  edition). A pack sub-folder whose videos are all named so ("3D", "Movies", "Special") gives one title per video,
  however few (`is_film_shelf(path, collection)`).
  A pack whose entries (2+) start with their year (`YEAR_FIRST_RX`: "1970 - Hercules in New York", [PACK] Arnold
  Schwarzenegger / Asterix) is read year-first; a pack numbered with only a space ("01 The Lovebug", `SPACED_ORDER_RX`,
  2+ entries) loses the number. Dotted names ("06.Jubal.1956.DVDRip", [PACK] Charles Bronson) lose theirs too:
  the dots turn into spaces before `ORDER_RX` runs, so `SPACED_ORDER_RX` takes the number off. Outside packs a leading year stays part of the title ("2036 - Nexus Dawn [2017]").
  A rescan offers the title without such a year (like a leftover running number), and a new title keeps its match
  only when it is IMDb's with IMDb's year give or take one.
- Disc images: a folder of ISO/NRG/IMG files of at least two different titles (4TB-A `Movies DVD`) is a category
  (`scanner.is_disc_image_shelf`), so each image is one title with its format (`ISO`, `NRG`) as `container`. A disc
  type in front of the name becomes the edition (`MEDIA_PREFIX_RX`: "DVD5 - Bravo.iso" -> Bravo, remark DVD5; DVD9,
  VCD...), a bracketed remark of a disc image goes to `note` ("Jomblo (Incomplete)"), and "Arisan Disc 1" becomes
  "Arisan - Disc 1" (discs stay separate titles, so they are never each other's duplicates).
  `db.disc_number` (SQL `discno`; Disc/CD N, or a VCD's trailing number) is part of the Duplicates key (from
  `scan_name`, else the title), so discs matched to one IMDb id stay apart; renaming to IMDb's title (IMDb titles,
  `offerImdbNames`) or file name (IMDb folder names: "X [2009] Disc 2.nrg") keeps the disc number. `init_db` put it
  back once (setting `disc_titles_v1`) on disc images that had lost it, a lone numberless sibling of Disc 2 as Disc 1.
- The subtitle check calls a `tick` before every file: Stop (`job["cancel"]`) works inside a title with many files,
  and a 5 ms pause per file keeps the server answering during big scans.
- Scan drive (sidebar, `#/scan`, `renderScan`; `?rescan=<label>` picks a drive, the drive page's "Rescan drive"):
  the user picks one of the hdd drives (connected ones green, `state.mounted`) and it is read whole from its root now
  (`/api/drives/<label>/last_scan` -> `root`) as a full refresh: `rescan_drive` plus `all_subs`, so every title's
  subtitles and episode files are read again. "Read only one folder…" sets `drives.scan_folder` (below the root,
  `POST /api/drives/<label>/scan_folder`; JK4TB: "Anime"): then only that folder is read (`scan_path`), and titles
  recorded elsewhere on the drive are not offered for removal. "A new drive" (collapsed) still scans a chosen folder for a drive
  not in the list. There is no partial (folder) rescan any more.
- A scan also reads quality and edition from the folder it starts in and the folders above it (`scanner.folder_tags`:
  `\\saxonnuc\jk8tba\1080p TrueHD` -> 1080p, TrueHD) for entries whose own names do not say; a 3D or TrueHD
  folder also wins over WebRip.
- Language and subtitles: `items.audio` is the film's language as a code (`KR`, `CN`, `JP`, `ID`...;
  `scanner.LANG_CODES` / `LANG_NAMES` in app.js), `items.subtitle` is `EN`, `EN, ID`..., or `NoSub` (searched,
  none exist). A scan reads a capitalised code and `NoSub` after the year of the folder name
  (`scanner.name_flags`: "X [2022] KR NoSub"; the title part is never read) and runs `subtitles.check_entry`:
  English found -> `EN` (wins over NoSub). A rescan only fills blanks, replaces NoSub with a found `EN`, and keeps
  typed values. The library shows language and NoSub tags on posters, Lang/Subs columns and filters.
- Episodes of a season (`episodes.py`, title window "Episodes", `GET /api/items/<id>/episodes`, `POST .../episodes/fetch`):
  a scan records each series/anime season's video files in `items.files` (JSON: path inside the season folder, size,
  episode (S01E01 markers, else per folder `scanner.numbered_episodes`: "[HorribleSubs] Show S5 - 01 [720p]"), quality from the header's picture size via `stream.quality_of` (width first: 1920x800 = 1080p), else from
  the name, `quality_from`, subtitle languages inside or beside it from `subtitles.check_entry`); the season's
  `quality` becomes the most common header quality. A rescan reads the files of a season recorded without them
  (`has_files` in `match_drive`), even when unchanged. Until then the `episodes` range ("1-12") stands in. IMDb's
  episodes come from OMDb `?i=<series>&Season=<n>` (one request per season) into tables `episodes` /
  `episode_seasons`: fetched when a matched season is first opened, by `refresh` (Refresh ratings), and by the bulk
  fetch after matching (`BulkFetcher._fetch_episodes`, seasons never looked up). Episodes with no file show as missing;
  qualities other than the season's are highlighted. Not in CineVaultX (`VAULT_OFFLINE`).
- Scan imports store `scan_path`, `scan_name`, `scan_file` and `scanned_at` (what was found on disk), shown
  under "Found by folder scan" in the title window for troubleshooting.
- Organize (`/api/organize`, `#/organize`, a card on Extra tools, not in the sidebar): groups by TMDB franchise (`titles.tmdb_collection*`, filled by the
  look-up job; "X Prequel Collection" joins "X Collection"), `items.collection`, series key, and for titles TMDB
  does not know, `organize.name_key()` ("Rocky II" -> "rocky"), then split by resolution (`res_class`: 1080p/1080i,
  720p, 480p, unknown; key suffix `|1080p`): the user's folders are by resolution, so 720p and 1080p are never combined
  and only a same-resolution copy counts as already on the target. Only hdd drives; 3D, TrueHD and UHD (2160p) copies are
  left out entirely (`SPECIAL_SQL`: the user keeps them in their own places); a film already on the target in
  the same resolution (split into discs, differently spelled) is not moved. The plan is greedy (cheapest group first) and tracks free space
  (capacity minus catalogued sizes, keeping 1% free); a full target gets "make room" moves of unrelated titles.
  Bringing a film franchise together (Move files, or "Mark as moved") gives its titles on the target drive the group's
  name as `collection` when they have none (`organize.fill_collection`; the page sends `collection` + `members` per
  move; make-room moves and series groups get none; typed collections are kept).
  Once every title of a film franchise (one resolution) is on one drive, `organize.auto_collections` gives its titles
  there with no collection the name Update Collection would suggest (only `likely` groups: TMDB franchise or a
  collection some already have; groups of similar names only are left to Update Collection). It runs after
  `/api/scan/import` and "Mark as moved" (both answer `collections_set`, toasted by `toastCollections`), after each
  Move files title, at the end of the TMDB franchise look-up, and 30 s after server start. TMDB names lose
  " Collection" and trailing dashes (`franchise_name`: "Comic 8 - Collection" -> "Comic 8").
  Buttons write "Move to <drive>" into `action_plan`, or record the move after the files were moved; hidden
  groups are kept in the `organize_hidden` setting. Each card's "Bring together on" picker (`choices`: every target drive with its
  moves and bytes) overrides the recommended drive (`POST /api/organize/target`, setting `organize_target` {key: drive},
  `chosen`; make-room moves if it is full; changing it takes the group's moves out of the action plan first). The page marks each move possible now when both its drives are connected
  (`state.mounted`, "Recheck drives"), labels each group ready / partly / not possible (naming the drives to connect),
  sorts ready groups first, and can show only those ("Only what can be done now", localStorage `cv.orgnow`).
  "Which drives to connect" at the top (`drawAdvice`, browser only): how many moves the connected drives allow, the
  swap of connected drives for others (same number connected; best swap repeated until none adds moves) that allows
  the most, the one drive that adds the most if connected too, and connected drives no move needs.
  Move files… (per group, or "Move all that can be done now…"; `/api/organize/move`, `local_only`, `mover.py`): the
  server copies each title (folder, or a loose video with its "<name>.*" sidecars) into the folder where most of its
  Organize group already is on the target drive (`mover.target_folder`; the page sends `members` with every group move;
  planned again when each title starts, so the second of a franchise follows the first), else to the same relative place, and spot-checks it (`spot_pieces`: size, plus BLAKE2b of 8 MB pieces, all of a file up to ~0.8 GB,
  else first/last two and 100 spread evenly, hashed from the original while copying and read back from the copy;
  the user chose this over a full read-back for speed), then records the
  item on the new drive with its exact new `scan_path` (clears the action plan) and deletes the original for good
  (no Recycle Bin, as the user chose). Seasons sharing one folder move together or not at all; a folder holding
  another catalogued title that is not moving, a disk root, an existing target, or too little free space (1% kept)
  is refused. One title at a time in a background job (`mover.job`; top-bar `#moveChip`, `watchMoves`: speed, time
  left, Stop). The chip opens `#/moves` (`renderMoves`): the title being copied with its own progress
  (`current_done`), the waiting titles, each with Cancel (`DELETE /api/organize/move/<id>`, `mover.job.drop`; not the one
  being copied), Cancel all waiting, Stop moving, and this job's results. While a job runs, Organize cards with titles in it (queued, being copied or done) are greyed out
  with "In progress" and no buttons, listed first (`setMoving`, `cv:moves` event from `watchMoves`); `canMove` skips them, so
  nothing is queued twice (the server also ignores titles already queued). When the whole queue is done the page plays a chime
  (`sfxDone`, Web Audio; two falling notes if any failed, nothing after Stop); it keeps polling while the tab is hidden
  during a move, and the first click or key on any page opens the audio so browsers allow it. Files are written as `*.cvpart` with a `.cvmove.json` marker, so a stopped or interrupted move
  resumes (the copied part is hashed from the original again); the original is untouched until its copy checks out.
- Discs page "Delete all discs" (`/api/discs/delete_all`) removes disc drives and their items and sets the
  `import_skip_series` setting, so `importer.py` skips the Series sheet unless run with `--only series`.
- Doubtful matches (`metadata.suspicious_sql` / `doubt_reasons`): "Match is correct"
  (`/api/items/<id>/confirm`) sets `match_source='manual'` on every copy with that IMDb id. `#/review`
  (`/api/doubtful`, one entry per IMDb id; `/api/items/confirm_bulk`) reviews them side by side and confirms the
  ticked ones at once; those whose title (apostrophes ignored) and year agree with IMDb's start ticked
  (`likely`). A different "The"/"A" is not ignored: "Better Man" vs "A Better Man" is usually the wrong film.
  "Remove the match" (match window, review cards) posts `/api/items/<id>/meta_status` with `status='ignored'` and
  `apply_to_copies`: the item and its copies lose the IMDb id and are not fetched again.
- Original titles: `titles.original_title` / `original_language` come from TMDB's /find by IMDb id
  (`metadata.fill_original`, run by `save_title`; titles saved before are filled once in the background at server
  start, `fill_originals_once`, `original_checked_at`). The title window shows "Original title: Ada Apa dengan
  Cinta? (Indonesian)", library search matches it, cards and table rows show the other name (`otherName`).
- OMDb sometimes sends HTML entities ("'Tis Time for &quot;Torture,&quot; Princess"): `save_title` and the episode
  look-up decode them (`db.unescape`, a plain "&" stays); `init_db` decoded the stored ones once (setting `entities_v1`).
- OMDb sometimes gives a film the year of a re-release (Shin Godzilla tt4262980: OMDb 2025, IMDb and TMDB 2016).
  `metadata.correct_year` (in `save_title` and the TMDB matching step) uses TMDB's release year when it is more
  than a year earlier; `repair_years` fixes stored films once at server start (setting `years_repaired_v1`).
- A title in two scripts ("Love is Love 望夫成龙", "Gorgeous 玻璃樽(未删减版)") is also tried as its Latin part and its
  Chinese/Japanese/Korean part (`metadata.script_parts`, in `_title_variants`; bracketed CJK notes dropped). A title
  equal to IMDb's without its subtitle ("Beverly Hills Chihuahua 3" for "...: Viva la Fiesta!") matches when the year
  is exact (`head_match`).
- Obscure films (under 1,000 IMDb votes) need an exact title and year, except that a year one off is accepted when
  OMDb's search finds no other film or series of that name (`_lone_namesake`: "Malu-Malu Mau" 1988 = IMDb 1989).
  Such matches land on the Review page (few votes).
- Last resort for a title with a year that nothing matched (`_only_one_of_that_name`): accepted whatever the year when
  OMDb's search finds exactly one film or series of that exact name (variants of 12+ letters only). "IMAX - Wild
  Australia The Edge" 2002 (disc year) = IMDb 1996. Lands on the Review page (year more than one off).
- The bulk fetch covers movies, series, anime, shorts, documentaries and music (`BulkFetcher.AUTO_KINDS`). Before any
  lookup it reuses the IMDb id of an already matched catalogue title with the same year and a 95% alike name with
  the same digits and roman numerals (`_catalogue_twin`: "Miley Cirus" pairs with a matched "Miley Cyrus" copy).
- OMDb's search matches whole words: matching also tries "Vol"/"Volume" swapped (`metadata.volume_variants`, in
  `spelling_variants`; `similarity` treats them as one word), so "Happy Tree Friends Vol 1 First Blood" finds IMDb's
  "Happy Tree Friends: Volume 1: First Blood".
- OMDb's exact-title lookup (`?t=`) is fuzzy: "Man of God" 2021 returns "No Man of God". `find_match` drops
  that answer when it is the title plus a meaningful word (`metadata.adds_word`) and goes on to TMDB.
- New releases are on IMDb weeks before OMDb has them. `metadata.tmdb_record` builds an OMDb-shaped record from
  TMDB (no ratings or votes; `_source: TMDB`, shown as `meta.from_tmdb`), used by the match search for an IMDb
  ID, `refresh_title` and the TMDB matching step when OMDb returns nothing.
  An IMDb ID neither knows yet (a brand-new IMDb page: "Lamaran" tt40713807) makes the match window list TMDB's
  titles of the item's name that TMDB links to no other IMDb ID (`metadata.tmdb_unlinked`, `/api/omdb/search?title=`);
  picking one saves `tmdb_record_by_id` under the typed IMDb ID (`/match` with `tmdb_id` / `tmdb_type`, kept in
  `raw_json` as `_tmdb_id` so `refresh_title` can read it again until OMDb has the page). Library search for `tt…` or an IMDb
  link lists the titles matched to that ID.
- Copies of an item (`metadata.copies_sql`): same norm title and year, or for a series every season with the same
  norm title whatever its year. Matching by hand (`link_item`) moves the copies that are unmatched or share the
  item's previous match, so fixing one season of a wrongly matched series fixes them all.
- A rescan pairs entries with the drive's titles first (`match_drive`) and runs the subtitle check only for new and
  changed ones: a folder with status `same` whose subtitles were checked before (a subtitle value, or `scanned_at` on
  or after `SUBS_CHECKED_SINCE`) keeps its recorded subtitle (`sub_status: skipped`). Folder sizes count subtitle
  files, so an added .srt makes the folder `changed`; loose video files are always checked. `all_subs` (always sent by Scan
  drive) checks everything.
- Scans run in the background: the page posts `/api/scan` with `background: true` and polls
  `/api/scan/job/<id>` (`DELETE` stops it) for phase (`read` folders, `subs` subtitle check, `compare`), done/total,
  current name and percent (`SCAN_PHASES`); `run_scan` does the work, `scanner.scan(path, progress)` reports per
  top-level entry. Without `background` it answers directly as before. Finished jobs are forgotten after an hour.
  Recording the result (Record… / Update <drive>) does the same: `/api/scan/import` with `background: true` runs
  `run_import` in a thread as a job in `SCAN_JOBS` (same `/api/scan/job/<id>`, no Stop: it commits once) with steps
  `IMPORT_PHASES` (open, record n of N with the title, remove, disk, save, wish, collections); the page shows them in a
  window (`importWithProgress`) that says what it is waiting for when a step takes over 4 s (the catalogue being
  written by a movie info fetch, a sleeping disk). `mark_disk` takes `local` from the request beforehand.
- Rescan (`/api/scan` with `rescan_drive`): `scanner.match_drive` pairs scan entries with the drive's items
  (first by recorded `scan_path` = the entry's path, whatever the title or year now says, since matching may
  have renamed it; then title or IMDb title similarity >= 0.9, same season, compatible year; the seasons of one
  series (same IMDb id) answer to each other's titles, and series titles drop "Seasons 01-09"), returning `match`/`status` per entry and
  the drive's unmatched items as `missing`. Pairing by path goes in three passes: same season and episodes; same
  season whatever the episodes say (the scanner learned to read them: "12 episodes" -> "1-12"; "Extras" and no season
  count as the same); then a series recorded without a season takes the first season found at its folder (Demon Slayer
  recorded as one entry, now read as seasons). A season that differs is change `season`, and the import writes it
  even when it becomes empty. Rescanning a folder inside the disk (`scanned`, compared without the
  drive letter or share) ignores titles recorded in other folders; titles with no `scan_path` stay candidates and
  come back as `unknown_place` (kept unless ticked). Each import with a `path` stores it in `drives.last_scan_path`; `/api/drives/<label>/last_scan`
  gives it on the drive's current letter, and the drive's `root` now (via `drivetag.root_now`). `/api/scan/import` updates entries with `match_id` in place (file
  fields only; kind, collection, note, subtitle, IMDb match and poster are kept; an empty collection takes the scan's, so
  a title moved into "[PACK] X" gets X) and deletes `remove_ids`.
  An entry paired by path whose newly parsed title differs from the catalogued and IMDb title gets change
  `title` (not for `match_source='manual'`, except a pack's running number left in the catalogued title,
  "05 - The Mysterious Island", which is always taken out): the import (`retitle`) takes the new title and an automatic
  match is dropped (`pending`, looked up again) unless only the number went or the new title is IMDb's. A series entry paired with a movie gets change `kind` (`rekind`).

- Disk health (Edit drive window, `GET`/`POST /api/drives/<label>/health`, `health.py`): finds where the drive is
  mounted (`drivetag.root_now`), follows a share of this computer to its local folder (registry `LanmanServer\Shares`;
  other computers' shares cannot be checked), then volume GUID -> `Get-Partition` -> disk number. Reads Windows'
  `Get-PhysicalDisk` health (plus reliability counters with admin rights) and, when smartmontools' `smartctl` is
  found (PATH, Program Files, or the `smartctl_path` setting), `smartctl -j -a /dev/pdN` (again with `-d sat` for USB
  bridges; needs admin). Verdict `ok` / `watch` (reallocated, pending, uncorrectable sectors > 0, hot, a temperature attribute past its
  limit only in the past, Windows warning; stored checks are judged again by `health.relevel`) / `failing` (SMART failed, Unhealthy) / `unknown`; counts that rose since the last check say so. The last
  check is kept in `drives.health` (JSON) / `health_at` and shown when the drive is not connected.
  A check also fills the drive's empty brand, model, serial and purchased (`health.disk_facts`: SMART's model and
  serial before Windows' (which may be the USB enclosure's), brand from model family/name, purchased = today minus
  power-on hours); typed values are never replaced, and the open Edit window shows the filled values so Save keeps them.
- Drive page → Check space on disk (`checkSpace`, `GET /api/drives/<label>/space`, `local_only`, `diskspace.py`):
  the catalogue's free space is capacity minus catalogued sizes, so anything else on the disk is invisible to it.
  This walks the whole disk once (read-only, from `drivetag.root_now`): the disk's own total/free
  (`shutil.disk_usage`; Explorer counts in GiB), what the catalogued titles take on disk, and every folder or file that
  is not a catalogued title (folders above titles are walked into), biggest first, with notes for `$RECYCLE.BIN`,
  `System Volume Information` and leftovers of an unfinished move (`*.cvpart`). Under 1 MB is not listed.
  The `$RECYCLE.BIN` row has "Empty this Recycle Bin…" (`POST /api/drives/<label>/recycle_bin`, `local_only`,
  `diskspace.empty_recycle_bin`): deletes for good everything inside that folder at the disk root, every account's
  `S-1-5-…` part (other computers' and accounts' too, which no Recycle Bin window shows; needs admin rights for those).
- Extra tools → Drive Health Check (`#/tools/health`, `renderHealthCheck`; `GET /api/tools/health` lists every hdd
  drive with its last check): opening it checks nothing (the user wants checks on demand); each connected row has
  Check, and "Check all connected now" checks every connected drive one at a time (`POST /api/drives/<label>/health`,
  which also keeps the result and fills empty brand/model/serial/purchased; one check at a time, `busy`). Sorted
  failing, watch, unknown, healthy; each row opens the full report (`healthHtml`). Drives not connected are listed
  collapsed with their last check.
- Extra tools → Renamer (`#/tools/renamer`, `/api/tools/rename/scan|tmdb|apply|undo`, all `local_only`):
  renames folders (and optionally loose video files) in one folder to `Title [Year]`, plus a tag for 3D,
  TrueHD, 2160p and `WebR`. Every web download (WEB, WEBRip, WEB-DL, WEB-HD, WebR) is one thing:
  `scanner.parse_name` returns `web=True` and remark `WebRip` (the catalogue's name), the renamer writes `WebR`
  (the folders' name); a bare "web" only counts after the title, so "Charlotte's Web" stays a title. Folders already named `Title [Year]...` are left alone.
  With "…and put each one in a folder of its own" (`folders`, on by default), a loose video goes into a new
  `Title [Year]` folder with its own files ("<name>.srt", ".en.srt", ".nfo"; `_own_files`), all named after the folder;
  a file already named so gets status `folder`. Undo moves them back out and removes the folder if empty.
  Otherwise only the entries themselves are renamed, never their contents; undo tokens live in memory (last 20 batches,
  lost on restart). The page gets a pulsing red frame (`body.sensitive`) because it changes real files.

- Drive tags (`drivetag.py`): importing a scan with `mark_disk` writes a hidden `CineVault-drive.json` (`{id, label}`)
  at the disk root (`E:\` or `\\server\share\`) and stores `drives.disk_id` / `last_root`. `/api/scan` reads it and
  suggests that drive (`disk_tag`); the scan page's folder picker (`browseFolders(..., forDrive)`) names the drive the
  folder is for and says whether the browsed disk is marked as it (`/api/fs` returns `disk_drive`); a disk marked for another drive is taken over only if the user ticks it, and the
  Windows disk (`disk_is_system`) starts unticked. "Open folder" in the title window (`/api/items/<id>/open`,
  `/location`) finds where the drive is mounted now (tag on the last root or any letter, else the volume name, else
  the old path), joins `scan_path` without its root, and opens Explorer. Only for a browser on the server itself
  (`request_from_this_computer`, also its own LAN addresses); the item JSON has `can_open`.
  `/api/drives/mounted` (`drivetag.mounted_drives`, cached 10 s; shares that do not answer are skipped for 2 min)
  lists connected drives; the sidebar, Drives cards and Manage rows get a green `mounted` look (checked every 30 s).
- Extra tools → IMDb folder names (`#/tools/foldernames?drive=<label>`, `/api/tools/foldernames`, `/apply`, `/undo`,
  all `local_only`; `renamer.imdb_plan` / `imdb_apply` / `imdb_undo`): for matched non-series items (also not
  matched to an IMDb series or episode: those are series folders or clips) with a
  `scan_path` on a connected drive (`drivetag.root_now`, once per drive), suggests `clean_title(IMDb title) [IMDb
  year]` plus what the current name has after the year, or for names not in that form the catalogue's tags
  (`catalogue_tag`: language, NoSub, edition). Lists only names that differ other than in letter case; spelling fixes (`likely`) start
  ticked. Folders recording several items are skipped. Renaming updates `scan_path` / `scan_name` (and paths
  recorded inside the folder); undo restores files and records. Same pulsing red frame as the Renamer.
- Extra tools → IMDb titles (`#/tools/imdbtitles?drive=<label>`, `/api/tools/imdbtitles`, `/apply`, `/undo`;
  `renamer.title_plan` / `title_apply` / `title_undo`): automatic matching keeps the catalogued title and year; this
  page lists one drive's matched entries (one per catalogued title: seasons and same-drive copies together; IMDb
  episodes skipped) whose title or year differs from IMDb's and sets IMDb's on the ticked ones. Series keep their
  years. Ticked at first (`likely`): confirmed (`match_source='manual'`) or a close spelling with a year at most one
  off and no `doubt_reasons`. Optionally the same title (IMDb id, title, year) on other drives too. "Keep my name" (both
  this page and IMDb folder names; `POST /api/items/keep_name`, `renamer.keep_name`) sets `items.keep_name` on the title and
  its copies (same title and IMDb id, any drive): it is never offered IMDb's title or folder name again ("Rumah Dara",
  not "Macabre"); both pages list the kept ones (`kept`) with "Ask again". Catalogue only,
  no files, no `local_only`; undo tokens in memory like the Renamer's.
- Extra tools → Update Collection (`#/tools/collections`, `/api/tools/collections`, `/apply`, `/undo`;
  `organize.collection_plan` / `collection_apply` / `collection_undo`): film franchises grouped as Organize does (one
  resolution at a time) with all its titles (2+) together on one drive where some have no collection (spread franchises wait for Organize); one entry per franchise
  and drive, its name editable, nothing ticked at first; a Set button beside the name sets that one at once (Undo on the card). Each card lists the franchise's copies elsewhere
  (`_elsewhere`: other drives and resolutions plus the 3D/TrueHD/UHD versions Organize leaves out, by IMDb id, TMDB
  franchise, or title and year); ticked ones (`extra`) get the name even over a collection they have (undo restores it). Sets the name on titles without a
  collection (typed ones are kept). A collection already used by the franchise's titles on that drive is suggested
  instead of TMDB's name (`own`; `fill_collection` does the same for moves: "Asterix Collection", not "Asterix and
  Obelix (Animation)"). Catalogue only; undo tokens in memory.
  Its "Missing films" tab (`?tab=missing`; `GET /api/tools/collections/franchises`, `/missing/<tmdb collection id>`;
  `organize.franchise_list` / `missing_in_franchise`) lists every TMDB franchise you have films of (filter: you have
  1+/2+/3+) and, per franchise (Check, or Check all four at a time in the browser), TMDB's `/collection/<id>` parts you
  do not have on any drive in any version: owned by title (IMDb's, original or catalogued) and year ±1, else by IMDb id
  (`/movie/<id>/external_ids`, cached in memory), else an unmatched copy with that norm title and year. Parts not
  released yet (future or no release date) are left out unless owned. Set-collection cards of TMDB franchises (`cid`) have "Check missing". Read-only.
- Extra tools → Wish List (`#/tools/wishlist`, `GET`/`POST /api/wishlist`, `DELETE /api/wishlist/<id>`; `wishlist.py`,
  table `wishlist`, one row per TMDB film): Missing films' "♡ Wish list" button adds a missing film (TMDB/IMDb id, title,
  original title, year, poster, franchise). `wishlist.prune` removes wishes the catalogue now has (IMDb id; or TMDB or
  original title with year ±1; or a catalogued title ending in the wished one, same year): after `/api/scan/import`
  (answers `wish_found`, the scan page toasts it), after a movie info fetch, and on every `GET /api/wishlist`. The page has
  Copy title / Copy the list (title + year) and Remove. Each wish has `place` (`wishlist.placement`): the active hard
  drive holding most of its franchise's films (TMDB franchise name with or without " Collection", or the items'
  collection; regular versions first, as Organize), the resolution and folder most of them have there, its free space,
  and the other drives holding some. The page lists all wishes; "To put on" filters by the suggested drive.
- Settings → Backup and export (`setupBackups`; `GET`/`POST /api/backups`, `DELETE /api/backups/job` stops,
  `GET`/`DELETE /api/backups/<name>`, all `local_only("Backups")`; `backup.py`): one "Back up now" button, with the tick
  "Include the poster images" (the user wants one button, posters optional). Without it: `cinevault-backup-<stamp>.db`, a
  copy made with sqlite's backup API in steps (pages, for the progress bar) and checked with `quick_check`; with it:
  `cinevault-backup-<stamp>-full.zip` (`cinevault.db` + `posters/`, stored). Written as `.part` first; Stop or a failure
  keeps nothing. One job per catalogue (`backup.jobs`, CineVaultX's own in `data/vault/backups/`); the page polls
  every 0.7 s for phase (database, check, posters), done/total and percent. A full backup shows the posters just added
  (`recent`) flying into an archive box that closes with a tick (`flyPosters`, `.bk-stage`; off with reduced motion).
  The list (newest first) includes Sync's `cinevault-before-sync-*` copies, each with Download and Delete (for good,
  confirmed); only names matching `backup.NAME_RX` are served or deleted. Backups hold the settings table, API keys too.
  Restore… (`POST /api/backups/<name>/restore`, `Job.restore`; refused while a movie info / JAV fetch, a move or a sync
  runs, and sync refuses while a backup job runs): checks the backup (`quick_check`, has `drives` and `items`), backs up
  the current database first as `cinevault-before-restore-<stamp>.db` (listed, so a restore is undone by restoring it),
  copies the backup into the live database with the backup API (no Stop from then on), runs `init_db()` for older
  backups, and from a full zip writes posters that are missing or of another size (posters added since are kept; zip
  names must be plain file names). The page shows the same progress bar (phases check, safety, database, upgrade,
  posters), the posters fly back out of the box, and it reloads when done.
- Extra tools → Sync from server (`#/tools/sync`, `local_only` on both sides; `sync.py`): makes this computer's
  catalogue a copy of a server's (default `http://saxonnuc:5000`, remembered in localStorage `cv.syncSource`). The
  source answers `/api/sync/manifest` (posters with sizes, database size, a per-process `instance` id so a server
  never syncs from itself) and `/api/sync/db` (a snapshot made with sqlite's backup API, deleted after sending);
  posters come from `/posters/<name>`. The receiving job (`sync.start`, background thread, `GET`/`POST`/`DELETE
  /api/tools/sync`) downloads to a temp file, runs `integrity_check`, saves the local database to
  `data[/vault]/backups/cinevault-before-sync-*.db` (last 5 kept), copies the snapshot in with the backup API (safe
  while the server runs), runs `init_db()`, then mirrors the posters folder (fetch new or different-size files,
  delete the rest). Refused while a movie info or JAV fetch runs. Inside CineVaultX it syncs the server's CineVaultX:
  the page asks for the phrase and the job unlocks and locks the server's vault with it. Video files are never
  copied. Settings (API keys) come along with the database.
- Extra tools → Subtitle check (`#/tools/subtitles`, `/api/tools/subtitles/check`, `local_only`, read-only): runs
  `scanner.scan` on a folder and, per title, reads the subtitle tracks of MKV files (a small EBML reader: SeekHead
  -> Tracks; a missing Language means `eng`, as the Matroska spec says) and MP4/MOV files (moov -> trak -> mdhd/hdlr;
  handler `text` is skipped, it holds chapters) without ffprobe, plus subtitle files in the title's folder tree. A
  file's language comes from its name, a `.idx`, or for untagged text subtitles from the share of common English
  words. Forced tracks/files (`forced`, `FRC`) do not count as English. Status per title: `english`, `partly`
  (some episodes), `other`, `none`, `unknown` (disc images, unreadable files, untagged image subtitles), `no_video`
  (e.g. still in RAR files). AVI and other formats without readable tracks count as having none.

- Play in VLC (title window, under the poster, shown when the item has a `scan_path` and its drive is connected;
  `POST /api/items/<id>/vlc`): for a browser on the server itself (`request_from_this_computer`) it starts VLC there
  (`find_vlc`: `vlc_path` setting, VideoLAN registry key, Program Files, PATH) with the film's parts or the season's
  episodes (`main_videos`: `item_videos` marks trailers/extras `extra`); elsewhere it answers `{playlist}` and the
  browser downloads `/api/m/playlist/<id>.m3u?download=1` (streams from CineVault; needs `--allow-remote`).
- Find subtitles (title window, `/api/items/<id>/subtitles/search?lang=&video=` and `/download`, `local_only`;
  `subsearch.py`): searches OpenSubtitles.com's official API by IMDb id (series: `parent_imdb_id` + season + episode
  from the file name; no match: by title) and OpenSubtitles' file hash (`moviehash_match` = "Fits this file", listed
  first). Saves as `<video name>.srt` for English, `<video name>.<lang>.srt` otherwise, never overwriting without
  `overwrite`, and adds the language to `items.subtitle` (replacing NoSub). Settings → Subtitles holds the API key
  and an optional account (`opensubtitles_user` / `_password`, token kept in memory for 20 h) for a larger daily
  download quota. Does it fit the video? A hash match is the only certainty. Results also get `name_match`
  (`release_facts`: source BluRay/WEB/DVD/TV, cut words, release group from the folder or video name: `same` group,
  `source`, or `differs`) and `fps_differs` (OpenSubtitles' fps vs the video's), and sort by them. After saving,
  `length_check` compares the subtitle's last line with the video's running time (`video_info`: MKV Info/Tracks,
  MP4 mvhd + stts average, AVI avih/dmlh; no ffprobe): more than 60 s past the end = `bad`, ending more than
  max(15 min, 15%) early = `doubt` (credits carry no dialogue, so the last line is never at the end). The window
  offers Remove (`/subtitles/remove`: deletes, or puts back the file it replaced, kept in memory; drops the language
  from `items.subtitle` when `subtitles.check_entry` finds none left, back to NoSub if it was), and Check length /
  Remove for subtitles already next to the video (`/subtitles/check`). Only subtitle files starting with the video's
  name can be removed. A season offers "Keep, next episode".

- Phone page (`/m/`, `static/m/`, Android and iPhone; all `/api/m/*` are `local_only("Streaming")`):
  `/api/m/titles` lists titles on mounted drives with a `scan_path` (one entry per film with its `copies`, one per
  series with its seasons); `/api/m/item/<id>` lists the copy's videos (`subsearch.item_videos`) with
  `stream.probe` codecs (MKV Tracks, MP4 stsd; cached per file version), `cast` / `cast_hevc` verdicts for the
  default Chromecast receiver (H.264 [+HEVC], AAC/MP3/Opus/Vorbis/FLAC default audio track, MP4/MKV/WebM, 1080p
  unless HEVC) and SRT/VTT subtitles. The phone decides its own Play from `MediaSource.isTypeSupported`.
  Text subtitle tracks inside MKV files (SRT/ASS/WebVTT, zlib or header-stripped) are offered too (`inner: true`,
  `/api/m/isubs/<id>/<n>/<track>.vtt`, `.../state`; `stream.inner_subs` from `probe`, `read_inner_subs`): when the
  Cues list the track's blocks (mkvmerge) only those are read; otherwise every Cluster is walked (reads about
  the whole file, 1 MB pieces) and all text tracks are kept. Results go to `data/subcache/` (per path+size+mtime,
  last 1,000); opening a title queues its likely track (`prepare_inner`, one background worker) and the player
  shows "Reading the subtitles…" with a percentage until the track loads. English first, a file before a track
  inside; only unknown-language subtitles: the first is picked. Picture subtitles (PGS, VobSub) are left to VLC
  (`picture_subs`), which shows tracks inside the file itself (no `subtitles_location`).
  `/api/m/stream/<id>/<n>/<name>` is the file with Range (`send_file(conditional=True)`, CORS for the Chromecast),
  `/api/m/subs/.../<file>.vtt` converts SRT, `/api/m/subfile/...` is the raw file for VLC, `/api/m/playlist/<id>.m3u`
  a season for VLC. VLC opens through an Android `intent://` with `S.title` / `S.subtitles_location`. Casting uses
  the Cast Web Sender SDK (only on https pages: Tailscale `tailscale serve` in front of the server); the Chromecast
  gets `http://<home address>:<port>` (`/api/m/config`, `stream.lan_addresses`, overridable in the page's settings).
  A season lists each episode with its own Play / VLC / Cast; `item_videos` numbers fansub and "101 - Title" names
  with `scanner.numbered_episodes` (series kinds only) and sorts episodes by season and episode. The player
  (`renderPlayer`) has Previous / Next episode buttons (`episodeList`: the season's videos without extras) and at the
  end of an episode offers the next one, starting it after 10 s unless cancelled; episodes load into the same video
  element (fullscreen is on the whole `.player`, so the buttons stay visible), keep the subtitle language
  (`sameSub`), and the address is replaced, so Back returns to the title.
  The list filters by kind, genre (from IMDb genres, with counts) and minimum IMDb rating; filters, sort and
  playback positions live in the phone's localStorage. Nothing is converted: what neither the phone nor the
  Chromecast plays goes to VLC.
  iPhone (`IOS` in m.js, iPadOS too): Safari's own Play only for MP4/M4V/MOV, VLC for iOS through
  `vlc-x-callback://x-callback-url/stream?url=&sub=` (App Store sheet when VLC does not open in 2 s), no Cast SDK
  (AirPlay from the native player, `x-webkit-airplay`), Settings explains it plus Add to Home Screen; Apple web-app meta tags.
  Downloads (`#/downloads`, top-bar button; a Download button per video): `static/m/dl-worker.js` saves the
  video, its SRT/VTT subtitles (as VTT) and the poster into the page's private storage (OPFS, sync access handle in a
  worker; Android Chrome and iPhone Safari), one at a time, in 16 MB Range chunks written where the last one ended,
  so Pause, a lost connection or a closed page resume; a file that changed size on the drive starts again. The list
  is in localStorage `cv.downloads`; a downloaded video plays from a blob URL with no connection (same playback
  positions), or goes to VLC through the share sheet (`navigator.share`). Needs the https address; a wake lock keeps
  the screen on while downloading because phones pause background pages. The service worker skips Range requests.
  Settings → Phone app shows `https://<server hostname>.<tailnet>.ts.net/m/` (tailnet `halfbeak-clownfish`,
  `app.TAILNET`, overridable by the `tailnet` setting). The user no longer uses the Excel workbook: Settings has no
  import panel (`importer.py` still exists).

- CineVaultX (a second, private catalogue): double-clicking the logo opens a small terminal (`openVaultPrompt`, bottom
  left); the phrase (case and spacing ignored; only its SHA-256 is in `app.py`) posts `/api/vault/unlock` and returns a
  token kept only in the page's memory (`VAULT`); entering plays `vaultTransition` (glitch, vault doors, spinning dial,
  "ACCESS GRANTED", about 3 s; the theme switches while the doors are shut; skipped with reduced motion), so reloading or revisiting the site is back in CineVault; double-
  clicking the CineVaultX logo locks it and reloads (`leaveVault`: the page collapses like a TV switching off, 0.3 s,
  and the fresh page flashes back in gold, `backFlash` via sessionStorage `cvxBack`; skipped with reduced motion).
  Sounds are made with Web Audio, no files (`sfx`, `sfxClank`: the doors slam and the bolt clacks open; `sfxBzzt`:
  old-TV switch-off when leaving); the phrase's Enter key and the logo's double-click are the user gesture browsers need. `api()` sends `X-CineVaultX`; images and links use `?x=` (`vaultUrl`,
  `poster_src`). `choose_catalogue` (before_request) sets `db.set_vault(True)` for that request, so `db.connect()`,
  `db.poster_dir()` and `drivetag.tag_name()` use `data/vault/` and `.cvx-drive.json`; without a valid token everything
  is the normal catalogue. Threads started for a request must carry it (`contextvars.copy_context().run`; scan jobs are
  only visible from their own catalogue; `mounted_drives` passes the tag name to its pool). `db.SHARED_SETTINGS` (API
  keys, smartctl path, tailnet) always live in the main database. Online look-ups (`VAULT_OFFLINE`: OMDb/TMDB, the
  bulk fetch, IMDb tools) are refused; the UI hides elements with class `lookup` (`body.vaultx`, crimson
  theme via the CSS variables, `logox.jpeg`). A different look-up source for it is still to come. Tokens are in
  memory (8 h unused, restart, Lock); five wrong phrases from one address lock it out for 10 minutes. Not encrypted
  on disk. The normal phone page never serves a CineVaultX disk (`is_vault_disk`: `.cvx-drive.json` at its root, volume name =
  a CineVaultX drive label, or a CineVaultX drive's last share), even titles the normal catalogue records there: its
  drives drop out of `/api/m/titles` and `_m_item` (every stream, subtitle and playlist) answers 404.
  The phone page has CineVaultX too: double-tapping its logo opens the same terminal (`openVaultPrompt` in m.js), the
  same door animation and crimson theme, double-tapping the CineVaultX logo locks it (TV-off, gold flash back). Its
  `api()` sends `X-CineVaultX`; `/api/m/*` then lists the vault's disks and kinds (plus `jav`), and stream, subtitle
  and playlist addresses carry `?x=<token>` (`_m_xq`) for the player, VLC and the Chromecast. Playback positions are
  `cv.xpos.*`, and there are no downloads into the phone.
- CineVaultX scans (`run_scan` when `db.in_vault()`) turn entries named by a JAV code into kind `jav` (`KINDS`, only
  offered in CineVaultX's facets) with the code as title: `SONE-639`, `FC2PPV-4868726` -> `FC2-PPV-4868726`,
  `hhd800.com@SONE-639.mp4` (site prefix dropped), `MIMK-188ch` / `-C` -> subtitle `CN`, `-uncensored` -> remark
  `Uncensored`, 4K -> 2160p; audio `JP`. Reference folder: `\\saxonnuc\4TB-DOWNLOADER\Downloads\x\done`. The planned
  look-up is jav.guru, which the ISP blocks at home (DNS and connection reset): it needs a VPN (ExpressVPN) on the
  computer running CineVault. `jav.search` uses the WordPress API (`/wp-json/wp/v2/posts?search=CODE`, the only API
  call Cloudflare lets through; other wp-json calls get a "Just a moment" check), `pick` prefers the exact `[CODE]`
  post over `-MR` / `-SUBS` variants, `page_details` reads the post page (release date, director, studio = maker,
  label, actresses, tags, cover `…pl.jpg`); class_list slugs are the fallback. `save` fills table `jav` (code key,
  lists as JSON), sets every item of the code `matched` with `match_source='jav'` (never doubtful), year from the
  release date, and the cover as `poster_file` `jav-<CODE>.jpg` unless the item has its own poster. In CineVaultX,
  `/api/metadata/bulk` runs `jav.fetcher` (one code every 1.5 s; same status shape, so the top-bar chip and the
  drive page's "Fetch JAV info" work); `/api/items/<id>/jav` looks one up (title window). Item JSON has `jav`.
  Covers are the whole sleeve: cards show its right half (`img.sleeve`, not FC2).
  Codes jav.guru has no post for (many FC2 uploads) fall back to javmenu.com (`javmenu_details`: `/en/FC2-<n>` or
  `/en/<code>`; og:title must start with the code, else it is javmenu's "You May Like" page; title often Chinese,
  "Published on" date, og:image cover, small for FC2). Not used, on purpose: supjav.com and missav (Cloudflare
  browser check on every request), javdb.com, fc2ppvdb.com and FC2's own store (robots.txt disallows Claude).
- Shelves outside packs (6TB-SERIES-D `Animation`): a folder of 5+ loose videos nearly all named year first, any size
  (`is_dated_shelf`: "Disney Shorts\\1928 - Mickey Mouse, Minnie Mouse - Steamboat Willie.avi") gives one title per
  video (`dated_shelf_entries`): the year in front, the characters before the title go to `note` (a list with commas/&,
  or names that recur in the folder), bracketed remarks too ("Noah's Ark (from Fantasia 2000)"). A folder of 3+ dated
  films (`is_film_shelf`: "Thomas and Friends") also gives one title per video. Their collection is the folder's name
  plus " Collection" (`shelf_collection`; "Episodes"/"Movies"... take the folder above: "Happy Tree Friends\\Episodes"),
  so "Disney Shorts Collection" makes them kind `short` (`guess_kind`).
- Episode numbers without letters are read when most videos of a folder have them (`numbered_episodes`): "101 - Title"
  (S1E01; not when a year follows the number, "Three Stooges - 101 - 1947 - ..."), "1 01 Title" (Pocoyo), and fansub
  releases "[HorribleSubs] Bleach - 01 [480p]" / "- 01v2 (720p)" (episode only; not "Rocky - 2 (1979)"). "Ep. 01"
  counts as E01, an 8-character checksum "[DC673DE0]" never gives an episode (`CRC_RX`), episodes each in a folder
  ("Chuuka Ichiban Ep. 22") make a series and take the folder's number, and "Quack Pack Part 1 of 2" / "Part 2 of 2"
  holding one show's episodes is that series, not a category (`PARTS_RX`). Season-less files beside numbered seasons are
  "Extras" only when most lack episode numbers (One Piece's fansub run is the show's own entry).
- A leading "[Name] - " is unwrapped ("[Happy Tree Friends] - 30 Episodes..."), and a closing bracket the title trim
  cut off is put back ("MasterChef (US)", not "MasterChef (US").
- 4TB-SERIES-B `Tom & Jerry` / `Super Mario Collection`: "[S01XE01a]" is S01E01 and "[D01XE01]" disc 1 as season 1
  (`EP_DISC_RX`); a numbered season folder wins over the file's season ("Season 3 (2019)" holding "[S01XE01a]"); a
  leading "(2001) " is the year (`LEADING_YEAR_RX`); series names drop year ranges ("(1975 - 1977)", "1963-1967",
  `YEAR_RANGE_RX`) and "(Complete TV Series)" (`TV_WORDS_RX`). A category may hold a few dated loose films beside 3+
  title folders ("Movies": "Tom And Jerry - Special - The Mansion Cat (2000).avi"); titles in a "Short Films" /
  "Shorts" category are kind `short` (`SHORTS_DIR_RX`). A shelf of "001 The Pink Phink (Dec 18, 1964).mp4" is a dated
  shelf too (`NUMBERED_DATED_RX`, `_dated_name`), and a dated shelf of small videos (typical one under 300 MB,
  `SHORT_BYTES`) is kind `short` ("The Pink Panther Collection"). The fansub episode rule skips years ("Bionic Ever
  After - 1994").
- Franchise folders (4TB-SERIES-A `Series\Mr. Bean`; `scanner._franchise_parts`, run by `series_entries`): a
  sub-folder whose episodes repeat (season, episode) numbers found elsewhere in the folder and are whole seasons from E01
  (`_is_run`; not "Family Guy\Xtras - ..." clips) is a series of its own, titled by its files' name before "S01E01"
  when that differs ("Mr Bean The Animated Series"), else by the folder ("Handy Bean"); a sub-folder named like the show
  itself ("TV Episodes", `MAIN_SHOW_DIR_RX`) stays the show. A films category inside ("Movies") gives film entries
  without the franchise prefix ("Mr. Bean - Bean" -> "Bean"). Both get the franchise as collection. Specials gathered
  from several folders that each count from E01 show a count ("24 episodes").
- A film folder whose only sub-folders are `Extras` / `Specials` ("Hot Fuzz [2007]\\Extras") is one film, its size
  the whole folder: `has_season_subdirs` needs a numbered season; Extras / Specials only join a series that has one.
- A folder with no video file under 100 MB (`scanner.NOT_A_TITLE_BYTES`) is not a title: the disk maker's "Seagate"
  folder at a drive root, backups, notes. A rescan then offers to remove such entries recorded before.
- IMDb ratings (`imdbratings.py`): OMDb gives "N/A" for many films months after release and keeps old vote counts.
  IMDb's ratings file (about 1.7 million lines, 9 MB) is downloaded to `data/imdb/` when IMDb has a newer one
  (`If-Modified-Since`, checked at most every 20 h; an older copy from another download server never replaces a
  newer one) by an hourly thread at server start (`imdbratings.loop`) and at the end of every movie info fetch, which
  also applies it to titles just matched (`refresh(always_apply=True)`). `apply` sets `titles.imdb_rating` /
  `imdb_votes` and `episodes.rating` (by `episode_imdb_id`) from it, in about 7 s; the outcome is in the
  `imdb_ratings_result` setting. `save_title` keeps a stored rating unless OMDb's has at least as many votes.
  Settings → Fetch movie information shows the file's date and the last update, with "Update IMDb ratings now"
  (`GET`/`POST /api/imdb_ratings`). Main catalogue only (refused in CineVaultX).
- A scan marks entries anime when the scan starts in an anime folder or the entry sits in one below it.
- CSS colours derived from the accent use `rgba(var(--accent-rgb), a)` so the CineVaultX theme changes them too.

## Conventions

- UI text and messages are plain, specific English; sizes use decimal units (`fmtBytes`).
- New item columns: add to `db.py` schema and to the `ALTER TABLE` migration in `init_db()`, then to
  `ITEM_FIELDS` / `LIST_COLS` in `app.py`.
- Front-end helpers to reuse: `api`, `toast`, `modal`, `esc`, `fmtBytes`, `mountBulkbar` (move/delete bar for
  table views), `SHEET_COLS` (library table columns), `posterHtml`.
- Metadata comes from OMDb and TMDB official APIs, plus IMDb's official ratings dataset
  (`https://datasets.imdbws.com/title.ratings.tsv.gz`, personal and non-commercial use; the user chose it because
  OMDb has no rating for many newer films). Do not scrape IMDb or Rotten Tomatoes pages.
  OMDb's free key allows 1,000 lookups a day (the user now has a paid key); the bulk fetcher stops when OMDb
  reports a limit. It looks up `BulkFetcher.WORKERS` (6) titles at once and saves results one at a time.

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
