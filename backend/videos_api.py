"""YouTube videos: coaching sessions and set recordings (VODs), linked to sets and timestamped per game."""
import re
from datetime import date, datetime, timezone
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.orm import selectinload

from db import Game, GameSet, Session, Video, VideoMark, VideoSet

router = APIRouter()
KINDS = ("coaching", "vod")
YT_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


def get_db():
    with Session() as s:
        yield s


def parse_youtube(url: str):
    """YouTube link (or bare id) -> (video id, start seconds or None). Handles watch, youtu.be, live, shorts, embed."""
    url = (url or "").strip()
    if YT_ID.match(url):
        return url, None
    if not re.match(r"https?://", url):
        url = "https://" + url
    u = urlparse(url)
    host = (u.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    q = parse_qs(u.query)
    vid = None
    if host == "youtu.be":
        vid = u.path.strip("/").split("/")[0]
    elif host in ("youtube.com", "music.youtube.com", "youtube-nocookie.com"):
        if u.path == "/watch":
            vid = (q.get("v") or [None])[0]
        else:
            m = re.match(r"^/(?:live|shorts|embed|v)/([^/?#]+)", u.path)
            vid = m.group(1) if m else None
    if not vid or not YT_ID.match(vid):
        raise HTTPException(400, "that doesn't look like a YouTube video link")
    return vid, parse_time((q.get("t") or q.get("start") or [None])[0])


def parse_time(t):
    """'1:02:03', '12:34', '754', '12m34s' -> seconds (None if blank or unreadable)."""
    if t is None:
        return None
    t = str(t).strip().lower()
    if not t:
        return None
    if re.fullmatch(r"\d+", t):
        return int(t)
    if re.fullmatch(r"\d+(:\d{1,2}){1,2}", t):
        secs = 0
        for part in t.split(":"):
            secs = secs * 60 + int(part)
        return secs
    m = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?", t)
    if m and any(m.groups()):
        h, mi, s = (int(x or 0) for x in m.groups())
        return h * 3600 + mi * 60 + s
    return None


def set_out(s: GameSet):
    return {"id": s.id, "label": s.label, "event": s.event, "event_url": s.event_url,
            "played_on": s.played_on, "games": len(s.games)}


def video_out(v: Video):
    return {
        "id": v.id, "kind": v.kind, "youtube_id": v.youtube_id, "title": v.title,
        "session_date": v.session_date.date().isoformat() if v.session_date else None,
        "coach": v.coach, "notes": v.notes,
        "sets": [set_out(vs.set) for vs in sorted(v.sets, key=lambda x: x.set_id)],
        "marks": [{"id": m.id, "seconds": m.seconds, "label": m.label, "set_id": m.set_id, "game_id": m.game_id}
                  for m in v.marks],
    }


def load_videos():
    return (select(Video)
            .options(selectinload(Video.sets).selectinload(VideoSet.set).selectinload(GameSet.games),
                     selectinload(Video.marks))
            .order_by(Video.session_date.desc().nullslast(), Video.created_at.desc()))


class MarkIn(BaseModel):
    time: str | int                       # "12:34", "1:02:03" or seconds
    label: str | None = None
    set_id: int | None = None             # a game with no .slp ("video only") in this set
    game_id: int | None = None            # or a saved game


class VideoIn(BaseModel):
    kind: str
    url: str
    title: str | None = None
    session_date: date | None = None
    coach: str | None = None
    notes: str | None = None
    set_ids: list[int] = []
    marks: list[MarkIn] = []


def apply_video(db, v: Video, body: VideoIn):
    if body.kind not in KINDS:
        raise HTTPException(400, "kind must be coaching or vod")
    vid, _ = parse_youtube(body.url)
    set_ids = list(dict.fromkeys(body.set_ids))
    found = set(db.scalars(select(GameSet.id).where(GameSet.id.in_(set_ids))))
    if missing := [i for i in set_ids if i not in found]:
        raise HTTPException(400, f"no such set: {missing[0]}")

    marks = []
    for m in body.marks:
        secs = parse_time(m.time)
        if secs is None:
            raise HTTPException(400, f"can't read the time {m.time!r}; use 12:34 or 1:02:03")
        set_id = m.set_id
        if m.game_id is not None:
            g = db.get(Game, m.game_id)
            if not g:
                raise HTTPException(400, f"no such game: {m.game_id}")
            set_id = g.set_id                 # a saved game's timestamp belongs to the game's own set
        if set_id is not None and set_id not in found:
            if not db.get(GameSet, set_id):
                raise HTTPException(400, f"no such set: {set_id}")
            found.add(set_id)
            set_ids.append(set_id)            # timestamping a game links its set too
        marks.append(VideoMark(seconds=secs, label=(m.label or "").strip() or None, set_id=set_id, game_id=m.game_id))

    v.kind, v.youtube_id = body.kind, vid
    title = (body.title or "").strip()
    if not title:
        first = db.get(GameSet, set_ids[0]) if set_ids else None
        title = ("Coaching" if body.kind == "coaching" else "VOD") + (f": {first.label}" if first else "")
    v.title = title[:200]
    v.session_date = (datetime(body.session_date.year, body.session_date.month, body.session_date.day,
                               tzinfo=timezone.utc) if body.session_date else None)
    v.coach = (body.coach or "").strip() or None
    v.notes = (body.notes or "").strip() or None
    v.sets = [VideoSet(set_id=i) for i in set_ids]
    v.marks = marks


@router.get("/api/videos")
def list_videos(kind: str | None = None, set_id: int | None = None, db=Depends(get_db)):
    q = load_videos()
    if kind:
        q = q.where(Video.kind == kind)
    if set_id is not None:
        q = q.where(Video.id.in_(select(VideoSet.video_id).where(VideoSet.set_id == set_id)))
    return [video_out(v) for v in db.scalars(q).unique()]


@router.post("/api/videos")
def create_video(body: VideoIn, db=Depends(get_db)):
    v = Video()
    apply_video(db, v, body)
    db.add(v)
    db.commit()
    return {"id": v.id}


@router.put("/api/videos/{vid}")
def update_video(vid: int, body: VideoIn, db=Depends(get_db)):
    v = db.get(Video, vid)
    if not v:
        raise HTTPException(404, "no such video")
    apply_video(db, v, body)
    db.commit()
    return {"id": v.id}


@router.delete("/api/videos/{vid}")
def delete_video(vid: int, db=Depends(get_db)):
    db.execute(delete(Video).where(Video.id == vid))
    db.commit()
    return {"ok": True}


class IdsIn(BaseModel):
    ids: list[int]


@router.post("/api/videos/for-games")
def videos_for_games(body: IdsIn, db=Depends(get_db)):
    """{game_id: [{video_id, youtube_id, title, kind, seconds}]} for every timestamp that points at these games."""
    out = {}
    rows = db.execute(select(VideoMark, Video).join(Video, Video.id == VideoMark.video_id)
                      .where(VideoMark.game_id.in_(body.ids[:1000])).order_by(VideoMark.seconds))
    for m, v in rows:
        out.setdefault(m.game_id, []).append({"video_id": v.id, "youtube_id": v.youtube_id, "title": v.title,
                                              "kind": v.kind, "seconds": m.seconds, "label": m.label})
    return out


@router.get("/api/videos/lookup")
def lookup(url: str):
    """Video id, start time and title for a pasted link (title via YouTube's public oEmbed; works for unlisted)."""
    vid, start = parse_youtube(url)
    title = None
    try:
        r = httpx.get("https://www.youtube.com/oembed",
                      params={"url": f"https://www.youtube.com/watch?v={vid}", "format": "json"}, timeout=5)
        if r.status_code == 200:
            title = r.json().get("title")
    except httpx.HTTPError:
        pass
    return {"youtube_id": vid, "start": start, "title": title}
