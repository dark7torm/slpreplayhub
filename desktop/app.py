"""Slippi Replay Hub as a desktop app.

Runs the same FastAPI backend as the Docker setup, against a Postgres server that ships inside the
app (pgserver), and shows the page in a native window. Closing the window keeps the app running in
the menu bar / tray so auto-import keeps working; Quit there (or Cmd-Q on macOS) stops everything.

Everything the app keeps is in one folder (see data_dir): the Postgres data, the replays and a log.
"""
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

APP_NAME = "Slippi Replay Hub"
PORT = 8765                                  # fixed, so shared links and a second launch can find it
HERE = Path(__file__).resolve().parent
FROZEN = getattr(sys, "frozen", False)
BACKEND = Path(sys._MEIPASS) if FROZEN else HERE.parent / "backend"
ICON = (Path(sys._MEIPASS) if FROZEN else HERE) / "assets" / "icon.png"


def data_dir() -> Path:
    import platformdirs
    d = Path(os.environ.get("SLP_APP_DIR") or platformdirs.user_data_dir(APP_NAME, appauthor=False))
    d.mkdir(parents=True, exist_ok=True)
    return d


def log_to_file(d: Path):
    """A packaged app has no terminal, so print() and errors go to app.log instead."""
    f = open(d / "app.log", "a", buffering=1, encoding="utf-8")
    sys.stdout = sys.stderr = f
    print(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} starting {APP_NAME}")


def already_running() -> bool:
    """If the app is open already, bring its window forward instead of starting a second copy."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/watch", timeout=4) as r:   # a busy one is slow
            if json.load(r).get("available"):
                req = urllib.request.Request(f"http://127.0.0.1:{PORT}/api/desktop/show", method="POST")
                urllib.request.urlopen(req, timeout=2)
                return True
    except Exception:
        pass
    return False


def free_port() -> int:
    for port in (PORT, 0):                   # our usual port, else any free one
        with socket.socket() as s:
            # like uvicorn, allow a port the last run just let go of (macOS holds it for a while)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                continue
    raise RuntimeError("no free port")


def spaceless_socket_dir():
    """pgserver passes Postgres its socket folder unquoted, so a space in the path (macOS's
    "Application Support", or a user name with a space) breaks the start command. When the folder it
    picks has a space, use a private one in the system temp folder instead. The data stays where it is."""
    import tempfile
    import pgserver.postgres_server as ps
    if getattr(ps.find_suitable_socket_dir, "spaceless", False) or not hasattr(os, "getuid"):
        return                                   # already done, or Windows (which uses a port instead)
    original = ps.find_suitable_socket_dir

    def pick(pgdata, runtime_path):
        chosen = Path(original(pgdata, runtime_path))
        if " " not in str(chosen):
            return chosen
        for base in (Path(tempfile.gettempdir()), Path("/tmp")):
            sock = base / f"slp-replay-hub-{os.getuid()}"
            if " " not in str(sock):
                sock.mkdir(mode=0o700, exist_ok=True)
                return sock
        return chosen
    pick.spaceless = True
    ps.find_suitable_socket_dir = pick


def no_console_windows():
    """The app has no console, so Windows opens a new one for each console program it runs (pg_ctl, which
    leaves Postgres attached to it; pg_dump and pg_restore for backups). Closing that window killed the
    database. Start them all without one. GUI programs such as Dolphin are unaffected."""
    if sys.platform != "win32" or getattr(subprocess.Popen, "no_console", False):
        return
    original = subprocess.Popen.__init__

    def init(self, *args, creationflags=0, **kw):
        original(self, *args, creationflags=creationflags | subprocess.CREATE_NO_WINDOW, **kw)
    subprocess.Popen.__init__ = init
    subprocess.Popen.no_console = True


def stop_leftover_postgres(pgdata: Path):
    """A Postgres still running from an earlier copy of the app (closed by an installer, a crash, Task Manager)
    is stopped before starting a fresh one: pgserver would reuse it, half-dead or not, and on Windows its
    processes keep the log file locked. Only called once no working copy of the app answered."""
    import psutil
    from pgserver._commands import POSTGRES_BIN_PATH, pg_ctl
    pid_file = pgdata / "postmaster.pid"
    pid = None
    try:
        pid = int(pid_file.read_text().splitlines()[0])
    except (OSError, ValueError, IndexError):
        pass
    ours = str(Path(POSTGRES_BIN_PATH).resolve()).lower()
    # only signal it if it really is our Postgres: after a reboot the pid can belong to another program
    if pid and is_our_postgres(pid, ours):
        print(f"stopping a Postgres left running (pid {pid})")
        try:                                            # the clean way first: it writes everything out
            pg_ctl(["-w", "-t", "20", "-m", "fast", "stop"], pgdata=pgdata, timeout=30)
        except Exception as e:
            print(f"pg_ctl stop: {e!r}")
    # then anything still running from our own copy of Postgres: the server, or its workers left behind
    leftovers = []
    for p in psutil.process_iter(["pid", "exe"]):
        try:
            # only our bundled Postgres: the pid in a stale postmaster.pid may belong to another program by now
            if (p.info["exe"] or "").lower().startswith(ours) and (FROZEN or p.pid == pid):
                leftovers.append(p)
        except (psutil.Error, OSError):
            continue
    for p in leftovers:
        try:
            p.terminate()
        except psutil.Error:
            pass
    gone, alive = psutil.wait_procs(leftovers, timeout=5)
    for p in alive:
        try:
            p.kill()
        except psutil.Error:
            pass
    if leftovers:
        psutil.wait_procs(alive, timeout=5)
        print(f"force-stopped {len(leftovers)} leftover Postgres process(es)")
    # pgserver treats any running process with the file's pid as Postgres. After a reboot that pid can be
    # another program's, and pgserver would hand back a server that isn't there. Remove such a stale file.
    if pid and pid_file.exists() and not is_our_postgres(pid, ours):
        try:
            pid_file.unlink()
            print(f"removed a stale postmaster.pid (pid {pid} isn't our Postgres)")
        except OSError as e:
            print(f"postmaster.pid: {e!r}")


def is_our_postgres(pid: int, ours: str) -> bool:
    import psutil
    try:
        return (psutil.Process(pid).exe() or "").lower().startswith(ours)
    except (psutil.Error, OSError):
        return False


def slow_start_ok():
    """pgserver gives Postgres 10 s to start. After an unclean stop it first recovers, which took over 30 s on
    a Windows PC; give it 2 minutes instead."""
    import pgserver.postgres_server as ps
    if getattr(ps.pg_ctl, "patient", False):
        return
    original = ps.pg_ctl

    def pg_ctl(args, **kw):
        if "start" in args:
            kw["timeout"] = max(kw.get("timeout") or 0, 120)
        return original(args, **kw)
    pg_ctl.patient = True
    ps.pg_ctl = pg_ctl


def start_postgres(d: Path):
    import pgserver
    from sqlalchemy.engine import URL
    spaceless_socket_dir()
    slow_start_ok()
    stop_leftover_postgres(d / "postgres")
    srv = pgserver.get_server(d / "postgres", cleanup_mode="stop")
    uri = urlsplit(srv.get_uri())
    if uri.hostname:                         # TCP (Windows)
        url = URL.create("postgresql+psycopg", username=uri.username or "postgres",
                         host=uri.hostname, port=uri.port, database=uri.path.lstrip("/") or "postgres")
    else:                                    # a Unix socket in a folder (macOS, Linux)
        host = parse_qs(uri.query)["host"][0]
        url = URL.create("postgresql+psycopg", username=uri.username or "postgres",
                         database=uri.path.lstrip("/") or "postgres", query={"host": host})
    return srv, url.render_as_string(hide_password=False)


def stop_postgres(srv):
    """pgserver only stops Postgres when it thinks no other process uses it, and a crash can leave it
    thinking one still does. Only one copy of the app runs, so stop it here directly."""
    try:
        srv.cleanup()
    except Exception as e:
        print(f"pgserver cleanup: {e!r}")
    from pgserver._commands import pg_ctl
    if (Path(srv.pgdata) / "postmaster.pid").exists():
        try:
            pg_ctl(["-w", "-m", "fast", "stop"], pgdata=srv.pgdata, user=srv.system_user)
        except Exception as e:
            print(f"pg_ctl stop: {e!r}")


def start_server(port: int):
    import uvicorn
    import main                              # the backend; reads its settings from the environment
    server = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, name="api", daemon=True)
    t.start()
    deadline = time.monotonic() + 90             # longer than setup_db's 60 s wait, so its error gets logged first
    while not server.started:
        if not t.is_alive() or time.monotonic() > deadline:
            raise RuntimeError("the server didn't start; see app.log")
        time.sleep(0.05)
    return server, t


def ago(iso):
    from datetime import datetime, timezone
    secs = (datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds()
    return "just now" if secs < 60 else f"{int(secs // 60)} min ago" if secs < 3600 else f"{int(secs // 3600)} h ago"


def main():
    d = data_dir()
    if FROZEN:
        log_to_file(d)
    no_console_windows()
    if already_running():
        return

    sys.path.insert(0, str(BACKEND))
    pg, db_url = start_postgres(d)
    port = free_port()
    os.environ.update({"DATABASE_URL": db_url, "SLP_DATA_DIR": str(d), "SLP_DESKTOP": "1"})
    server, server_thread = start_server(port)

    import webview
    import autoimport
    import desktop_api
    from tray import Tray
    watcher = autoimport.watcher

    webview.settings["ALLOW_DOWNLOADS"] = True       # replay and zip downloads
    state = {"quitting": False}

    class Api:                                       # called from the page as window.pywebview.api.*
        def pick_folder(self):
            r = window.create_file_dialog(webview.FileDialog.FOLDER, directory=watcher.settings["folder"])
            return r[0] if r else None

        def pick_file(self):
            r = window.create_file_dialog(webview.FileDialog.OPEN, directory=str(Path.home()))
            return r[0] if r else None

    # opened at login: start in the menu bar / tray, without the window
    background = "--background" in sys.argv
    window = webview.create_window(APP_NAME, f"http://127.0.0.1:{port}/", width=1280, height=860, hidden=background,
                                   min_size=(900, 600), js_api=Api(), background_color="#131417")

    def show():
        window.show()
        window.restore()

    def quit_app():
        state["quitting"] = True
        tray.stop()
        window.destroy()                             # ends webview.start() below

    def on_closing():
        if state["quitting"]:
            return True
        if not tray.ok:                              # no tray icon to reopen it from: closing quits
            state["quitting"] = True
            return True
        threading.Thread(target=window.hide, daemon=True).start()   # keep running in the menu bar / tray
        return False

    stopped = threading.Event()

    def shutdown():
        """Stop the server, then Postgres. Safe to call more than once."""
        if stopped.is_set():
            return
        stopped.set()
        tray.stop()
        server.should_exit = True
        server_thread.join(timeout=10)
        stop_postgres(pg)
        print("stopped")

    window.events.closing += on_closing
    window.events.loaded += lambda: print("window loaded")
    autoimport.hooks["show"] = show

    if sys.platform == "darwin":                     # let Cmd-Q quit, rather than only hide the window
        from webview.platforms import cocoa
        should_close = cocoa.BrowserView.should_close

        def should_close_patched(w):
            terminating = sys._getframe(1).f_code.co_name == "applicationShouldTerminate_"
            if terminating:
                state["quitting"] = True
            ok = should_close(w)
            if terminating and ok:           # macOS ends the process right after this returns
                shutdown()
            return ok
        cocoa.BrowserView.should_close = staticmethod(should_close_patched)

    def status_line():
        s = watcher.status()
        if s["scan"]["running"]:
            return f"Importing folder: {s['scan']['done']} of {s['scan']['total']}"
        if not s["enabled"]:
            return "Auto-import paused"
        if not s["folder_exists"]:
            return "Slippi folder not found"
        n = s["imported"]
        return f"Auto-import on · {n} new game{'' if n == 1 else 's'}" if n else "Auto-import on · watching"

    def last_line():
        s = watcher.status()
        ok = [r for r in s["recent"] if r["status"] == "ok"]
        return f"Last game: {ago(ok[0]['at'])}" if ok else f"Folder: {s['folder']}"

    def toggle():
        watcher.settings["enabled"] = not watcher.settings["enabled"]
        watcher.save()
        watcher.start()

    tray = Tray(APP_NAME, [
        ("status", status_line),
        ("status", last_line),
        ("separator",),
        ("action", "Open " + APP_NAME, show),
        ("action", "Import everything in the folder now", lambda: watcher.status()["folder_exists"] and watcher.start_scan()),
        ("action", lambda: "Pause auto-import" if watcher.settings["enabled"] else "Resume auto-import", toggle),
        ("separator",),
        ("action", "Quit", quit_app),
    ], image_path=str(ICON) if ICON.exists() else None, badge=autoimport.review_count)

    def on_import(game_id, from_scan):
        if from_scan or not watcher.settings.get("notify", True):
            return                                   # a folder import would be one notification per game
        summary = desktop_api.game_summary(game_id)
        if summary:
            tray.notify(*summary)
    watcher.listeners.append(on_import)

    storage = d / "webview"
    storage.mkdir(exist_ok=True)
    webview.start(tray.start, private_mode=False, storage_path=str(storage))
    shutdown()                                       # the window is gone (Quit in the tray menu)


if __name__ == "__main__":
    main()
