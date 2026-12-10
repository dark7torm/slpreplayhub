import hashlib, json, os, re, secrets, shutil, tempfile, zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl
import httpx
from fastapi import FastAPI, UploadFile, File, Depends, HTTPException, Response, Form, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import select, func, delete, update, create_engine, text
from sqlalchemy.orm import aliased, selectinload
from starlette.background import BackgroundTask
from db import Session, Game, GamePlayer, GameSet, Player, Folder, FolderItem, Share, ShareItem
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

def game_filter_query(player=None, event=None, char=None, vs_char=None, player_id=None,
                      opponent_id=None, stage=None, set_id=None, unsorted=False,
                      needs_players=False, tag=None, code=None):
    """Builds the filtered select(Game) used by both search and zip downloads.

    `tag` matches the in-game tag OR the player name you assigned when adding games to a set.
    """
    q = select(Game)
    me, opp = aliased(GamePlayer), aliased(GamePlayer)
    me_player = aliased(Player)                       # the assigned player behind slot `me`
    chars = [c.strip().lower() for c in (char or "").split(",") if c.strip()]
    my_side = player or tag or code or chars or player_id

    if my_side:
        q = q.join(me, me.game_id == Game.id)
        if player or tag:                             # join once; outer so unassigned slots still match by tag
            q = q.outerjoin(me_player, me_player.id == me.player_id)
        if player:
            like = f"%{player}%"
            q = q.where(me.tag.ilike(like) | me.connect_code.ilike(like) | me_player.name.ilike(like))
        if tag:
            like = f"%{tag}%"
            q = q.where(me.tag.ilike(like) | me_player.name.ilike(like))
        if code:
            q = q.where(me.connect_code.ilike(f"%{code}%"))
        if chars:
            q = q.where(func.lower(me.character).in_(chars))
        if player_id:
            q = q.where(me.player_id == player_id)

    if vs_char or opponent_id:
        if not my_side:
            q = q.join(me, me.game_id == Game.id)
        q = q.join(opp, (opp.game_id == Game.id) & (opp.id != me.id))
        if vs_char:
            q = q.where(opp.character.ilike(vs_char))
        if opponent_id:
            q = q.where(opp.player_id == opponent_id)

    if stage:
        q = q.where(Game.stage.ilike(f"%{stage}%"))
    if event:
        q = q.where(Game.set.has(GameSet.event == event))
    if set_id:
        q = q.where(Game.set_id == set_id)
    if unsorted:
        q = q.where(Game.set_id.is_(None))
    if needs_players:
        q = q.where(Game.players.any(GamePlayer.player_id.is_(None)))
    return q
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
    tag: str | None = None,
    code: str | None = None,
    db=Depends(get_db),
):
    q = game_filter_query(player=player, event=event, char=char, vs_char=vs_char,
                          player_id=player_id, opponent_id=opponent_id, stage=stage,
                          set_id=set_id, unsorted=unsorted, needs_players=needs_players,
                          tag=tag, code=code)
    page = max(page, 1)
    per_page = min(max(per_page, 1), 200)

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
         "played_on": s.played_on, "games": len(s.games), "event_url": s.event_url, "source": s.source}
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
app.mount(
    "/static",
    StaticFiles(directory=STATIC_DIR),
    name="static_assets"
)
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
# ---------------------------------------------------------------- downloads

FILTER_KEYS = {"player", "event", "char", "vs_char", "stage"}


def parse_filter(qs: str) -> dict:
    """Turns a smart folder's saved filter text into arguments for game_filter_query."""
    out = {}
    for k, v in parse_qsl(qs or ""):
        if k in FILTER_KEYS:
            out[k] = v
        elif k in {"player_id", "opponent_id", "set_id"} and v.isdigit():
            out[k] = int(v)
        elif k in {"unsorted", "needs_players"}:
            out[k] = v.lower() == "true"
    return out


def safe(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name or "").strip().strip(".")
    return cleaned[:100] or "untitled"


def game_file(g: Game):
    p = Path(g.file_path).resolve()
    return p if UPLOAD_DIR.resolve() in p.parents and p.is_file() else None


def slp_name(g: Game) -> str:
    return g.filename if g.filename.lower().endswith(".slp") else g.filename + ".slp"


def add_game(zf, g, folder_path, used, stats):
    path = game_file(g)
    if not path:
        stats["missing"].append(g.filename)
        return
    arc = folder_path + safe(slp_name(g))
    if arc in used:                               # same filename twice: keep both
        stem, ext = os.path.splitext(arc)
        arc = f"{stem}-{g.id}{ext}"
    used.add(arc)
    zf.write(path, arc)
    stats["count"] += 1


def add_folder(db, zf, folder, prefix, used, stats, depth=0):
    if depth > 20:
        return
    base = f"{prefix}{safe(folder.name)}/"
    items = db.scalars(select(FolderItem).where(FolderItem.folder_id == folder.id)).all()
    set_ids = [i.item_id for i in items if i.kind == "set"]
    game_ids = [i.item_id for i in items if i.kind == "game"]

    for gs in db.scalars(select(GameSet).options(selectinload(GameSet.games)).where(GameSet.id.in_(set_ids))):
        for g in gs.games:
            add_game(zf, g, f"{base}{safe(gs.label)}/", used, stats)

    loose = list(db.scalars(select(Game).where(Game.id.in_(game_ids))))
    if folder.filter_qs:                          # smart folder: also include every matching game
        have = {g.id for g in loose}
        q = game_filter_query(**parse_filter(folder.filter_qs))
        loose += [g for g in db.scalars(q.distinct()) if g.id not in have]
    for g in loose:
        add_game(zf, g, base, used, stats)

    for sub in db.scalars(select(Folder).where(Folder.parent_id == folder.id)):
        add_folder(db, zf, sub, base, used, stats, depth + 1)


def zip_response(name: str, build):
    tmp = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
    tmp.close()
    stats = {"count": 0, "missing": []}
    with zipfile.ZipFile(tmp.name, "w", zipfile.ZIP_DEFLATED) as zf:
        build(zf, set(), stats)
        if stats["missing"]:
            zf.writestr("MISSING_FILES.txt", "These replay files could not be found on the server:\n"
                        + "\n".join(stats["missing"]))
    if stats["count"] == 0:
        os.unlink(tmp.name)
        raise HTTPException(404, "nothing to download")
    return FileResponse(tmp.name, media_type="application/zip", filename=f"{safe(name)}.zip",
                        background=BackgroundTask(os.unlink, tmp.name))


@app.get("/api/games/{game_id}/download")
def download_game(game_id: int, db=Depends(get_db)):
    g = db.get(Game, game_id)
    path = game_file(g) if g else None
    if not path:
        raise HTTPException(404, "file not found")
    return FileResponse(path, media_type="application/octet-stream", filename=slp_name(g))


@app.get("/api/sets/{set_id}/download")
def download_set(set_id: int, db=Depends(get_db)):
    gs = db.scalar(select(GameSet).options(selectinload(GameSet.games)).where(GameSet.id == set_id))
    if not gs:
        raise HTTPException(404, "no such set")

    def build(zf, used, stats):
        for g in gs.games:
            add_game(zf, g, f"{safe(gs.label)}/", used, stats)
    return zip_response(gs.label, build)


@app.get("/api/folders/{fid}/download")
def download_folder(fid: int, db=Depends(get_db)):
    folder = db.get(Folder, fid)
    if not folder:
        raise HTTPException(404, "no such folder")
    return zip_response(folder.name, lambda zf, used, stats: add_folder(db, zf, folder, "", used, stats))
@app.post("/api/download")
def download_selection(items: str = Form(...), db=Depends(get_db)):
    """Download whatever is ticked: sets and games, as one zip (or a single .slp for one game)."""
    try:
        refs = json.loads(items)
        game_ids = [int(i["id"]) for i in refs if i.get("kind") == "game"]
        set_ids = [int(i["id"]) for i in refs if i.get("kind") == "set"]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(400, "bad selection")

    games = list(db.scalars(select(Game).where(Game.id.in_(game_ids))))
    sets = list(db.scalars(
        select(GameSet).options(selectinload(GameSet.games)).where(GameSet.id.in_(set_ids))
    ))

    if len(games) == 1 and not sets:               # just one game: send the file itself
        path = game_file(games[0])
        if not path:
            raise HTTPException(404, "file not found")
        return FileResponse(path, media_type="application/octet-stream", filename=slp_name(games[0]))

    in_sets = {g.id for gs in sets for g in gs.games}

    def build(zf, used, stats):
        for gs in sets:
            for g in gs.games:
                add_game(zf, g, f"{safe(gs.label)}/", used, stats)
        for g in games:
            if g.id not in in_sets:                # skip games already included through a set
                add_game(zf, g, "", used, stats)

    name = sets[0].label if len(sets) == 1 and not games else "Selected replays"
    return zip_response(name, build)


# ================================================================ SQL explorer
# Uses a separate read-only database user, so a query can never change or leak anything else.

READONLY_URL = os.environ.get("READONLY_DATABASE_URL")
ro_engine = create_engine(READONLY_URL) if READONLY_URL else None


class SqlIn(BaseModel):
    query: str


@app.post("/api/sql")
def run_sql(body: SqlIn, db=Depends(get_db)):
    if not ro_engine:
        raise HTTPException(400, "READONLY_DATABASE_URL is not set (see the setup steps)")
    q = body.query.strip().rstrip(";").strip()
    if ";" in q:
        raise HTTPException(400, "one statement only")
    if not re.match(r"(?is)^(select|with)\b", q):
        raise HTTPException(400, "only SELECT queries are allowed")
    try:
        with ro_engine.connect() as conn:
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            conn.exec_driver_sql("SET LOCAL statement_timeout = '5s'")
            res = conn.execute(text(q))
            cols = list(res.keys())
            rows = res.fetchmany(501)
    except Exception as e:
        raise HTTPException(400, str(getattr(e, "orig", e)))

    truncated = len(rows) > 500
    rows = rows[:500]
    clean = [[v if isinstance(v, (int, float, str, bool, type(None))) else str(v) for v in r] for r in rows]

    # which column holds game ids? "game_id", or "id" when the query reads from games
    col = "game_id" if "game_id" in cols else ("id" if "id" in cols and re.search(r"(?i)\bfrom\s+games\b", q) else None)
    ids = []
    if col:
        i = cols.index(col)
        ids = list({r[i] for r in rows if isinstance(r[i], int)})[:200]
    games = db.scalars(
        select(Game).options(selectinload(Game.players).selectinload(GamePlayer.player), selectinload(Game.set))
        .where(Game.id.in_(ids)).order_by(Game.played_at.desc().nullslast())
    ).all() if ids else []
    return {"columns": cols, "rows": clean, "truncated": truncated, "games": [game_out(g) for g in games]}


# ================================================================ share links

class ShareIn(BaseModel):
    title: str = "Shared replays"
    items: list[ItemRef]
    days: int | None = 30


@app.post("/api/shares")
def create_share(body: ShareIn, request: Request, db=Depends(get_db)):
    sh = Share(
        token=secrets.token_urlsafe(16),
        title=body.title.strip() or "Shared replays",
        expires_at=datetime.now(timezone.utc) + timedelta(days=body.days) if body.days else None,
    )
    db.add(sh)
    db.flush()
    for kind, item_id in {(i.kind, i.id) for i in body.items if i.kind in ("game", "set")}:
        db.add(ShareItem(share_id=sh.id, kind=kind, item_id=item_id))
    db.commit()
    return {"id": sh.id, "url": f"{request.base_url}s/{sh.token}"}


@app.get("/api/shares")
def list_shares(request: Request, db=Depends(get_db)):
    return [{"id": s.id, "title": s.title, "url": f"{request.base_url}s/{s.token}",
             "created_at": s.created_at, "expires_at": s.expires_at}
            for s in db.scalars(select(Share).order_by(Share.id.desc()))]


@app.delete("/api/shares/{sid}")
def delete_share(sid: int, db=Depends(get_db)):
    db.execute(delete(ShareItem).where(ShareItem.share_id == sid))
    db.execute(delete(Share).where(Share.id == sid))
    db.commit()
    return {"ok": True}


# Public pages (no login): anyone holding the link can open them until it expires or is revoked.

def live_share(db, token):
    sh = db.scalar(select(Share).where(Share.token == token))
    if not sh or (sh.expires_at and sh.expires_at < datetime.now(timezone.utc)):
        raise HTTPException(404, "This link is invalid or has expired")
    return sh


def share_contents(db, sh):
    items = db.scalars(select(ShareItem).where(ShareItem.share_id == sh.id)).all()
    sets = list(db.scalars(select(GameSet).options(selectinload(GameSet.games))
                           .where(GameSet.id.in_([i.item_id for i in items if i.kind == "set"]))))
    games = list(db.scalars(select(Game).where(Game.id.in_([i.item_id for i in items if i.kind == "game"]))))
    return sets, games


@app.get("/s/{token}")
def share_page(token: str, db=Depends(get_db)):
    live_share(db, token)                      # still 404s if expired or revoked
    return RedirectResponse(f"/s/{token}/zip", status_code=302)

@app.get("/s/{token}/zip")
def share_zip(token: str, db=Depends(get_db)):
    sh = live_share(db, token)
    sets, games = share_contents(db, sh)
    in_sets = {g.id for s in sets for g in s.games}

    def build(zf, used, stats):
        for s in sets:
            for g in s.games:
                add_game(zf, g, f"{safe(s.label)}/", used, stats)
        for g in games:
            if g.id not in in_sets:
                add_game(zf, g, "", used, stats)
    return zip_response(sh.title, build)


@app.get("/s/{token}/game/{game_id}")
def share_game(token: str, game_id: int, db=Depends(get_db)):
    sh = live_share(db, token)
    sets, games = share_contents(db, sh)
    allowed = {g.id: g for g in games} | {g.id: g for s in sets for g in s.games}
    g = allowed.get(game_id)
    path = game_file(g) if g else None
    if not path:
        raise HTTPException(404, "file not found")
    return FileResponse(path, media_type="application/octet-stream", filename=slp_name(g))


# ================================================================ tournament zip import

MAX_ZIP_FILES = 2000
MAX_ZIP_BYTES = 3 * 1024 ** 3


def match_port(info, tags, chars):
    """Port of the player that matches your tag (first choice) or character, else None."""
    for p in info["players"]:
        tag, code = (p["tag"] or "").lower(), (p["connect_code"] or "").lower()
        if any(t in tag or t in code for t in tags):
            return p["port"]
    for p in info["players"]:
        if (p["character"] or "").lower() in chars:
            return p["port"]
    return None


@app.post("/api/import-zip")
def import_zip(file: UploadFile = File(...), tags: str = Form(""), characters: str = Form(""),
               import_all: bool = Form(False), db=Depends(get_db)):
    my_tags = [t.strip().lower() for t in tags.split(",") if t.strip()]
    my_chars = [c.strip().lower() for c in characters.split(",") if c.strip()]
    if not my_tags and not my_chars and not import_all:               
        raise HTTPException(400, "enter your tag or your character, or import every set") 

    stats = {"scanned": 0, "failed": 0, "added": 0, "duplicates": 0}
    groups_out, games_out = [], []

    with tempfile.TemporaryDirectory() as tmp:
        zpath = os.path.join(tmp, "upload.zip")
        with open(zpath, "wb") as fh:
            shutil.copyfileobj(file.file, fh)
        try:
            zf = zipfile.ZipFile(zpath)
        except zipfile.BadZipFile:
            raise HTTPException(400, "that is not a valid zip file")

        with zf:
            members = [m for m in zf.infolist()
                       if not m.is_dir() and m.filename.lower().endswith(".slp") and "__MACOSX" not in m.filename]
            if len(members) > MAX_ZIP_FILES or sum(m.file_size for m in members) > MAX_ZIP_BYTES:
                raise HTTPException(400, "that zip is too large")
            parsed = []
            for n, m in enumerate(members):
                path = os.path.join(tmp, f"{n}.slp")
                with zf.open(m) as src, open(path, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                stats["scanned"] += 1
                try:
                    info = parse_slp(path)
                except Exception:
                    stats["failed"] += 1
                    continue
                parsed.append({"name": os.path.basename(m.filename), "path": path, "info": info,
                               "mine": match_port(info, my_tags, my_chars)})

        def pkey(p):
            return (p["tag"] or p["connect_code"] or "c:" + str(p["character"])).lower()

        parsed.sort(key=lambda x: x["info"]["played_at"] or datetime.min.replace(tzinfo=timezone.utc))
        groups, latest = [], {}
        for it in parsed:
            key = frozenset(pkey(p) for p in it["info"]["players"])
            when = it["info"]["played_at"]
            g = latest.get(key)
            if g and when and g["last"] and (when - g["last"]) <= timedelta(minutes=30):
                g["items"].append(it)
                g["last"] = when
            else:
                g = {"items": [it], "last": when}
                groups.append(g)
                latest[key] = g

        for g in groups:
            if not any(it["mine"] for it in g["items"]):
                continue
            mine_by_id, ids = {}, []
            for it in g["items"]:
                with open(it["path"], "rb") as fh:
                    file_hash = hashlib.sha256(fh.read()).hexdigest()
                if db.scalar(select(Game.id).where(Game.file_hash == file_hash)):
                    stats["duplicates"] += 1
                    continue
                dest = UPLOAD_DIR / f"{file_hash}.slp"
                shutil.copyfile(it["path"], dest)
                info = it["info"]
                game = Game(
                    filename=it["name"], file_path=str(dest), file_hash=file_hash, stage=info["stage"],
                    played_at=info["played_at"], duration_frames=info["duration_frames"],
                    end_method=info["end_method"], players=[GamePlayer(**p) for p in info["players"]],
                )
                db.add(game)
                db.flush()
                ids.append(game.id)
                mine_by_id[game.id] = it["mine"]
                stats["added"] += 1
            if not ids:
                continue

            first = g["items"][0]["info"]
            gi = len(groups_out)
            groups_out.append({
                "label": " vs ".join(p["tag"] or p["character"] for p in first["players"]),
                "date": first["played_at"].date().isoformat() if first["played_at"] else None,
                "count": len(ids),
            })
            for gid in ids:
                games_out.append({"id": gid, "group": gi, "mine_port": mine_by_id.get(gid)})
        db.commit()

    return {**stats, "groups": groups_out, "games": games_out}
@app.post("/api/players/{pid}/me")
def mark_me(pid: int, db=Depends(get_db)):
    p = db.get(Player, pid)
    if not p:
        raise HTTPException(404, "no such player")
    p.is_me = True
    db.commit()
    return {"ok": True}


def library_sub(char, opp, event, player_id=None):
    """One row per game for a player (you, unless player_id is given), narrowed to one library folder."""
    me, other = aliased(GamePlayer), aliased(GamePlayer)
    me_p, other_p = aliased(Player), aliased(Player)
    other_name = func.coalesce(other_p.name, other.tag, "Unknown")
    event_name = func.coalesce(GameSet.event, "No event")
    mine = (me_p.id == player_id) if player_id else me_p.is_me.is_(True)

    base = (
        select(Game.id.label("gid"), Game.played_at.label("ts"), other.character.label("ochar"),
               other_name.label("oname"), event_name.label("ev"), GameSet.event_url.label("url"),
               other.player_id.label("opid"))
        .select_from(Game)
        .join(me, me.game_id == Game.id)
        .join(me_p, (me_p.id == me.player_id) & mine)                      # the player's side
        .join(other, (other.game_id == Game.id) & (other.id != me.id))      # the other side
        .outerjoin(other_p, other_p.id == other.player_id)
        .outerjoin(GameSet, GameSet.id == Game.set_id)
    )
    if char:
        base = base.where(other.character == char)
    if opp:
        base = base.where(other_name == opp)
    if event:
        base = base.where(event_name == event)
    return base.subquery()


def library_contents(db, char, opp, event, player_id=None):
    """Everything under one library folder: its sets, plus games that aren't in a set."""
    sub = library_sub(char, opp, event, player_id)
    ids = list(dict.fromkeys(db.scalars(select(sub.c.gid).order_by(sub.c.ts.desc().nullslast()))))
    found = {g.id: g for g in db.scalars(
        select(Game).options(selectinload(Game.players).selectinload(GamePlayer.player),
                             selectinload(Game.set).selectinload(GameSet.games))
        .where(Game.id.in_(ids)))}
    sets, loose, seen = [], [], set()
    for gid in ids:
        g = found.get(gid)
        if not g:
            continue
        if not g.set_id:
            loose.append(game_out(g))
        elif g.set_id not in seen:
            seen.add(g.set_id)
            sets.append({"id": g.set.id, "label": g.set.label, "event": g.set.event,
                         "event_url": g.set.event_url, "played_on": g.set.played_on,
                         "games": len(g.set.games)})
    return {"sets": sets, "games": loose}


@app.get("/api/library")
def library(char: str | None = None, opp: str | None = None, event: str | None = None,
            player_id: int | None = None, db=Depends(get_db)):
    """Browse by matchup: opponent character -> opponent player -> tournament -> sets."""
    has_me = bool(db.scalar(select(func.count()).select_from(Player).where(Player.is_me.is_(True))))

    if char and opp and event:                      # last level: the sets themselves
        return {"level": "sets", "has_me": has_me, "items": [],
                **library_contents(db, char, opp, event, player_id)}

    sub = library_sub(char, opp, event, player_id)
    key, level = (sub.c.ochar, "chars") if not char else (sub.c.oname, "players") if not opp else (sub.c.ev, "events")
    count = func.count(func.distinct(sub.c.gid))
    latest = func.max(sub.c.ts)
    rows = db.execute(
        select(key, count, latest, func.max(sub.c.url), func.max(sub.c.opid)).group_by(key)
        .order_by(latest.desc().nullslast() if level == "events" else count.desc())
    ).all()
    return {"level": level, "has_me": has_me, "sets": [], "games": [],
            "items": [{"name": n, "count": c, "last": ts, "url": u, "player_id": pid}
                         for n, c, ts, u, pid in rows]}


@app.get("/api/library/contents")
def library_folder_contents(char: str | None = None, opp: str | None = None,
                            event: str | None = None, player_id: int | None = None,
                            db=Depends(get_db)):
    """What a ticked library folder expands to when you download, share or delete it."""
    return library_contents(db, char, opp, event, player_id)
@app.get("/api/games/by-ids")
def games_by_ids(ids: str, db=Depends(get_db)):
    want = [int(i) for i in ids.split(",") if i.isdigit()]
    rows = db.scalars(
        select(Game).options(selectinload(Game.players).selectinload(GamePlayer.player),
                             selectinload(Game.set)).where(Game.id.in_(want)))
    return [game_out(g) for g in rows]


@app.get("/api/filter-options")
def filter_options(db=Depends(get_db)):
    events = db.scalars(select(GameSet.event).where(GameSet.event.is_not(None), GameSet.event != "")
                        .distinct().order_by(GameSet.event)).all()
    stages = db.scalars(select(Game.stage).where(Game.stage.is_not(None))
                        .distinct().order_by(Game.stage)).all()
    return {"events": events, "stages": stages}
# ================================================================ to review

PIPELINE_GAP = timedelta(minutes=30)


def slot_name(p: GamePlayer) -> str:
    """Who a slot is: the player you assigned, else the tag, else the code, else the character."""
    return (p.player.name if p.player else None) or p.tag or p.connect_code or p.character or "Unknown"


def pipeline_groups(db):
    """Games not in a set yet, grouped into likely sets: same two players, each game within 30 minutes of the last."""
    games = db.scalars(
        select(Game)
        .options(selectinload(Game.players).selectinload(GamePlayer.player), selectinload(Game.set))
        .where(Game.set_id.is_(None))
        .order_by(Game.played_at.asc().nullsfirst(), Game.id.asc())
    ).all()

    groups, open_by_key = [], {}
    for g in games:
        key = frozenset(slot_name(p).lower() for p in g.players)
        grp = open_by_key.get(key)
        if grp and g.played_at and grp["last"] and g.played_at - grp["last"] <= PIPELINE_GAP:
            grp["games"].append(g)
            grp["last"] = g.played_at
        else:
            grp = {"games": [g], "last": g.played_at}
            groups.append(grp)
            open_by_key[key] = grp
    groups.sort(key=lambda x: x["last"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return games, groups


@app.get("/api/pipeline")
def pipeline(page: int = 1, per_page: int = 20, db=Depends(get_db)):
    page = max(page, 1)
    per_page = min(max(per_page, 1), 100)
    games, groups = pipeline_groups(db)
    out = []
    for grp in groups[(page - 1) * per_page: page * per_page]:
        first = grp["games"][0]
        slots = sorted(first.players, key=lambda p: p.port)
        out.append({
            "label": " vs ".join(slot_name(p) for p in slots),
            "date": first.played_at.date().isoformat() if first.played_at else None,
            "games": [game_out(g) for g in grp["games"]],
        })
    return {"groups": out, "total_groups": len(groups), "total_games": len(games)}


@app.get("/api/pipeline/count")
def pipeline_count(db=Depends(get_db)):
    n = db.scalar(select(func.count()).select_from(Game).where(Game.set_id.is_(None)))
    return {"games": n}
# ================================================================ edit players and events

class PlayerPatch(BaseModel):
    name: str


@app.patch("/api/players/{pid}")
def rename_player(pid: int, body: PlayerPatch, db=Depends(get_db)):
    p = db.get(Player, pid)
    if not p:
        raise HTTPException(404, "no such player")
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "name can't be empty")
    other = db.scalar(select(Player).where(func.lower(Player.name) == name.lower(), Player.id != pid))
    if other:                                       # same name as someone else: merge into them
        db.execute(update(GamePlayer).where(GamePlayer.player_id == pid).values(player_id=other.id))
        if p.is_me:
            other.is_me = True
        db.delete(p)
        db.commit()
        return {"merged_into": other.id}
    p.name = name
    db.commit()
    return {"id": pid}


class EventPatch(BaseModel):
    event: str                  # the current event name
    new_name: str | None = None
    event_url: str | None = None


@app.patch("/api/events")
def edit_event(body: EventPatch, db=Depends(get_db)):
    """Renames an event and/or changes its link on every set that has this event name."""
    sets = db.scalars(select(GameSet).where(GameSet.event == body.event)).all()
    if not sets:
        raise HTTPException(404, "no sets have that event")
    if body.event_url and not re.match(r"https?://", body.event_url):
        raise HTTPException(400, "the link must start with http:// or https://")
    for s in sets:
        if body.new_name and body.new_name.strip():
            s.event = body.new_name.strip()
        if "event_url" in body.model_fields_set:
            s.event_url = body.event_url or None
    db.commit()
    return {"updated": len(sets)}


app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")