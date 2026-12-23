"""The Settings page: who you are, the start.gg token, and (desktop app) the replay folder and data folder.

In the Docker setup the start.gg token comes from .env and can't be changed from the page.
In the desktop app it is kept in settings.json in the app's data folder, next to the replay-folder settings.
"""
import os
import subprocess
import sys
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import update

import autoimport
from db import Player, Session
from desktop_api import APP_VERSION

router = APIRouter()


def get_db():
    with Session() as s:
        yield s


def startgg_token():
    """The .env value wins (Docker); otherwise the one saved from the Settings page (desktop app)."""
    return os.environ.get("STARTGG_TOKEN") or autoimport.watcher.settings.get("startgg_token") or None


def mask(token):
    return f"…{token[-4:]}" if token and len(token) > 8 else "set"


@router.get("/api/settings")
def get_settings(db=Depends(get_db)):
    me = db.query(Player).filter(Player.is_me.is_(True)).first()
    env_token = os.environ.get("STARTGG_TOKEN")
    token = startgg_token()
    out = {
        "desktop": autoimport.DESKTOP,
        "version": APP_VERSION,
        "me": {"id": me.id, "name": me.name} if me else None,
        "startgg": {"set": bool(token), "hint": mask(token) if token else None,
                    "source": "env" if env_token else ("app" if token else None),
                    "editable": autoimport.DESKTOP and not env_token},
    }
    from parrygg_api import parrygg_token
    env_pg, pg = os.environ.get("PARRYGG_TOKEN"), parrygg_token()
    out["parrygg"] = {"set": bool(pg), "hint": mask(pg) if pg else None,
                      "source": "env" if env_pg else ("app" if pg else None),
                      "editable": autoimport.DESKTOP and not env_pg}
    if autoimport.DESKTOP:
        out["data_dir"] = os.environ.get("SLP_DATA_DIR")
        out["data_dir_display"] = str(out["data_dir"]).replace(str(Path.home()), "~", 1)
        out["watch"] = autoimport.watcher.status()
        out["platform"] = sys.platform
    return out


class MeIn(BaseModel):
    player_id: int | None = None


@router.put("/api/settings/me")
def set_me(body: MeIn, db=Depends(get_db)):
    if body.player_id is not None and not db.get(Player, body.player_id):
        raise HTTPException(404, "no such player")
    db.execute(update(Player).values(is_me=False))           # only one player is you
    if body.player_id is not None:
        db.execute(update(Player).where(Player.id == body.player_id).values(is_me=True))
    db.commit()
    return get_settings(db)


class TokenIn(BaseModel):
    token: str | None = None


@router.put("/api/settings/startgg")
def set_startgg(body: TokenIn, db=Depends(get_db)):
    if not autoimport.DESKTOP:
        raise HTTPException(400, "In the Docker setup the token is set in .env")
    if os.environ.get("STARTGG_TOKEN"):
        raise HTTPException(400, "STARTGG_TOKEN env variable is set")
    token = (body.token or "").strip()
    if token:                                                # check it before keeping it
        try:
            r = httpx.post("https://api.start.gg/gql/alpha", json={"query": "query{currentUser{id}}"},
                           headers={"Authorization": f"Bearer {token}"}, timeout=10)
        except httpx.HTTPError:
            raise HTTPException(502, "Couldn't reach start.gg")
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code in (400, 401, 403) or body.get("success") is False or body.get("errors"):
            raise HTTPException(400, "Invalid start.gg token")
        if not r.is_success:
            raise HTTPException(502, f"start.gg error {r.status_code}")
        autoimport.watcher.settings["startgg_token"] = token
    else:
        autoimport.watcher.settings.pop("startgg_token", None)
    autoimport.watcher.save()
    return get_settings(db)


@router.put("/api/settings/parrygg")
def set_parrygg(body: TokenIn, db=Depends(get_db)):
    from parrygg_api import check_token
    if not autoimport.DESKTOP:
        raise HTTPException(400, "In the Docker setup the key is set in .env")
    if os.environ.get("PARRYGG_TOKEN"):
        raise HTTPException(400, "PARRYGG_TOKEN env variable is set")
    token = (body.token or "").strip()
    if token:                                                # check it before keeping it
        if not check_token(token):
            raise HTTPException(400, "parry.gg didn't accept that API key")
        autoimport.watcher.settings["parrygg_token"] = token
    else:
        autoimport.watcher.settings.pop("parrygg_token", None)
    autoimport.watcher.save()
    return get_settings(db)


@router.post("/api/settings/open-data-folder")
def open_data_folder():
    if not autoimport.DESKTOP:
        raise HTTPException(404, "Only in the desktop app")
    folder = os.environ.get("SLP_DATA_DIR")
    if sys.platform == "darwin":
        subprocess.Popen(["open", folder])
    elif sys.platform == "win32":
        os.startfile(folder)                                 # noqa: S606 (our own folder)
    else:
        subprocess.Popen(["xdg-open", folder])
    return {"ok": True}
