"""Copies everything from the Docker setup into the desktop app: games, sets, players, videos, shares,
and the .slp files. The Docker database is only read, never changed.

Quit the app first, make sure the Docker setup is running (docker compose up -d), then from the
project folder:

    desktop/.venv/bin/python desktop/copy_from_docker.py

The data is read with pg_dump inside the db container, so it works whatever else is using port 5433.

Options:
    --from URL      read from this database URL instead of the Docker container
    --replays DIR   where the Docker setup keeps .slp files (default data/slp in the project)
    --replace       the app already has games: delete them and copy over them
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "backend"))

import app  # noqa: E402  (data_dir, start_postgres, stop_postgres, PORT)

DUMP_FLAGS = ["--data-only", "--no-owner", "--no-privileges"]


def app_is_running():
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{app.PORT}/api/watch", timeout=1)
        return True
    except Exception:
        return False


def dump(args, out: Path):
    from pgserver._commands import POSTGRES_BIN_PATH
    from db import Base
    # only the app's own tables, so tables an older version left behind don't get in the way
    flags = DUMP_FLAGS + [f"--table=public.{t.name}" for t in Base.metadata.sorted_tables]
    if args.src:
        cmd = [str(POSTGRES_BIN_PATH / "pg_dump"), *flags, "-f", str(out), args.src]
        subprocess.run(cmd, check=True)
        return
    cmd = ["docker", "compose", "exec", "-T", "db", "pg_dump", "-U", "slp", "-d", "slp", *flags]
    with open(out, "wb") as f:
        r = subprocess.run(cmd, cwd=ROOT, stdout=f, stderr=subprocess.PIPE)
    if r.returncode:
        sys.exit("Couldn't read the Docker database. Is `docker compose up -d` running?\n" + r.stderr.decode()[-500:])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="src")
    ap.add_argument("--replays", default=str(ROOT / "data" / "slp"))
    ap.add_argument("--replace", action="store_true")
    args = ap.parse_args()

    if app_is_running():
        sys.exit("Quit Slippi Replay Hub first (menu bar icon > Quit), then run this again.")

    d = app.data_dir()
    dest_replays = d / "slp"
    dest_replays.mkdir(exist_ok=True)
    pg, dest_url = app.start_postgres(d)
    os.environ["DATABASE_URL"] = dest_url
    try:
        from pgserver._commands import POSTGRES_BIN_PATH
        from sqlalchemy import func, select, text, update
        from db import Base, Game, engine
        from setup_db import prepare_database
        prepare_database()                    # the app's tables, empty if this is a new install

        with engine.begin() as c:
            have = c.scalar(select(func.count()).select_from(Game))
            if have and not args.replace:
                sys.exit(f"The app already has {have} games. Run again with --replace to overwrite them.")

        with tempfile.TemporaryDirectory() as tmp:
            dump_file = Path(tmp) / "slp.sql"
            print("reading the Docker database...")
            dump(args, dump_file)
            # newer pg_dump releases wrap the dump in \restrict lines that the app's psql 16.2 doesn't know;
            # they guard against hostile dumps, and this one comes from your own database
            lines = dump_file.read_text().splitlines(keepends=True)
            dump_file.write_text("".join(l for l in lines if not l.startswith(("\\restrict", "\\unrestrict"))))

            names = ", ".join(t.name for t in Base.metadata.sorted_tables)
            load = Path(tmp) / "load.sql"
            with open(load, "w") as f:         # one transaction: all of it goes in, or none of it
                f.write("\\set ON_ERROR_STOP on\nBEGIN;\n")
                f.write(f"TRUNCATE {names} RESTART IDENTITY CASCADE;\n")
                f.write("SET session_replication_role = replica;\n")   # rows arrive table by table
                f.write(f"\\i {dump_file}\n")
                f.write("SET session_replication_role = origin;\nCOMMIT;\n")
            host = engine.url.query.get("host") or engine.url.host
            print("loading it into the app...")
            subprocess.run([str(POSTGRES_BIN_PATH / "psql"), "-q", "-h", str(host), "-U", "postgres",
                            "-d", engine.url.database, "-f", str(load)], check=True, stdout=subprocess.DEVNULL)

        with engine.begin() as c:             # the replay files live in the app's own folder now
            paths = c.execute(select(Game.id, Game.file_path)).all()
            for gid, path in paths:
                if path:
                    c.execute(update(Game).where(Game.id == gid).values(file_path=str(dest_replays / Path(path).name)))
            for t in Base.metadata.sorted_tables:
                print(f"  {t.name}: {c.scalar(select(func.count()).select_from(t))}")

        src_replays = Path(args.replays)
        copied = missing = 0
        for _gid, path in paths:
            name = Path(path).name
            target = dest_replays / name
            if target.exists():
                continue
            if (src_replays / name).exists():
                shutil.copy2(src_replays / name, target)
                copied += 1
            else:
                missing += 1
        print(f"replays copied: {copied}" + (f" (not found in {src_replays}: {missing})" if missing else ""))
        print(f"done. Everything is in {d}")
    finally:
        app.stop_postgres(pg)


if __name__ == "__main__":
    main()
