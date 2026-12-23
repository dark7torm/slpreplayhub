"""Endpoints for the Data page and head-to-head pages. Everything is from the side of the player set as you."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select, func
from sqlalchemy.orm import aliased

from db import Session, Game, GamePlayer, GameSet, Player
from parse import STAT_FIELDS
import stats_core as sc

router = APIRouter(prefix="/api/stats")


def get_db():
    with Session() as s:
        yield s


def norm(character):
    return "Ice Climbers" if character in ("Popo", "Nana") else character


EARLIEST = datetime(2014, 1, 1, tzinfo=timezone.utc)       # before Slippi existed: a console with no clock set


def sane(ts):
    """Replay clocks on consoles are often unset (1902, 2037...). Such dates count as unknown."""
    if ts is None:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts if EARLIEST <= ts <= datetime.now(timezone.utc) + timedelta(days=2) else None


def load_games(db):
    """One row per game, from your side, oldest first. Set dates (if you set them) beat the replay's own clock."""
    me, other = aliased(GamePlayer), aliased(GamePlayer)
    me_p, other_p = aliased(Player), aliased(Player)
    opp_name = func.coalesce(other_p.name, other.tag, "Unknown")
    when = func.coalesce(GameSet.played_on, Game.played_at)
    stat_cols = [getattr(side, f) for side in (me, other) for f in (*STAT_FIELDS, "kill_moves")]
    rows = db.execute(
        select(Game.id, when, Game.stage, Game.set_id, me.character, other.character, opp_name, me.won,
               me.stocks_left, other.stocks_left, Game.duration_frames, GameSet.label, GameSet.event, Game.played_at,
               other.player_id, *stat_cols)
        .select_from(Game)
        .join(me, me.game_id == Game.id)
        .join(me_p, (me_p.id == me.player_id) & me_p.is_me.is_(True))
        .join(other, (other.game_id == Game.id) & (other.id != me.id))
        .outerjoin(other_p, other_p.id == other.player_id)
        .outerjoin(GameSet, GameSet.id == Game.set_id)
        .order_by(when.asc().nullsfirst(), Game.played_at.asc().nullsfirst(), Game.id.asc())
    ).all()
    seen, games = set(), []
    n = len(STAT_FIELDS) + 1
    for row in rows:
        gid, ts, stage, set_id, mine, theirs, opp, won, my_st, their_st, frames, set_label, event, raw_ts, opp_id = row[:15]
        if gid in seen:                                   # doubles / Ice Climbers produce extra rows
            continue
        seen.add(gid)
        stats = row[15:]
        games.append({"id": gid, "ts": sane(ts) or sane(raw_ts), "stage": stage, "set_id": set_id,
                      "mine": norm(mine), "theirs": norm(theirs), "opp": opp, "opp_id": opp_id, "won": won,
                      "my_stocks": my_st, "their_stocks": their_st, "frames": frames,
                      "set_label": set_label, "event": event,
                      "my_stats": dict(zip((*STAT_FIELDS, "kill_moves"), stats[:n])),
                      "their_stats": dict(zip((*STAT_FIELDS, "kill_moves"), stats[n:]))})
    games.sort(key=lambda g: (g["ts"] is not None, g["ts"].timestamp() if g["ts"] else 0, g["id"]))
    return games


def pick(games, opp=None, mine=None, theirs=None, stage=None):
    return [g for g in games
            if (not opp or g["opp"] == opp) and (not mine or g["mine"] == mine)
            and (not theirs or g["theirs"] == theirs) and (not stage or g["stage"] == stage)]


@router.get("/options")
def options(db=Depends(get_db)):
    games = load_games(db)
    by_opp = defaultdict(int)
    for g in games:
        by_opp[g["opp"]] += 1
    return {
        "has_games": bool(games),
        "opponents": [{"name": n, "games": c} for n, c in sorted(by_opp.items(), key=lambda x: -x[1])],
        "mine": sorted({g["mine"] for g in games if g["mine"]}),
        "theirs": sorted({g["theirs"] for g in games if g["theirs"]}),
        "stages": sorted({g["stage"] for g in games if g["stage"]}),
    }


# ---- prediction (the model is cached until your games change)
_cache = {"key": None, "weights": None, "eval": None, "n": 0}


def get_model(games):
    decided = [g for g in games if g["won"] is not None]
    key = (len(decided), sum(g["id"] for g in decided), sum(1 for g in decided if g["won"]))
    if _cache["key"] != key:
        _cache.update(key=key, weights=sc.fit(decided) if decided else {}, eval=sc.evaluate(decided), n=len(decided))
    return _cache


class PredictIn(BaseModel):
    opp: str | None = None
    mine: str | None = None
    theirs: str | None = None
    stage: str | None = None
    best_of: int = 3


@router.post("/predict")
def predict(body: PredictIn, db=Depends(get_db)):
    games = load_games(db)
    model = get_model(games)
    fs = sc.feats(body.opp, body.mine, body.theirs, body.stage)
    w = model["weights"]
    p = sc.prob(w, fs) if model["n"] else 0.5          # a game on the stage you picked (or any stage, if none)
    first_to = 3 if body.best_of == 5 else 2

    # A set is played over several stages, so the picked stage only counts for one game (game 1).
    # The other games use your average over the stages you normally play.
    p_rest = p
    if body.stage and model["n"]:
        counts = defaultdict(int)
        for g in games:
            if g["stage"]:
                counts[g["stage"]] += 1
        total = sum(counts.values())
        if total:
            p_rest = sum(c / total * sc.prob(w, sc.feats(body.opp, body.mine, body.theirs, st))
                         for st, c in counts.items())
    scores = sc.score_probs(p, first_to, p_rest)

    factors = [{"name": f, "weight": round(w.get(f, 0.0), 3)} for f in fs if f in w]
    factors.sort(key=lambda x: -abs(x["weight"]))
    history = {
        "opponent": sc.record(pick(games, opp=body.opp)) if body.opp else None,
        "matchup": sc.record(pick(games, mine=body.mine, theirs=body.theirs)) if body.mine and body.theirs else None,
        "stage": sc.record(pick(games, stage=body.stage)) if body.stage else None,
        "matchup_on_stage": sc.record(pick(games, mine=body.mine, theirs=body.theirs, stage=body.stage))
        if body.mine and body.theirs and body.stage else None,
    }
    return {
        "p_game": p, "p_rest": p_rest, "stage_mixed": bool(body.stage),
        "p_set": sum(x for s, x in scores if s.startswith(f"{first_to}-")),
        "scores": [{"score": s, "p": x} for s, x in scores],
        "factors": factors, "history": history,
        "trained_on": model["n"], "model": model["eval"],
    }

# ---------------------------------------------------------------- the Data page dashboard

LENGTH_BUCKETS = [(0, 2), (2, 3), (3, 4), (4, 5), (5, 6), (6, 7), (7, 8), (8, None)]   # minutes


def grouped(gs, keyfn, names, extra=None):
    groups = defaultdict(list)
    for g in gs:
        k = keyfn(g)
        if k is not None and (not isinstance(k, tuple) or None not in k):
            groups[k].append(g)
    out = []
    for key, items in groups.items():
        r = sc.record(items)
        if not r["games"]:
            continue
        row = {**dict(zip(names, key if isinstance(key, tuple) else (key,))), **r, "set": sc.set_record(items)}
        if extra:
            row.update(extra(items))
        out.append(row)
    return out


def streaks(decided):
    cur_kind, cur, best_w, run_w = None, 0, 0, 0
    for g in decided:
        run_w = run_w + 1 if g["won"] else 0
        best_w = max(best_w, run_w)
    for g in reversed(decided):
        if cur_kind is None:
            cur_kind = g["won"]
        if g["won"] != cur_kind:
            break
        cur += 1
    return {"current": cur, "current_won": cur_kind, "longest_win": best_w}


@router.get("/dashboard")
def dashboard(opp: str | None = None, mine: str | None = None, theirs: str | None = None,
              stage: str | None = None, days: int | None = None, window: int = 10, db=Depends(get_db)):
    """Everything the Data page draws, for one slice of your games (filters + time range)."""
    gs = pick(load_games(db), opp, mine, theirs, stage)
    undated = 0
    if days:
        since = datetime.now(timezone.utc) - timedelta(days=days)
        undated = sum(1 for g in gs if g["ts"] is None)
        gs = [g for g in gs if g["ts"] and g["ts"] >= since]
    decided = [g for g in gs if g["won"] is not None]
    window = min(max(window, 3), 100)
    sets = sc.set_results(gs)

    # results by month: games and sets, won and lost
    months = defaultdict(lambda: {"wins": 0, "losses": 0, "set_won": 0, "set_lost": 0})
    for g in decided:
        if g["ts"]:
            months[g["ts"].strftime("%Y-%m")]["wins" if g["won"] else "losses"] += 1
    for s_ in sets:
        if s_["ts"]:
            months[s_["ts"].strftime("%Y-%m")]["set_won" if s_["won"] else "set_lost"] += 1

    # how a game ended: + stocks you had left when you won, - stocks they had left when you lost
    margins = Counter()
    for g in decided:
        left = g["my_stocks"] if g["won"] else g["their_stocks"]
        if left:
            margins[left if g["won"] else -left] += 1

    lengths = []
    for lo, hi in LENGTH_BUCKETS:
        inb = [g for g in decided if g["frames"] and g["frames"] / 3600 >= lo and (hi is None or g["frames"] / 3600 < hi)]
        lengths.append({"label": f"{lo}-{hi} min" if hi else f"{lo}+ min", **sc.record(inb)})

    def last_played(items):
        ts = [g["ts"] for g in items if g["ts"]]
        return {"last": max(ts).date().isoformat() if ts else None,
                "id": next((g["opp_id"] for g in items if g["opp_id"]), None)}

    # recent sets with their score
    by_set = defaultdict(list)
    for g in decided:
        if g["set_id"] is not None:
            by_set[g["set_id"]].append(g)
    recent = []
    for sid, items in by_set.items():
        w = sum(1 for g in items if g["won"])
        ts = [g["ts"] for g in items if g["ts"]]
        recent.append({"id": sid, "label": items[0]["set_label"], "event": items[0]["event"], "opp": items[0]["opp"],
                       "date": min(ts).date().isoformat() if ts else None, "_ts": min(ts) if ts else None,
                       "wins": w, "losses": len(items) - w, "won": w > len(items) - w if w != len(items) - w else None})
    recent.sort(key=lambda r: (r["_ts"] is not None, r["_ts"] or datetime.min.replace(tzinfo=timezone.utc)), reverse=True)
    for r in recent:
        r.pop("_ts")

    frames = [g["frames"] for g in decided if g["frames"]]
    last20 = decided[-20:]
    return {
        "record": sc.record(gs), "sets": sc.set_record(gs), "undated_skipped": undated,
        "streak": streaks(decided),
        "avg_seconds": sum(frames) / len(frames) / 60 if frames else None,
        "recent": sc.record(last20),
        "window": window,
        "timeline": sc.timeline(decided, window)[-500:], "set_timeline": sc.timeline(sets, window)[-500:],
        "months": [{"month": m, **v} for m, v in sorted(months.items())],
        "theirs": grouped(gs, lambda g: g["theirs"], ("name",)),
        "mine": grouped(gs, lambda g: g["mine"], ("name",)),
        "stages": grouped(gs, lambda g: g["stage"], ("name",)),
        "opponents": grouped(gs, lambda g: g["opp"], ("name",), last_played),
        "heat": grouped(gs, lambda g: (g["theirs"], g["stage"]), ("theirs", "stage")),
        "margins": [{"margin": k, "games": margins[k]} for k in range(-4, 5) if k],
        "lengths": lengths,
        "recent_sets": recent[:10],
        "tech": tech(gs),
    }


# ---------------------------------------------------------------- technical stats from the replays

def tech_side(games, side):
    """Totals for one side ("my_stats" / "their_stats") over games that have stats."""
    rows = [g[side] for g in games if g[side].get("openings") is not None]
    if not rows:
        return None
    tot = {f: sum(r[f] or 0 for r in rows) for f in STAT_FIELDS}
    lc = tot["l_cancel_ok"] + tot["l_cancel_fail"]
    return {
        "games": len(rows),
        "l_cancel": tot["l_cancel_ok"] / lc if lc else None,
        "openings_per_kill": tot["openings"] / tot["kills"] if tot["kills"] else None,
        "damage_per_opening": tot["damage"] / tot["openings"] if tot["openings"] else None,
        "neutral_wins": tot["neutral_wins"], "counter_hits": tot["counter_hits"],
        "openings": tot["openings"], "kills": tot["kills"],
    }


def kill_moves(games, side):
    c = Counter()
    for g in games:
        for m in (g[side].get("kill_moves") or "").split(","):
            if m:
                c[m] += 1
    return [{"move": m, "kills": n} for m, n in c.most_common(10)]


def tech(games):
    mine, theirs = tech_side(games, "my_stats"), tech_side(games, "their_stats")
    if not mine:
        return None
    nw = mine["neutral_wins"] + (theirs["neutral_wins"] if theirs else 0)
    return {"mine": mine, "theirs": theirs, "neutral_win_rate": mine["neutral_wins"] / nw if nw else None,
            "my_kill_moves": kill_moves(games, "my_stats"), "their_kill_moves": kill_moves(games, "their_stats")}


# ---------------------------------------------------------------- head to head

@router.get("/h2h/{player_id}")
def head_to_head(player_id: int, db=Depends(get_db)):
    """Your full history against one player: sets, trend, stages (and who picked them), characters."""
    opp = db.get(Player, player_id)
    if not opp:
        raise HTTPException(404, "no such player")
    gs = [g for g in load_games(db) if g["opp_id"] == player_id]
    decided = [g for g in gs if g["won"] is not None]

    # sets, oldest first, with each game in order
    by_set = defaultdict(list)
    for g in gs:
        if g["set_id"] is not None:
            by_set[g["set_id"]].append(g)
    sets = []
    picks = defaultdict(lambda: {"mine": 0, "theirs": 0, "starter": 0})
    for sid, items in by_set.items():
        items.sort(key=lambda g: (g["ts"] is not None, g["ts"].timestamp() if g["ts"] else 0, g["id"]))
        w = sum(1 for g in items if g["won"])
        l = sum(1 for g in items if g["won"] is False)
        ts = next((g["ts"] for g in items if g["ts"]), None)
        sets.append({"id": sid, "label": items[0]["set_label"], "event": items[0]["event"],
                     "date": ts.date().isoformat() if ts else None, "_ts": ts, "wins": w, "losses": l,
                     "won": w > l if w != l else None,
                     "games": [{"stage": g["stage"], "won": g["won"], "mine": g["mine"], "theirs": g["theirs"]}
                               for g in items]})
        # game 1 is a starter; after that the loser of the last game picks the stage
        for prev, g in zip([None] + items[:-1], items):
            if not g["stage"]:
                continue
            if prev is None or prev["won"] is None:
                picks[g["stage"]]["starter"] += 1
            else:
                picks[g["stage"]]["theirs" if prev["won"] else "mine"] += 1
    sets.sort(key=lambda r: (r["_ts"] is not None, r["_ts"] or datetime.min.replace(tzinfo=timezone.utc)))
    for r in sets:
        r.pop("_ts")
    finished = [{"won": r["won"], "ts": None} for r in sets if r["won"] is not None]

    stages = grouped(gs, lambda g: g["stage"], ("name",))
    for st in stages:
        st.update(picks.get(st["name"], {"mine": 0, "theirs": 0, "starter": 0}))
    stages.sort(key=lambda r: -r["games"])
    ts = [g["ts"] for g in gs if g["ts"]]
    return {
        "id": opp.id, "name": opp.name,
        "record": sc.record(gs), "sets": sc.set_record(gs),
        "first": min(ts).date().isoformat() if ts else None, "last": max(ts).date().isoformat() if ts else None,
        "set_list": list(reversed(sets)),
        "set_trend": [{"n": i + 1, "won": r["won"]} for i, r in enumerate(finished)],
        "game_trend": sc.timeline(decided, 5)[-200:],
        "stages": stages,
        "matchups": sorted(grouped(gs, lambda g: (g["mine"], g["theirs"]), ("mine", "theirs")), key=lambda r: -r["games"]),
        "tech": tech(gs),
    }
