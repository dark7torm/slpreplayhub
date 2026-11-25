import hashlib
from datetime import datetime, timezone
from pathlib import Path
import os, re
import httpx
from fastapi import FastAPI, UploadFile, File, Depends, HTTPException, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy.orm import aliased, selectinload
from sqlalchemy import select, func, delete
from db import Session, Game, GamePlayer, GameSet, Player, Folder, FolderItem
from parse import parse_slp

# Locally this resolves to <project>/data/slp; in Docker (/app/main.py) it's /data/slp
UPLOAD_DIR = Path(__file__).resolve().parent.parent / "data" / "slp"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="SLP Replay Hub")


def get_db():
    with Session() as s:
        yield s


def game_out(g: Game):
    return {
        "id": g.id,
        "filename": g.filename,
        "stage": g.stage,
        "played_at": g.played_at,
        "set_id": g.set_id,
        "set_label": g.set.label if g.set else None,
        "set_event": g.set.event if g.set else None,
        "players": [
            {
                "port": p.port,
                "character": p.character,
                "tag": p.tag,
                "code": p.connect_code,
                "stocks": p.stocks_left,
                "won": p.won,
                "player_id": p.player_id,
                "player_name": p.player.name if p.player else None,
            }
            for p in g.players
        ],
    }


# ---------------------------------------------------------------- upload

@app.post("/api/upload")
def upload(file: UploadFile = File(...), db=Depends(get_db)):
    data = file.file.read()
    file_hash = hashlib.sha256(data).hexdigest()

    if db.scalar(select(Game).where(Game.file_hash == file_hash)):
        return {"filename": file.filename, "status": "duplicate"}

    dest = UPLOAD_DIR / f"{file_hash}.slp"
    dest.write_bytes(data)
    try:
        info = parse_slp(str(dest))
    except Exception as e:
        dest.unlink()
        return {"filename": file.filename, "status": "failed", "error": repr(e)}

    game = Game(
        filename=file.filename,
        file_path=str(dest),
        file_hash=file_hash,
        stage=info["stage"],
        played_at=info["played_at"],
        duration_frames=info["duration_frames"],
        end_method=info["end_method"],
        players=[GamePlayer(**p) for p in info["players"]],
    )
    db.add(game)
    db.commit()
    return {"filename": file.filename, "status": "ok", "id": game.id}


# ---------------------------------------------------------------- search

@app.get("/api/games")
def search_games(
    response: Response,
    player: str | None = None,
    event: str | None = None,
    char: str | None = None,
    vs_char: str | None = None,
    player_id: int | None = None,
    opponent_id: int | None = None,
    stage: str | None = None,
    set_id: int | None = None,
    unsorted: bool = False,
    needs_players: bool = False,
    page: int = 1,
    per_page: int = 200,
    db=Depends(get_db),
):
    q = select(Game)
    me, opp = aliased(GamePlayer), aliased(GamePlayer)

    if player or char or player_id:
        q = q.join(me, me.game_id == Game.id)
        if player:
            like = f"%{player}%"
            q = q.where(me.tag.ilike(like) | me.connect_code.ilike(like))
        if char:
            q = q.where(me.character.ilike(char))
        if player_id:
            q = q.where(me.player_id == player_id)

    if vs_char or opponent_id:
        if not (player or char or player_id):
            q = q.join(me, me.game_id == Game.id)
        q = q.join(opp, (opp.game_id == Game.id) & (opp.id != me.id))
        if vs_char:
            q = q.where(opp.character.ilike(vs_char))
        if opponent_id:
            q = q.where(opp.player_id == opponent_id)

    if stage:
        q = q.where(Game.stage.ilike(f"%{stage}%"))
    if event:
        q = q.where(Game.set.has(GameSet.event.ilike(f"%{event}%")))
    if set_id:
        q = q.where(Game.set_id == set_id)
    if unsorted:
        q = q.where(Game.set_id.is_(None))
    if needs_players:
        q = q.where(Game.players.any(GamePlayer.player_id.is_(None)))

    page = max(page, 1)
    per_page = min(max(per_page, 1), 200)

    # count before adding loader options (they can't be used on a column-only query)
    total = db.scalar(
        select(func.count()).select_from(q.with_only_columns(Game.id).distinct().subquery())
    )
    response.headers["X-Total-Count"] = str(total)

    q = (
        q.options(selectinload(Game.players).selectinload(GamePlayer.player), selectinload(Game.set))
        .distinct()
        .order_by(Game.played_at.desc().nullslast(), Game.id.desc())
        .limit(per_page)
        .offset((page - 1) * per_page)
    )
    return [game_out(g) for g in db.scalars(q)]


class AssignIn(BaseModel):
    player_id: int | None            # None = clear the assignment
    tag: str | None = None           # match slots by tag within the given games...
    port: int | None = None          # ...or by port


class SetIn(BaseModel):
    label: str
    event: str | None = None
    played_on: datetime | None = None
    game_ids: list[int] = []
    assignments: list[AssignIn] = []


class AddGamesIn(BaseModel):
    game_ids: list[int]
    assignments: list[AssignIn] = []


def apply_assignments(db, game_ids, assignments):
    """Fill player_id on slots, but only inside the given games."""
    for a in assignments:
        q = select(GamePlayer).where(GamePlayer.game_id.in_(game_ids))
        if a.tag:
            q = q.where(func.lower(GamePlayer.tag) == a.tag.lower())
        elif a.port:
            q = q.where(GamePlayer.port == a.port)
        else:
            continue
        for gp in db.scalars(q):
            gp.player_id = a.player_id


@app.post("/api/sets")
def create_set(body: SetIn, db=Depends(get_db)):
    gs = GameSet(label=body.label, event=body.event, played_on=body.played_on)
    db.add(gs)
    db.flush()
    for g in db.scalars(select(Game).where(Game.id.in_(body.game_ids))):
        g.set_id = gs.id
    apply_assignments(db, body.game_ids, body.assignments)
    db.commit()
    return {"id": gs.id}


@app.post("/api/sets/{set_id}/games")
def add_games_to_set(set_id: int, body: AddGamesIn, db=Depends(get_db)):
    if not db.get(GameSet, set_id):
        raise HTTPException(404, "no such set")
    for g in db.scalars(select(Game).where(Game.id.in_(body.game_ids))):
        g.set_id = set_id
    apply_assignments(db, body.game_ids, body.assignments)
    db.commit()
    return {"ok": True}

@app.get("/api/sets")
def list_sets(db=Depends(get_db)):
    rows = db.scalars(
        select(GameSet).options(selectinload(GameSet.games)).order_by(GameSet.id.desc())
    )
    return [
        {"id": s.id, "label": s.label, "event": s.event,
         "played_on": s.played_on, "games": len(s.games)}
        for s in rows
    ]
# ---------------------------------------------------------------- players

class PlayerIn(BaseModel):
    name: str
    is_me: bool = False


@app.post("/api/players")
def create_player(body: PlayerIn, db=Depends(get_db)):
    p = Player(name=body.name.strip(), is_me=body.is_me)
    db.add(p)
    db.commit()
    return {"id": p.id, "name": p.name}


@app.get("/api/players")
def list_players(db=Depends(get_db)):
    rows = db.execute(
        select(Player, func.count(GamePlayer.id))
        .outerjoin(GamePlayer, GamePlayer.player_id == Player.id)
        .group_by(Player.id)
        .order_by(Player.name)
    )
    return [{"id": p.id, "name": p.name, "is_me": p.is_me, "games": n} for p, n in rows]


# ---------------------------------------------------------------- assignment



@app.post("/api/sets/{set_id}/assign")
def assign_in_set(set_id: int, body: AssignIn, db=Depends(get_db)):
    """'In this set, tag KBK is Ren.' Only touches games in this set."""
    q = select(GamePlayer).join(Game).where(Game.set_id == set_id)
    if body.tag:
        q = q.where(func.lower(GamePlayer.tag) == body.tag.lower())
    elif body.port:
        q = q.where(GamePlayer.port == body.port)
    else:
        raise HTTPException(400, "give a tag or a port")
    rows = list(db.scalars(q))
    for gp in rows:
        gp.player_id = body.player_id
    db.commit()
    return {"updated": len(rows)}


@app.put("/api/games/{game_id}/players/{port}")
def assign_one(game_id: int, port: int, body: AssignIn, db=Depends(get_db)):
    """Fix a single game (ports swapped mid-set, or a game with no set yet)."""
    gp = db.scalar(
        select(GamePlayer).where(GamePlayer.game_id == game_id, GamePlayer.port == port)
    )
    if not gp:
        raise HTTPException(404, "no such player slot")
    gp.player_id = body.player_id
    db.commit()
    return {"ok": True}


@app.get("/api/tag-suggestions")
def tag_suggestions(tag: str, db=Depends(get_db)):
    """Hints only: who has been assigned to this tag before. Never applied automatically."""
    rows = db.execute(
        select(Player.id, Player.name, func.count())
        .join(GamePlayer, GamePlayer.player_id == Player.id)
        .where(func.lower(GamePlayer.tag) == tag.lower())
        .group_by(Player.id, Player.name)
        .order_by(func.count().desc())
    )
    return [{"player_id": i, "name": n, "games": c} for i, n, c in rows]



STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_DIR.mkdir(exist_ok=True)
class FolderIn(BaseModel):
    name: str
    parent_id: int | None = None
    filter_qs: str | None = None


class ItemRef(BaseModel):
    kind: str
    id: int


class ItemsIn(BaseModel):
    items: list[ItemRef]


@app.get("/api/folders")
def all_folders(db=Depends(get_db)):
    return [{"id": f.id, "name": f.name, "parent_id": f.parent_id}
            for f in db.scalars(select(Folder).order_by(Folder.name))]


@app.post("/api/folders")
def create_folder(body: FolderIn, db=Depends(get_db)):
    f = Folder(name=body.name.strip(), parent_id=body.parent_id, filter_qs=body.filter_qs)
    db.add(f)
    db.commit()
    return {"id": f.id}


@app.patch("/api/folders/{fid}")
def rename_folder(fid: int, body: FolderIn, db=Depends(get_db)):
    f = db.get(Folder, fid)
    if not f:
        raise HTTPException(404, "no such folder")
    if body.name.strip():
        f.name = body.name.strip()
    if body.filter_qs is not None:
        f.filter_qs = body.filter_qs
    db.commit()
    return {"ok": True}

@app.delete("/api/folders/{fid}")
def delete_folder(fid: int, db=Depends(get_db)):
    """Deletes the folder, its subfolders and memberships. Sets and games are never deleted."""
    def rec(i):
        for c in db.scalars(select(Folder.id).where(Folder.parent_id == i)).all():
            rec(c)
        db.execute(delete(FolderItem).where(FolderItem.folder_id == i))
        db.execute(delete(Folder).where(Folder.id == i))
    rec(fid)
    db.commit()
    return {"ok": True}


@app.post("/api/folders/{fid}/items")
def add_items(fid: int, body: ItemsIn, db=Depends(get_db)):
    for it in body.items:
        if not db.get(FolderItem, (fid, it.kind, it.id)):
            db.add(FolderItem(folder_id=fid, kind=it.kind, item_id=it.id))
    db.commit()
    return {"ok": True}


@app.post("/api/folders/{fid}/items/remove")
def remove_items(fid: int, body: ItemsIn, db=Depends(get_db)):
    for it in body.items:
        db.execute(delete(FolderItem).where(
            FolderItem.folder_id == fid, FolderItem.kind == it.kind, FolderItem.item_id == it.id))
    db.commit()
    return {"ok": True}


@app.get("/api/browse")
def browse(folder_id: int | None = None, db=Depends(get_db)):
    crumbs, f = [], None
    if folder_id:
        f = db.get(Folder, folder_id)
        if not f:
            raise HTTPException(404, "no such folder")
        cur = f
        while cur:
            crumbs.insert(0, {"id": cur.id, "name": cur.name})
            cur = db.get(Folder, cur.parent_id) if cur.parent_id else None

    cond = Folder.parent_id == folder_id if folder_id else Folder.parent_id.is_(None)
    folders = db.scalars(select(Folder).where(cond).order_by(Folder.name)).all()

    set_q = select(GameSet).options(selectinload(GameSet.games))
    game_ids = []
    if folder_id:
        items = db.scalars(select(FolderItem).where(FolderItem.folder_id == folder_id)).all()
        set_q = set_q.where(GameSet.id.in_([i.item_id for i in items if i.kind == "set"]))
        game_ids = [i.item_id for i in items if i.kind == "game"]
    else:  # home: sets that aren't filed anywhere yet
        filed = select(FolderItem.item_id).where(FolderItem.kind == "set")
        set_q = set_q.where(GameSet.id.notin_(filed))
    sets = db.scalars(set_q.order_by(GameSet.played_on.desc().nullslast())).all()

    games = db.scalars(
        select(Game).options(selectinload(Game.players).selectinload(GamePlayer.player),
                             selectinload(Game.set)).where(Game.id.in_(game_ids))
    ).all() if game_ids else []

    return {
        "breadcrumb": crumbs,
        "query": f.filter_qs if f else None,
        "folders": [{"id": x.id, "name": x.name, "smart": bool(x.filter_qs), "filter_qs": x.filter_qs} for x in folders],
        "sets": [{"id": s.id, "label": s.label, "event": s.event, "played_on": s.played_on, "games": len(s.games)} for s in sets],
        "games": [game_out(g) for g in games],
    }
class IdsIn(BaseModel):
    ids: list[int]


@app.post("/api/games/delete")
def delete_games(body: IdsIn, db=Depends(get_db)):
    """Permanently removes games, their saved .slp files, and any folder shortcuts to them."""
    removed = 0
    for g in db.scalars(select(Game).where(Game.id.in_(body.ids))):
        path = Path(g.file_path).resolve()
        if UPLOAD_DIR.resolve() in path.parents and path.exists():  # never touch files outside data/slp
            path.unlink()
        db.delete(g)  # player rows go with it (cascade)
        removed += 1
    db.execute(delete(FolderItem).where(FolderItem.kind == "game", FolderItem.item_id.in_(body.ids)))
    db.commit()
    return {"deleted": removed}


@app.delete("/api/sets/{set_id}")
def delete_set(set_id: int, db=Depends(get_db)):
    """Deletes the set only. Its games are kept and go back to 'no set yet'."""
    gs = db.get(GameSet, set_id)
    if not gs:
        raise HTTPException(404, "no such set")
    for g in gs.games:
        g.set_id = None
    db.execute(delete(FolderItem).where(FolderItem.kind == "set", FolderItem.item_id == set_id))
    db.delete(gs)
    db.commit()
    return {"ok": True}

class SetPatch(BaseModel):
    label: str | None = None
    event: str | None = None
    played_on: datetime | None = None
    event_url: str | None = None
    source: str | None = None


@app.patch("/api/sets/{set_id}")
def edit_set(set_id: int, body: SetPatch, db=Depends(get_db)):
    gs = db.get(GameSet, set_id)
    if not gs:
        raise HTTPException(404, "no such set")
    for k in body.model_fields_set:          # only fields the client actually sent
        v = getattr(body, k)
        if k == "label" and not v:
            continue                          # label can't be blank
        if k == "event_url" and v and not re.match(r"https?://", v):
            continue                       # only store http(s) links
        setattr(gs, k, v)
    db.commit()
    return {"ok": True}


STARTGG_TOKEN = os.environ.get("STARTGG_TOKEN")


def startgg_query(query: str, variables: dict):
    r = httpx.post(
        "https://api.start.gg/gql/alpha",
        json={"query": query, "variables": variables},
        headers={"Authorization": f"Bearer {STARTGG_TOKEN}"},
        timeout=15,
    )
    r.raise_for_status()
    body = r.json()
    if body.get("errors"):
        raise HTTPException(502, body["errors"][0].get("message", "start.gg error"))
    return body["data"]


def iso_date(ts):
    return datetime.fromtimestamp(ts, timezone.utc).date().isoformat() if ts else None


class LinkIn(BaseModel):
    url: str


@app.post("/api/lookup-link")
def lookup_link(body: LinkIn):
    url = body.url.strip()
    out = {"url": url, "source": "other", "event": None, "date": None, "looked_up": False}
    if not re.match(r"https?://", url):
        raise HTTPException(400, "paste a full https:// link")
    if "parry.gg" in url:
        out["source"] = "parrygg"          # link is saved; name and date are typed manually for now
        return out
    m = re.search(r"start\.gg/(tournament/[^/?#]+)(?:/event/([^/?#]+))?", url)
    if not m:
        return out
    out["source"] = "startgg"
    if not STARTGG_TOKEN:
        raise HTTPException(400, "STARTGG_TOKEN isn't set on the server (see .env)")
    tslug, eslug = m.group(1), m.group(2)

    if eslug:
        d = startgg_query(
            "query($s:String){event(slug:$s){name startAt tournament{name}}}",
            {"s": f"{tslug}/event/{eslug}"},
        )["event"]
        if not d:
            raise HTTPException(404, "start.gg couldn't find that event")
        out["event"] = f'{d["tournament"]["name"]} - {d["name"]}'
        out["date"] = iso_date(d["startAt"])
    else:
        q = "query($s:String){tournament(slug:$s){name startAt}}"
        d = startgg_query(q, {"s": tslug})["tournament"] \
            or startgg_query(q, {"s": tslug.split("/", 1)[1]})["tournament"]
        if not d:
            raise HTTPException(404, "start.gg couldn't find that tournament")
        out["event"] = d["name"]
        out["date"] = iso_date(d["startAt"])
    out["looked_up"] = True
    return out
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")