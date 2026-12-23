"""Desktop app only: watch the Slippi replay folder and import new games as they're saved.

Slippi writes a replay while the game is played, so a file counts as finished once it has stopped
changing for a few seconds. New games land in "To review", like any other upload.
Nothing here runs unless the desktop app sets SLP_DESKTOP=1 (the Docker setup can't see your folders).
"""
import json
import os
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from db import Game, Session

DESKTOP = os.environ.get("SLP_DESKTOP") == "1"
SETTLE_SECONDS = 5          # unchanged this long = the game is over
RETRY_SECONDS = 30          # a file that didn't read yet (still recording?) is tried again
RETRY_FOR = 30 * 60         # ...for up to half an hour after it last changed

router = APIRouter()
hooks = {"show": None}      # the desktop app fills these in


def settings_path() -> Path:
    return Path(os.environ.get("SLP_DATA_DIR", ".")) / "settings.json"


def default_folder() -> str:
    home = Path.home()
    for p in (home / "Documents" / "Slippi", home / "Slippi"):
        if p.is_dir():
            return str(p)
    return str(home / "Documents" / "Slippi")


def now_iso():
    return datetime.now(timezone.utc).isoformat()


class Watcher:
    def __init__(self):
        self.lock = threading.Lock()
        self.import_lock = threading.Lock()   # the watcher and a folder scan take turns, so one file is never added twice
        self.thread = None
        self.stop_event = threading.Event()
        self.settings = {"folder": default_folder(), "enabled": True}
        self.imported = 0                      # games added since the app started
        self.recent = deque(maxlen=20)         # newest first
        self.scan = {"running": False, "done": 0, "total": 0, "imported": 0}
        self.listeners = []                    # fn(game id, from_scan) after each import (tray, notifications)

    # ---------- settings
    def load(self):
        try:
            self.settings.update(json.loads(settings_path().read_text()))
        except (OSError, ValueError):
            pass

    def save(self):
        settings_path().write_text(json.dumps(self.settings, indent=2))

    # ---------- watching
    def start(self):
        self.stop()
        folder = Path(self.settings["folder"]).expanduser()
        if not (self.settings["enabled"] and folder.is_dir()):
            return
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, args=(folder, self.stop_event),
                                       name="slp-watch", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=5)
        self.thread = None

    def _run(self, folder: Path, stop: threading.Event):
        from watchfiles import Change, watch
        pending = {}                           # path -> (time it last changed, retry deadline)
        is_slp = lambda change, path: path.lower().endswith(".slp")
        for changes in watch(folder, watch_filter=is_slp, stop_event=stop, recursive=True,
                             yield_on_timeout=True, rust_timeout=2000):
            t = time.monotonic()
            for change, path in changes:
                if change == Change.deleted:
                    pending.pop(path, None)
                else:
                    pending[path] = (t, t + RETRY_FOR)
            for path, (changed, deadline) in list(pending.items()):
                if t - changed < SETTLE_SECONDS:
                    continue
                result = self.import_file(Path(path))
                if result in ("ok", "duplicate", "gone") or t > deadline:
                    pending.pop(path)
                else:                          # not readable yet: maybe still recording
                    pending[path] = (t + RETRY_SECONDS - SETTLE_SECONDS, deadline)

    def import_file(self, path: Path, quiet_failures=False, from_scan=False) -> str:
        from main import import_replay         # here, not at the top: main imports this module
        try:
            data = path.read_bytes()
        except OSError:
            return "gone"
        try:
            with self.import_lock, Session() as db:
                r = import_replay(db, path.name, data, skip_empty=True)
        except Exception as e:                 # never let one bad file stop the watcher
            print(f"auto-import: {path.name}: {e!r}")
            r = {"status": "failed", "error": "couldn't be saved"}
        status = r["status"]
        if status == "ok":
            with self.lock:
                self.imported += 1
        if status == "ok" or (status == "failed" and not quiet_failures):
            self.recent.appendleft({"filename": path.name, "status": status,
                                    "error": r.get("error"), "at": now_iso()})
        if status == "ok":
            for fn in self.listeners:
                try:
                    fn(r["id"], from_scan)
                except Exception:
                    pass
        return status

    # ---------- one-off scan of everything already in the folder
    def start_scan(self):
        if self.scan["running"]:
            return
        folder = Path(self.settings["folder"]).expanduser()
        if not folder.is_dir():
            raise HTTPException(400, "That folder doesn't exist")
        threading.Thread(target=self._scan, args=(folder,), name="slp-scan", daemon=True).start()

    def _scan(self, folder: Path):
        self.scan = {"running": True, "done": 0, "total": 0, "imported": 0}
        try:
            with Session() as db:              # Slippi names files by date and time, so a known name is a known game
                known = set(db.scalars(select(Game.filename)))
            files = [p for p in folder.rglob("*.slp") if p.name not in known]
            self.scan["total"] = len(files)
            for p in files:
                if self.import_file(p, quiet_failures=True, from_scan=True) == "ok":
                    self.scan["imported"] += 1
                self.scan["done"] += 1
        finally:
            self.scan["running"] = False

    def status(self):
        folder = Path(self.settings["folder"]).expanduser()
        return {
            "available": DESKTOP,
            "enabled": self.settings["enabled"],
            "folder": str(folder),
            "folder_display": str(folder).replace(str(Path.home()), "~", 1),
            "folder_exists": folder.is_dir(),
            "watching": bool(self.thread and self.thread.is_alive()),
            "imported": self.imported,
            "recent": list(self.recent),
            "scan": dict(self.scan),
        }


watcher = Watcher()


def start():
    if DESKTOP:
        watcher.load()
        watcher.start()


def stop():
    watcher.stop()


def review_count() -> int:
    """Games waiting in To review (not in a set yet), for the menu bar badge."""
    from sqlalchemy import func
    with Session() as db:
        return db.scalar(select(func.count()).select_from(Game).where(Game.set_id.is_(None))) or 0


# ---------------------------------------------------------------- API

def need_desktop():
    if not DESKTOP:
        raise HTTPException(404, "Auto-import is only in the desktop app")


@router.get("/api/watch")
def watch_status():
    return watcher.status() if DESKTOP else {"available": False}


class WatchIn(BaseModel):
    folder: str | None = None
    enabled: bool | None = None


@router.put("/api/watch")
def watch_update(body: WatchIn):
    need_desktop()
    if body.folder is not None:
        folder = Path(body.folder).expanduser()
        if not folder.is_dir():
            raise HTTPException(400, "That folder doesn't exist")
        watcher.settings["folder"] = str(folder)
    if body.enabled is not None:
        watcher.settings["enabled"] = body.enabled
    watcher.save()
    watcher.start()
    return watcher.status()


@router.post("/api/watch/scan")
def watch_scan():
    need_desktop()
    watcher.start_scan()
    return watcher.status()


@router.post("/api/desktop/show")
def desktop_show():
    """A second launch of the app asks the running one to bring its window forward."""
    need_desktop()
    if hooks["show"]:
        hooks["show"]()
    return {"ok": True}
