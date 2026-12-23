# slpreplayhub
## Running locally

### Requirements

- [Git](https://git-scm.com/)
- [Docker Desktop](https://www.docker.com/products/docker-desktop/) (on Windows it needs WSL 2)

Python, Postgres, and a virtual environment are not needed. Everything runs in containers.


### Setup

From the project folder:

```
docker compose up --build -d
```

Then open http://localhost:8000, on startup the API waits for Postgres, creates any missing tables and adds any new columns. Nothing needs to run by hand, on the first start or later.

Optional settings go in a `.env` file next to `docker-compose.yml`:

| Variable | What it's for |
|---|---|
| `STARTGG_TOKEN` | Looking up events on start.gg. Without it, everything else still works. |

Interactive API docs are at http://localhost:8000/docs.

### Features worth knowing

- **To review:** "save set" saves a likely set in one click. It names the players from connect codes and tags
  you've used before, and opens the full dialog only when it can't tell who someone is.
- **Notes:** each set has a notes box, and each game has a Note link.
- **Undo:** deleting, merging and clearing show an Undo bar for a few seconds instead of asking first. Deleted
  replay files go to `data/trash/` and are removed after 30 days.
- **Replay stats:** every game is read for L-cancels, openings, neutral wins, damage per opening and kill
  moves. Older games are filled in automatically at startup. They show on the Data tab and on head-to-head pages.
- **Head-to-head:** click an opponent's name (in My Hub, Explorer or Data) for your record, sets, stages and
  matchups against them.
- **Explorer:** Export CSV downloads what's on screen.
- **Remembers where you were:** reloading keeps the tab, filters and Explorer view. Back and Forward work.
- **Keyboard shortcuts:** press `?` to see them (`/` search, `j`/`k` move, `x` select, `g` then a letter to
  switch tabs).

### Everyday use

| Task | Command |
|---|---|
| Start | `docker compose up -d` (both containers also restart on their own after a reboot, once Docker Desktop is running) |
| Stop (data is kept) | `docker compose down` |
| Watch API logs | `docker compose logs -f api` |
| Rebuild after changing `requirements.txt` or the Dockerfile | `docker compose up --build -d` |
| Open a database shell | `docker compose exec db psql -U slp -d slp` |

Code changes in `backend/` reload automatically.

### Data

- The database lives in a Docker volume (`pgdata`), and uploaded replays are saved in `./data/slp/`. Neither is in git.
- Back up the database: `docker compose exec db pg_dump -U slp slp > slp_backup.sql`
- Restore it on a fresh setup (start everything once, then run this and restart the API with `docker compose restart api`):
  `docker compose exec -T db psql -U slp -d slp < slp_backup.sql`
- Start over from scratch (deletes all data): `docker compose down -v`, then `rm -rf data`.

### Troubleshooting

- **Port already in use:** change the left-hand number in the `ports:` lines of `docker-compose.yml` (for example `"8001:8000"`).
- **`relation "..." does not exist`:** the API creates tables at startup, so restart it: `docker compose restart api`.
- **start.gg lookup says the token isn't set:** check `.env`, then run `docker compose up -d` again.
- **Page looks out of date:** hard-refresh with Cmd-Shift-R (Ctrl-Shift-R on Windows and Linux).

## Desktop app

The same app also comes as a desktop application for macOS and Windows that needs no Docker. It runs the
same backend against a Postgres server that ships inside the app ([pgserver](https://github.com/orm011/pgserver)),
and shows the page in its own window ([pywebview](https://pywebview.flowrl.com/)). Docker stays the way to develop it.

What the app adds:

- **Auto-import.** It watches your Slippi replay folder (`Documents/Slippi` by default) and imports each game
  a few seconds after it ends. New games show up in To review. Pause it from the panel on My Hub.
- **Settings.** The Settings tab sets the replay folder, turns auto-import on or off, imports everything
  already in the folder, picks which player is you, and holds your start.gg token. The app doesn't read the
  Docker `.env`, so paste the token here once.
- **Menu bar / tray icon.** Shows how many games are waiting in To review, whether auto-import is on and when
  the last game came in. Closing the window keeps the app running there; Quit (or Cmd-Q on macOS) stops it and
  its database.
- **Notifications.** A notification for each game auto-import brings in (turn it off in Settings). On macOS
  they're sent through AppleScript, so they show as coming from Script Editor.
- **Watch in Dolphin.** Plays a game or a whole set in Slippi's playback Dolphin. It finds the Dolphin and the
  Melee ISO that Slippi Launcher uses; Settings can point it somewhere else.
- **Backups.** A copy of the database is made once a day in the data folder's `backups/` (the last 10 are kept).
  Settings has "Back up now" and a restore that makes one more backup first.
- **Open at login** and an **update check**, both in Settings. Open at login works only in the built app.

Everything the app keeps is in one folder: `~/Library/Application Support/Slippi Replay Hub` on macOS,
`%LOCALAPPDATA%\Slippi Replay Hub` on Windows (the database, the replays, `backups/`, `trash/`, `settings.json` and `app.log`).

### Building it

| | Command | Result |
|---|---|---|
| macOS | `desktop/build.sh` | `desktop/dist/Slippi Replay Hub.app` |
| Windows | `desktop\build.ps1` | `desktop\dist\Slippi Replay Hub\Slippi Replay Hub.exe` |

Each builds for the computer it runs on. To turn a build into something to hand out, `desktop/make_dmg.sh` makes
`desktop/dist/Slippi-Replay-Hub-mac.dmg` (open it, drag the app onto Applications), and on Windows
`iscc /DAppVersion=0.2.0 desktop\installer.iss` ([Inno Setup](https://jrsoftware.org/isinfo.php)) makes
`desktop\dist\Slippi-Replay-Hub-Setup.exe`, which installs for the current user with Start menu and desktop shortcuts.

### Releasing it

Raise `APP_VERSION` in `backend/desktop_api.py`, commit and push, then push a matching tag:

```
git tag v0.2.0
git push origin v0.2.0
```

The GitHub Actions workflow in `.github/workflows/desktop.yml` builds both on GitHub's machines and attaches
`Slippi-Replay-Hub-mac.dmg` and `Slippi-Replay-Hub-Setup.exe` to a release with install notes. Send people
`https://github.com/dark7torm/slpreplayhub/releases/latest`. It can also be run by hand from the Actions tab (the
files are then under the run's Artifacts). The app's update check compares `APP_VERSION` with the newest release.

The builds aren't signed (that needs a paid Apple Developer ID and a Windows code-signing certificate), so the
first open shows a warning. On macOS: try to open it once, then System Settings > Privacy & Security > Open
Anyway. On Windows SmartScreen: More info, then Run anyway. The Mac build is for Apple silicon only.

### Opening it

Double-click `desktop/dist/Slippi Replay Hub.app` in Finder (ignore the plain `Slippi Replay Hub` folder next to
it, which is left over from the build). Drag it to Applications or the Dock to keep it handy.

The app is a snapshot of the code from when it was built, so edits to `backend/` don't show up in it until you
build again. Quit it first (a second launch just brings back the copy that's already open):

```
osascript -e 'tell application "Slippi Replay Hub" to quit'
desktop/build.sh
open "desktop/dist/Slippi Replay Hub.app"
```

If you keep a copy in Applications, replace it with the new build. Your games and settings stay in the data
folder above, so rebuilding never loses anything.

### Running it from source

```
python3 -m venv desktop/.venv
desktop/.venv/bin/pip install -r desktop/requirements.txt
desktop/.venv/bin/python desktop/app.py
```

This opens the same window and data but reads the code straight from the project, so there's nothing to rebuild:
reload the window (Cmd-R) after changing `index.html`, or stop it with Ctrl-C and start it again after changing
Python. Quit the built app first.

### Moving your Docker data into the app

With the Docker setup running and the app quit:

```
desktop/.venv/bin/python desktop/copy_from_docker.py
```

It copies games, sets, players, videos, notes, shared links and the replay files. The Docker database is only read.
Add `--replace` if the app already has games you want to overwrite.

