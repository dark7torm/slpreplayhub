"""Desktop app only: things that need your own computer rather than a server.

- Watch in Dolphin: opens replays in Slippi's playback Dolphin (installed by the Slippi Launcher).
- Backups: copies of the database in the data folder, made once a day; restore one from Settings.
- Update check: compares this version with the newest release on GitHub.
- Open at login: starts the app hidden in the menu bar / tray when you log in.
- Notifications: a summary of each game as it's imported (shown by the desktop app's tray code).
"""
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import selectinload

import autoimport
from db import Game, GamePlayer, Player, Session, engine

router = APIRouter()
APP_VERSION = "0.2.3b"
REPO = "dark7torm/slpreplayhub"
APP_NAME = "Slippi Replay Hub"


def need_desktop():
    if not autoimport.DESKTOP:
        raise HTTPException(404, "Only in the desktop app")


def settings():
    return autoimport.watcher.settings


def data_dir() -> Path:
    return Path(os.environ.get("SLP_DATA_DIR", "."))


def home_display(p) -> str:
    return str(p).replace(str(Path.home()), "~", 1) if p else ""


# ================================================================ Watch in Dolphin

def launcher_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Slippi Launcher"
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home())) / "Slippi Launcher"
    return Path.home() / ".config" / "Slippi Launcher"


def find_dolphin() -> Path | None:
    if settings().get("dolphin_path"):
        p = Path(settings()["dolphin_path"]).expanduser()
        if p.suffix == ".app":
            p = p / "Contents" / "MacOS" / "Slippi Dolphin"
        return p if p.exists() else None
    pb = launcher_dir() / "playback"
    for p in (pb / "Slippi Dolphin.app" / "Contents" / "MacOS" / "Slippi Dolphin", pb / "Slippi Dolphin.exe",
              pb / "Slippi_Playback-x86_64.AppImage"):
        if p.exists():
            return p
    return None


def find_iso() -> Path | None:
    if settings().get("iso_path"):
        p = Path(settings()["iso_path"]).expanduser()
        return p if p.is_file() else None
    try:                                         # the ISO you picked in the Slippi Launcher
        d = json.loads((launcher_dir() / "Settings").read_text())
        p = Path((d.get("settings") or d).get("isoPath") or "")
        return p if p.is_file() else None
    except (OSError, ValueError, AttributeError):
        return None


def dolphin_status():
    dolphin, iso = find_dolphin(), find_iso()
    return {"ready": bool(dolphin and iso),
            "dolphin": home_display(dolphin), "dolphin_custom": bool(settings().get("dolphin_path")),
            "iso": home_display(iso), "iso_custom": bool(settings().get("iso_path"))}


_dolphin = {"proc": None}


class PlayIn(BaseModel):
    game_ids: list[int]


@router.post("/api/play")
def play(body: PlayIn):
    """Plays the games in Dolphin, in order. An open Dolphin switches to them instead of opening another."""
    need_desktop()
    from main import game_file
    dolphin, iso = find_dolphin(), find_iso()
    if not dolphin:
        raise HTTPException(400, "Slippi Dolphin not found. Install the Slippi Launcher or set it in Settings")
    if not iso:
        raise HTTPException(400, "Melee ISO not found. Set it in Settings")
    with Session() as db:
        games = {g.id: g for g in db.scalars(select(Game).where(Game.id.in_(body.game_ids)))}
    paths = [str(p) for p in (game_file(games[i]) for i in body.game_ids if i in games) if p]
    if not paths:
        raise HTTPException(404, "Replay file not found")
    comm = data_dir() / "dolphin-playback.json"
    cmd = {"mode": "queue" if len(paths) > 1 else "normal", "replay": paths[0], "isRealTimeMode": False,
           "commandId": secrets.token_hex(8), "queue": [{"path": p} for p in paths]}
    comm.write_text(json.dumps(cmd))
    proc = _dolphin["proc"]
    if not proc or proc.poll() is not None:      # Dolphin watches the file, so a running one just plays the new games
        _dolphin["proc"] = subprocess.Popen([str(dolphin), "-i", str(comm), "-b", "-e", str(iso)],
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"playing": len(paths)}


# ================================================================ backups

BACKUP_KEEP = 10
BACKUP_EVERY = 24 * 3600


def backup_dir() -> Path:
    d = data_dir() / "backups"
    d.mkdir(exist_ok=True)
    return d


def pg_bin(name):
    from pgserver._commands import POSTGRES_BIN_PATH
    return str(POSTGRES_BIN_PATH / (name + (".exe" if sys.platform == "win32" else "")))


def libpq_url():
    return engine.url.set(drivername="postgresql").render_as_string(hide_password=False)


def list_backups():
    out = []
    for f in sorted(backup_dir().glob("*.dump"), key=lambda f: f.stat().st_mtime, reverse=True):
        st = f.stat()
        out.append({"name": f.name, "size": st.st_size,
                    "at": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(),
                    "kind": "before restore" if f.name.startswith("before-restore") else
                            "manual" if f.name.startswith("manual") else "daily"})
    return out


_backup_lock = threading.Lock()


def make_backup(kind="daily") -> str:
    with _backup_lock:
        name = f"{kind}-{datetime.now().strftime('%Y-%m-%d_%H%M%S')}.dump"
        target = backup_dir() / name
        r = subprocess.run([pg_bin("pg_dump"), "-Fc", "-f", str(target), "-d", libpq_url()],
                           capture_output=True, text=True)
        if r.returncode:
            target.unlink(missing_ok=True)
            raise HTTPException(500, "Backup failed: " + (r.stderr.strip()[-200:] or "pg_dump error"))
        dailies = [f for f in sorted(backup_dir().glob("daily-*.dump"), key=lambda f: f.stat().st_mtime)]
        for f in dailies[:-BACKUP_KEEP]:
            f.unlink(missing_ok=True)
        manual = [f for f in sorted(backup_dir().glob("manual-*.dump"), key=lambda f: f.stat().st_mtime)]
        for f in manual[:-BACKUP_KEEP]:
            f.unlink(missing_ok=True)
        before = [f for f in sorted(backup_dir().glob("before-restore-*.dump"), key=lambda f: f.stat().st_mtime)]
        for f in before[:-3]:
            f.unlink(missing_ok=True)
        return name


def backup_loop(stop: threading.Event):
    """A daily backup while the app runs (the first one a minute after it opens)."""
    stop.wait(60)
    while not stop.is_set():
        newest = max((f.stat().st_mtime for f in backup_dir().glob("*.dump")), default=0)
        if time.time() - newest > BACKUP_EVERY:
            try:
                make_backup("daily")
                print("daily backup made")
            except Exception as e:
                print(f"backup: {e!r}")
        stop.wait(3600)


def restore_backup(name: str):
    from main import TRASH_DIR, UPLOAD_DIR
    src = backup_dir() / Path(name).name
    if not src.is_file():
        raise HTTPException(404, "No such backup")
    make_backup("before-restore")                # so a restore can itself be undone
    w = autoimport.watcher
    w.stop()
    engine.dispose()
    try:
        r = subprocess.run([pg_bin("pg_restore"), "--clean", "--if-exists", "--single-transaction", "--no-owner",
                            "-d", libpq_url(), str(src)], capture_output=True, text=True)
        if r.returncode:
            raise HTTPException(500, "Restore failed: " + (r.stderr.strip()[-200:] or "pg_restore error"))
    finally:
        engine.dispose()
        w.start()
    # replays deleted since the backup are still in the trash for 30 days: put them back
    restored = 0
    with Session() as db:
        for path in db.scalars(select(Game.file_path)):
            p = Path(path)
            if not p.exists() and (TRASH_DIR / p.name).exists():
                shutil.move(str(TRASH_DIR / p.name), str(UPLOAD_DIR / p.name))
                restored += 1
    return restored


# ================================================================ update check

_update = {"at": 0, "data": None}


def version_tuple(v):
    """ "v0.2.3" -> (0, 0, 2, 0, 3, 0); a letter patch counts after it: "0.2.3b" -> (..., 3, 2)."""
    out = []
    for x in v.lstrip("v").split("-")[0].split("."):
        m = re.fullmatch(r"(\d+)([a-z]?)", x)
        if not m:
            return (0,)
        out += [int(m[1]), ord(m[2]) - 96 if m[2] else 0]
    return tuple(out)


def check_update(force=False):
    if not force and _update["data"] and time.time() - _update["at"] < 6 * 3600:
        return _update["data"]
    try:
        r = httpx.get(f"https://api.github.com/repos/{REPO}/releases/latest", timeout=5,
                      headers={"Accept": "application/vnd.github+json", "User-Agent": "slippi-replay-hub"})
    except httpx.HTTPError:
        return {"state": "offline"}
    if r.status_code == 404:
        data = {"state": "none"}
    elif not r.is_success:
        return {"state": "offline"}
    else:
        rel = r.json()
        latest = rel.get("tag_name") or ""
        newer = version_tuple(latest) > version_tuple(APP_VERSION)
        data = {"state": "available" if newer else "current", "latest": latest.lstrip("v"), "url": rel.get("html_url")}
    _update.update(at=time.time(), data=data)
    return data


# ================================================================ open at login

LAUNCH_AGENT = Path.home() / "Library" / "LaunchAgents" / "dev.slpreplayhub.app.plist"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def app_bundle() -> Path | None:
    """Where the built app is. None when running from source (there's nothing to open at login)."""
    if not getattr(sys, "frozen", False):
        return None
    exe = Path(sys.executable)
    return exe.parents[2] if sys.platform == "darwin" else exe


def login_item_enabled() -> bool:
    if sys.platform == "darwin":
        return LAUNCH_AGENT.exists()
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
                winreg.QueryValueEx(k, APP_NAME)
                return True
        except OSError:
            return False
    return False


def set_login_item(on: bool):
    app = app_bundle()
    if on and not app:
        raise HTTPException(400, "Only in the built app")
    if sys.platform == "darwin":
        if on:
            LAUNCH_AGENT.parent.mkdir(parents=True, exist_ok=True)
            LAUNCH_AGENT.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>dev.slpreplayhub.app</string>
  <key>ProgramArguments</key><array>
    <string>/usr/bin/open</string><string>-g</string><string>-a</string><string>{app}</string>
    <string>--args</string><string>--background</string>
  </array>
  <key>RunAtLoad</key><true/>
</dict></plist>
""")
        else:
            LAUNCH_AGENT.unlink(missing_ok=True)
    elif sys.platform == "win32":
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if on:
                winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, f'"{app}" --background')
            else:
                try:
                    winreg.DeleteValue(k, APP_NAME)
                except OSError:
                    pass
    else:
        raise HTTPException(400, "Not available on this system")


# ================================================================ notifications

def game_summary(game_id: int) -> tuple[str, str] | None:
    """('You won vs Ember', 'Falco vs Sheik · Battlefield · 2 stocks') for a notification."""
    with Session() as db:
        g = db.scalar(select(Game).options(selectinload(Game.players).selectinload(GamePlayer.player))
                      .where(Game.id == game_id))
        if not g:
            return None
        ps = sorted(g.players, key=lambda p: p.port)
        me = next((p for p in ps if p.player and p.player.is_me), None)
        if me is None:                           # not assigned yet: find you by the tag or code you used before
            from main import known_as
            for p in ps:
                hits = known_as(db, p.tag, p.connect_code)
                if hits and db.get(Player, hits[0][0]).is_me:
                    me = p
                    break
        name = lambda p: (p.player.name if p.player else None) or p.tag or p.connect_code or p.character
        if me and len(ps) == 2:
            opp = next(p for p in ps if p is not me)
            head = (f"You won vs {name(opp)}" if me.won else f"You lost to {name(opp)}") if me.won is not None \
                else f"You vs {name(opp)}"
            chars = f"{me.character} vs {opp.character}"
            left = me.stocks_left if me.won else opp.stocks_left
        else:
            head = " vs ".join(name(p) for p in ps)
            chars = " vs ".join(p.character or "?" for p in ps)
            left = max((p.stocks_left or 0) for p in ps) if ps else 0
        parts = [chars, g.stage or ""] + ([f"{left} stock{'s' if left != 1 else ''} left"] if left else [])
        return head, " · ".join(x for x in parts if x)


# ================================================================ API

class DesktopIn(BaseModel):
    notify: bool | None = None
    open_at_login: bool | None = None
    dolphin_path: str | None = None
    iso_path: str | None = None


def desktop_status():
    return {
        "notify": settings().get("notify", True),
        "open_at_login": login_item_enabled(),
        "login_available": bool(app_bundle()) and sys.platform in ("darwin", "win32"),
        "dolphin": dolphin_status(),
        "backups": list_backups(),
        "version": APP_VERSION,
    }


@router.get("/api/desktop")
def get_desktop():
    need_desktop()
    return desktop_status()


@router.put("/api/desktop")
def put_desktop(body: DesktopIn):
    need_desktop()
    s = settings()
    if body.notify is not None:
        s["notify"] = body.notify
    for key in ("dolphin_path", "iso_path"):
        if key in body.model_fields_set:
            val = (getattr(body, key) or "").strip()
            if val and not Path(val).expanduser().exists():
                raise HTTPException(400, "That file doesn't exist")
            if val:
                s[key] = str(Path(val).expanduser())
            else:
                s.pop(key, None)
    autoimport.watcher.save()
    if body.open_at_login is not None:
        set_login_item(body.open_at_login)
    return desktop_status()


@router.post("/api/desktop/backups")
def backup_now():
    need_desktop()
    make_backup("manual")
    return desktop_status()


class RestoreIn(BaseModel):
    name: str


@router.post("/api/desktop/backups/restore")
def backup_restore(body: RestoreIn):
    need_desktop()
    restored = restore_backup(body.name)
    return {**desktop_status(), "files_restored": restored}


@router.get("/api/desktop/update")
def update_check(force: bool = False):
    need_desktop()
    return {"version": APP_VERSION, **check_update(force)}


_stop = threading.Event()


def start():
    if autoimport.DESKTOP:
        threading.Thread(target=backup_loop, args=(_stop,), name="backups", daemon=True).start()


def stop():
    _stop.set()
