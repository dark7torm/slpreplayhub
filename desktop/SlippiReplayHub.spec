# PyInstaller build for the desktop app. Build with:  pyinstaller --noconfirm SlippiReplayHub.spec
# macOS gives dist/Slippi Replay Hub.app, Windows and Linux give dist/Slippi Replay Hub/ with the executable inside.
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

HERE = Path(SPECPATH)
BACKEND = HERE.parent / "backend"
NAME = "Slippi Replay Hub"

backend_modules = [p.stem for p in BACKEND.glob("*.py")]
import re
VERSION = re.search(r'APP_VERSION = "([^"]+)"', (BACKEND / "desktop_api.py").read_text()).group(1)

a = Analysis(
    [str(HERE / "app.py")],
    pathex=[str(BACKEND), str(HERE)],
    datas=[
        (str(BACKEND / "static"), "static"),                 # the page itself
        (str(HERE / "assets"), "assets"),
        *collect_data_files("pgserver", include_py_files=False),   # the Postgres programs and libraries
        *collect_data_files("slippi"),
        *([(str(BACKEND / "share_config.json"), ".")] if (BACKEND / "share_config.json").exists() else []),   # share server
        *collect_data_files("grpc"),                         # its own root certificates (roots.pem)
    ],
    hiddenimports=[
        *backend_modules, "tray",
        *collect_submodules("uvicorn"),
        *collect_submodules("pgserver"),
        *collect_submodules("parrygg"),                      # imported only when a parry.gg link is used
        "psycopg_binary",
    ],
    excludes=["tkinter"],
    noarchive=False,
)
# pgserver and psycopg both ship a libpq.5.dylib, but only one can sit at the top of the bundle, where
# psycopg looks for it. Which one wins changes from build to build, and psycopg needs its own (newer) copy.
def _psycopg_libpq(toc):
    return [(d, "psycopg_binary/.dylibs/libpq.5.dylib", t) if d == "libpq.5.dylib" and t == "SYMLINK" else (d, s, t)
            for d, s, t in toc]
a.binaries = _psycopg_libpq(a.binaries)
a.datas = _psycopg_libpq(a.datas)

pyz = PYZ(a.pure)

exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name=NAME,
    console=False,                                           # no terminal window
    icon=str(HERE / "assets" / ("icon.icns" if sys.platform == "darwin" else "icon.ico")),
)
coll = COLLECT(exe, a.binaries, a.datas, name=NAME)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name=f"{NAME}.app",
        icon=str(HERE / "assets" / "icon.icns"),
        bundle_identifier="dev.slpreplayhub.app",
        info_plist={
            "CFBundleShortVersionString": VERSION,
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "11.0",
        },
    )
