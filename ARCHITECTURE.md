# How Slippi Replay Hub is built

This explains what the app does, which packages it uses, and how the parts fit together. For installing and
running it, see [README.md](README.md).

## Low Level

There is one backend and one page. They run in one of two ways:

```
                 ┌──────────────────────── the same in both ────────────────────────┐
                 │                                                                  │
 browser or  ──► │  backend/static/index.html  ──fetch──►  FastAPI app (backend/)   │ ──► Postgres
 app window      │  (plain HTML, CSS and JS)               main.py + *_api.py       │
                 │                                         parse.py reads .slp files│ ──► replay files
                 └──────────────────────────────────────────────────────────────────┘

 Docker setup:  uvicorn in a container, Postgres in a second container, replays in ./data/slp
 Desktop app:   desktop/app.py starts Postgres (pgserver) and uvicorn in-process, opens a pywebview window,
                adds a menu-bar icon (tray.py) and turns on the desktop-only routers
```

The backend doesn't know which mode it's in except through environment variables:

| Variable | Set by | Effect |
|---|---|---|
| `DATABASE_URL` | docker-compose.yml, or desktop/app.py | Which Postgres to use |
| `SLP_DATA_DIR` | desktop/app.py | Where replays, trash and backups live (default: `<project>/data`) |
| `SLP_DESKTOP=1` | desktop/app.py | Turns on auto-import, Dolphin, backups, login item and update check |
| `STARTGG_TOKEN` | `.env` (Docker) | start.gg lookups; the desktop app keeps the token in `settings.json` instead |

## Packages

### Backend (`backend/requirements.txt`)

| Package | Used for |
|---|---|
| **FastAPI** (with Starlette, Pydantic) | The web API: routes, request validation, file uploads, streaming responses, serving the page |
| **uvicorn** (with uvloop, httptools, watchfiles, websockets) | The server that runs FastAPI. In Docker `--reload` restarts it when code changes |
| **python-multipart** | Reading uploaded files and form fields |
| **SQLAlchemy 2** | The database models (`db.py`) and every query |
| **psycopg 3** + **psycopg-binary** | The Postgres driver SQLAlchemy talks through. The binary package ships its own `libpq` |
| **py-slippi** | Reading `.slp` replays that the fast reader in `parse.py` can't handle |
| **py-ubjson** | Reading the replay's metadata block (`.slp` files are UBJSON) |
| **httpx** | Outgoing HTTP: start.gg GraphQL, YouTube oEmbed, GitHub releases |
| **python-dotenv**, **PyYAML**, **click** and others | Pulled in by uvicorn/FastAPI; not used directly |

The Python standard library does a lot of the work: `zipfile` (zip import and downloads), `hashlib` (duplicate
detection), `csv` (Explorer export), `struct` (the fast replay reader), `threading` (background jobs) and
`subprocess` (Dolphin, `pg_dump`, `pg_restore`, notifications).

### Desktop app (`desktop/requirements.txt`, which also installs everything above)

| Package | Used for |
|---|---|
| **pgserver** | A full Postgres (server plus `pg_dump`, `pg_restore`, `psql`) that installs with pip, so the app needs no separate database install |
| **pywebview** | The native window (WebKit on macOS, Edge WebView2 on Windows) that shows the page, plus file and folder pickers |
| **pystray** | The tray icon on Windows and Linux. On macOS the icon is built with AppKit (PyObjC, which pywebview installs) |
| **PyInstaller** | Packs Python, the packages, Postgres and the page into `Slippi Replay Hub.app` / `.exe` |
| **Inno Setup** (Windows tool, not a Python package) | Builds the Windows installer |
| **Pillow** | Only for `make_icon.py`, which draws the app icon |

### Frontend

None. `backend/static/index.html` is a single file of HTML, CSS and JavaScript, with no framework and no build
step. It uses browser features directly: `fetch`, `<dialog>`, the Popover API (dropdowns), `localStorage`,
`history.pushState`, and the YouTube embed's `postMessage` API.

### Tooling

| Tool | Used for |
|---|---|
| **Docker Compose** | Runs the `api` (Python 3.11) and `db` (Postgres) containers for development |
| **GitHub Actions** (`.github/workflows/desktop.yml`) | On a `v*` tag, builds the macOS and Windows apps and attaches them to a release |

## Files

| File | What's in it |
|---|---|
| `backend/main.py` | The FastAPI app, its startup, and most routes: upload, search, sets, players, To review, downloads, shares, zip import, library, Explorer |
| `backend/db.py` | SQLAlchemy models and the engine |
| `backend/setup_db.py` | Waits for Postgres, creates missing tables, adds missing columns |
| `backend/parse.py` | Reads `.slp` files: players, characters, stage, result, and replay stats |
| `backend/stats_api.py` | Data tab, head-to-head and win prediction routes (`/api/stats/...`) |
| `backend/stats_core.py` | The math behind them (records, trends, the prediction model). No database code |
| `backend/videos_api.py` | Coaching videos and VODs |
| `backend/settings_api.py` | The Settings page: you, the start.gg token, the data folder |
| `backend/autoimport.py` | Desktop only: watches the Slippi folder |
| `backend/desktop_api.py` | Desktop only: Dolphin, backups, open at login, update check, notification text. Holds `APP_VERSION` |
| `backend/static/index.html` | The whole interface |
| `desktop/app.py` | Starts the desktop app |
| `desktop/tray.py` | Menu-bar / tray icon and notifications |
| `desktop/SlippiReplayHub.spec` | PyInstaller build recipe |
| `desktop/build.sh`, `desktop/build.ps1` | Build scripts for macOS/Linux and Windows |
| `desktop/make_dmg.sh`, `desktop/installer.iss` | Turn a build into a Mac disk image or a Windows installer |
| `desktop/copy_from_docker.py` | Copies the Docker database and replays into the app |
| `desktop/make_icon.py` | Draws the app icon |

## Data model (`db.py`)

```
Player ──< GamePlayer >── Game >── GameSet
 name        port            file_hash, path       label, event, round,
 is_me       tag, code       stage, played_at      best_of, link, played_on,
             character       winner_port, notes    notes
             player_id ─┐    stats_v
             stats cols  └── (which Player this slot is, once you've named it)

Video ──< VideoSet >── GameSet        Share ──< ShareItem (a set or a game)
  └──< VideoMark >── Game (timestamp)   token, expires_at, revoked
```

- A **Game** is one replay file. Its file is kept under `data/slp/` named by the SHA-256 of its contents, so
  the same replay uploaded twice is caught as a duplicate.
- A **GamePlayer** is one port in a game: the in-game tag and connect code, the character and costume, and the
  replay stats. `player_id` links it to a **Player** once you've said who it is.
- A **GameSet** groups games. Games with no set are what To review shows.
- **Video**, **VideoSet** and **VideoMark** attach a YouTube video to sets and mark where each game starts.
- **Share** and **ShareItem** make a private download link for some sets or games.

Schema changes need no migration tool. At startup `setup_db.prepare_database()` creates missing tables and
runs `ALTER TABLE … ADD COLUMN` for any model column the table lacks. That's how notes and stats were added to
existing databases.

## Startup

The FastAPI `lifespan` in `main.py` runs at startup:

1. `prepare_database()`: waits for Postgres, creates tables, adds columns.
2. `empty_trash()`: deletes replays that have been in the trash over 30 days.
3. Starts a background thread, `backfill_stats()`, which works out replay stats for any game with an older
   `stats_v`.
4. `autoimport.start()` and `desktop_api.start()` (the daily backup thread). Both do nothing unless
   `SLP_DESKTOP=1`.

On shutdown it stops the backup thread and the folder watcher.

## Features and how they work

### Importing replays

- **Upload** (`POST /api/upload`, one request per file): `import_replay()` hashes the bytes, skips
  duplicates, parses with `parse.py`, saves the file, and inserts a Game with its GamePlayers. The page uploads
  several files one after another and shows each one's status. "Skip empty replays" uses
  `is_empty_replay()`, which checks the file header, so zero-frame recordings are dropped instead of
  reported as errors. `failure_reason()` turns parse errors into readable messages.
- **Zip import** (`POST /api/import-zip`): reads the archive with `zipfile`, keeps the replays where one of
  your tags or characters (and optionally costumes) is playing, and groups them into likely sets. It answers
  with a **StreamingResponse** of newline-delimited JSON, so the page can show progress while it works (read
  with `response.body.getReader()`).
- **Auto-import** (desktop, `autoimport.py`): a thread runs `watchfiles.watch()` on the Slippi folder. Slippi
  writes a replay while the game is being played, so a file is imported only after it has stopped changing for
  a few seconds, with retries if it still can't be read. Listeners get `(game_id, from_scan)`; the desktop
  app uses that to send notifications. "Import everything" runs a one-off scan instead, which never notifies.

### Reading a replay (`parse.py`)

- **Fast path** (`_read_fast`): walks the raw event stream with `struct`, using byte offsets from the Slippi
  replay spec. It reads the game-start event (stage, characters, ports), post-frame events (stocks, percent,
  action state, last attack, L-cancel) and the game-end event. The metadata block is read with `ubjson` for
  tags, connect codes and the date. This takes about 0.03 s per replay.
- **Fallback** (`_read_full`): `py-slippi`'s `Game` parser, for files the fast path can't read.
- **Replay stats** (`_Stats`), computed in the same pass:
  - **L-cancel %** from the L-cancel byte on landing frames.
  - **Openings** and **punishes**: a punish starts when a player is hit while not already being hit, and ends
    once the victim has been in control for 45 frames or loses a stock (as Slippi's own stats do).
  - **Neutral wins** are openings that didn't come out of a punish; **counter hits** are the ones that did.
  - **Damage per opening** and **openings per kill**.
  - **Kill moves**: the attacker's "last attack landed" move ID when the victim loses a stock, named with the
    `MOVES` table.

  Changing these calculations means bumping `STATS_VERSION`; `backfill_stats()` then works the stats out
  again for every game.

### To review and saving sets

- `GET /api/pipeline` groups games with no set into likely sets: the same two players, each game within 30
  minutes of the one before.
- **save set** (`POST /api/pipeline/save`): `known_as()` resolves each side to a Player, first by connect code
  and then by tag, from games you've named before. If both sides resolve, it creates the set (your name first,
  dated from the first game) in one step. If not, it returns the unknown slots and the page opens the full
  dialog instead.
- **edit and save** opens the dialog, which suggests names (`/api/tag-suggestions`) and can look up a start.gg
  link (`/api/lookup-link`, a GraphQL request through httpx) to fill in the event, round and date. parry.gg
  links are saved but not looked up.

### Browsing: My Hub, All games, Explorer

- **My Hub** (`/api/library`): your games grouped as folders (character, then opponent, then event), each with
  a winrate bar, plus a searchable list of every player.
- **All games** (`/api/games`): one query builder, `game_filter_query()`, handles every filter: tag or
  connect code, character, opponent character, stage, event, and "no set yet". Zip downloads of a search use
  the same builder.
- **Explorer** (`POST /api/explore`): pick what to group by and filter on, and get either rows or grouped
  totals. **Export CSV** (`/api/explore/csv`) runs the same query and writes it with Python's `csv` module.

### Data tab and head-to-head

- `stats_api.load_games()` loads your games once, as plain dicts: your character, theirs, the stage, the
  result, and both sides' replay stats. `stats_core.py` does the math on that list, with no database code.
- **Dashboard** (`/api/stats/dashboard`): record, winrate over time (`timeline`, `monthly`), matchups,
  stages, opponents, recent sets, and the **tech** card (your L-cancel %, neutral wins and so on next to your
  opponents') and **kill moves**.
- **Head-to-head** (`/api/stats/h2h/{player_id}`): the same calculations limited to one opponent, plus a list
  of sets with their games, stage picks (after each game the loser picks, so the picks are credited to the
  loser), and matchups.
- **Win prediction** (`/api/stats/predict`): a small L2-regularized logistic regression (`stats_core.fit`)
  trained on your games, with features for opponent, matchup and stage. `score_probs()` turns the chance of
  winning one game into the chance of winning a best-of-3 or best-of-5.

### Videos: Coaching and VODs (`videos_api.py`)

- A Video is a YouTube link, either a coaching session or a set recording. Its title comes from YouTube's
  oEmbed endpoint (httpx).
- VODs link to sets, and each game can have a start time (VideoMark).
- The page plays videos in a `youtube-nocookie.com` iframe that docks beside the list, and controls it
  (seek, play) through YouTube's `postMessage` API, so clicking a game jumps to it.

### Downloads and shared links

- Downloads of a game, a set or a selection are built with `zipfile` in a temporary file and sent with
  `FileResponse`. A `BackgroundTask` deletes the temporary file afterward. Files are named after the players
  and characters, in a folder per set.
- **Shared links** (`/api/shares`) make a random token (`secrets`), with an optional expiry date. `/s/{token}`
  serves the zip to anyone who has the link, until it expires or is revoked.

### Notes, deleting and undo

- Sets and games each have a `notes` column, saved with `PATCH /api/sets/{id}` and `PATCH /api/games/{id}`. The
  page autosaves set notes shortly after you stop typing.
- **Undo** is on the page's side: `later()` hides the rows right away and shows the Undo bar, and only sends the
  delete or merge request after 6 seconds. Undo cancels it, and leaving the page sends it at once (`fetch` with
  `keepalive`).
- Deleted replay files are moved to `data/trash/` instead of being erased, so a restored backup can find them
  again. They're removed after 30 days.

### The page itself (`index.html`)

- **State and the URL**: the current view (`view`) is written to the address bar's hash with `pushState`, so
  Back and Forward work. It is also saved in `localStorage`, so a reload or relaunch opens where you were.
  Data and Explorer filters are remembered the same way.
- **Dropdowns**: every `<select>` is replaced with a styled button and a popup list (`enhanceSelect`). The real
  `<select>` stays hidden underneath and still holds the value, so the rest of the code reads and sets
  `select.value` as usual. A `MutationObserver` keeps the button in sync when options change and enhances
  selects added later. The popup uses the Popover API so it shows above dialogs. Lists over 10 options get a
  search box.
- **Keyboard shortcuts**: one `keydown` handler. It ignores keys while you're typing or a dialog is open. `?`
  lists the shortcuts.
- **Charts** are plain HTML and CSS (bars, strips of dots), with no chart library.
- **Desktop extras**: when `window.pywebview.api` exists, folder and file pickers use the native dialogs.
  Desktop-only Settings groups show only when `/api/desktop` responds.

### Settings (`settings_api.py`)

- Which player is you (`Player.is_me`), and the start.gg token. The token is checked against start.gg before
  it's saved and only its last 4 characters are shown again.
- Desktop: the replay folder, auto-import on/off, "Import everything", opening the data folder, Dolphin and ISO
  paths, notifications, open at login, backups and the update check.

## Desktop-only features

### The app shell (`desktop/app.py`)

1. Checks whether a copy is already running (by asking port 8765 for `/api/watch`). If one is, it calls
   `/api/desktop/show` to bring that window forward and exits.
2. Starts Postgres with `pgserver.get_server()` in the data folder. pgserver passes the socket folder to
   Postgres unquoted, so when that path has a space (as "Application Support" does) the socket goes in a
   private temp folder instead. The data itself stays in the data folder.
3. Sets `DATABASE_URL`, `SLP_DATA_DIR` and `SLP_DESKTOP=1`, then runs uvicorn in a background thread on
   `127.0.0.1:8765` (or any free port if 8765 is taken).
4. Opens a pywebview window on that address. `--background` (used by open at login) starts it hidden.
5. Starts the tray icon, and stops Postgres when you quit.

Closing the window only hides it, so auto-import keeps running. Quit from the menu bar or Cmd-Q stops
everything.

### Menu bar / tray (`desktop/tray.py`)

- On macOS it's an `NSStatusItem` made with AppKit, because pywebview already owns the main thread there. On
  Windows and Linux it's pystray.
- Shows the number of games in To review (`autoimport.review_count()`), whether auto-import is on, and the last
  import.
- Notifications: `osascript display notification` on macOS (so they appear as Script Editor), and pystray's
  `notify` elsewhere. The text comes from `desktop_api.game_summary()`, for example "You won vs Duhaime" with the
  characters and stage underneath.

### Watch in Dolphin (`desktop_api.py`, `POST /api/play`)

- Finds Slippi Launcher's playback Dolphin, and reads the Melee ISO path from the Launcher's own settings file.
  Either can be overridden in Settings.
- Writes a playback file (`dolphin-playback.json`) with a queue of replay paths and a fresh `commandId`, then
  starts `Slippi Dolphin -i <that file> -b -e <iso>`.

### Backups

- Once a day (first check a minute after launch), `pg_dump -Fc` from pgserver's bundled tools writes
  `backups/daily-<date>.dump`. The last 10 daily and 10 manual backups are kept.
- **Restore** first makes a `before-restore` backup, then:
  1. Stops the folder watcher and closes the database connections.
  2. Runs `pg_restore --clean --if-exists --single-transaction`.
  3. Moves any replay files the restored games need back out of the trash.

### Open at login and the update check

- Open at login is a LaunchAgent plist in `~/Library/LaunchAgents` on macOS (runs `open -g -a … --args
  --background`), and the `HKCU\…\Run` registry key on Windows. It's only offered in the built app.
- The update check asks the GitHub API for the repo's latest release, compares it with `APP_VERSION`, and
  caches the answer for 6 hours.

## Building the app

`desktop/build.sh` (or `build.ps1`) installs `desktop/requirements.txt` into `desktop/.venv` and runs PyInstaller
with `SlippiReplayHub.spec`. The spec:

- Bundles every `backend/*.py` module, `backend/static/` (the page), `desktop/assets/` (icons), pgserver's
  Postgres programs, and py-slippi's data files.
- Reads `APP_VERSION` from `desktop_api.py` and writes it into the macOS `Info.plist`.
- Makes sure the top-level `libpq.5.dylib` is psycopg's copy. pgserver ships an older `libpq` with the same
  name. Without this step the build sometimes keeps pgserver's copy, and the app crashes as it starts.
- Produces a windowed app with no console, `Slippi Replay Hub.app` on macOS and a folder with the `.exe` on
  Windows.

To hand it out, `desktop/make_dmg.sh` copies the app without Finder/iCloud attributes, gives the whole bundle
one ad-hoc signature (`codesign --sign -`, so macOS calls it unverified instead of damaged) and packs it with
`hdiutil` into a disk image with an Applications shortcut. On Windows, `desktop/installer.iss` is an Inno Setup
script that makes a per-user `Setup.exe`: no admin prompt, Start menu and desktop shortcuts, an uninstaller, and
it removes the open-at-login registry value on uninstall. The data folder is never touched by either.

The builds aren't signed with a paid certificate. Pushing a `v*` tag runs the build, `make_dmg.sh` and Inno Setup
on GitHub's macOS and Windows machines and attaches the `.dmg` and `Setup.exe` to a release. That release is
what the app's update check finds.

## Outside services

| Service | Called from | When |
|---|---|---|
| start.gg GraphQL API | `main.py`, `settings_api.py` | Looking up an event link; checking a new token |
| YouTube oEmbed | `videos_api.py` | Adding a video (to get its title) |
| YouTube embed (`youtube-nocookie.com`) | `index.html` | Playing a video |
| GitHub API | `desktop_api.py` | Update check, at most every 6 hours |

Everything else stays on your computer.
