"""parry.gg lookups: an event's name and date from a link, and the sets some players played in it.

parry.gg's API is gRPC (api.parry.gg:443), used through its official client (the parrygg package),
with an API key in the x-api-key header: PARRYGG_TOKEN in .env, or the one saved in Settings.
"""
import os
import re
from datetime import timezone
from urllib.parse import urlsplit

from fastapi import HTTPException

import autoimport

# path parts of a link that are never a tournament or event slug
NOT_SLUGS = {"tournament", "tournaments", "t", "event", "events", "e", "bracket", "brackets", "overview",
             "standings", "matches", "attendees", "phase", "phases", "results"}
_channel = None


def parrygg_token():
    """The .env value wins (Docker); otherwise the one saved from the Settings page (desktop app)."""
    return os.environ.get("PARRYGG_TOKEN") or autoimport.watcher.settings.get("parrygg_token") or None


def _call(method, request, token=None):
    """One API call. NOT_FOUND answers None; any other failure becomes an error the page can show."""
    import grpc
    global _channel
    token = token or parrygg_token()
    if not token:
        raise HTTPException(400, "No parry.gg API key set")
    if _channel is None:
        _channel = grpc.secure_channel("api.parry.gg:443", grpc.ssl_channel_credentials())
    try:
        return method(_channel)(request, metadata=[("x-api-key", token)], timeout=15)
    except grpc.RpcError as e:
        code = e.code()
        if code in (grpc.StatusCode.NOT_FOUND, grpc.StatusCode.INVALID_ARGUMENT):
            return None
        if code in (grpc.StatusCode.UNAUTHENTICATED, grpc.StatusCode.PERMISSION_DENIED):
            raise HTTPException(400, "parry.gg didn't accept the API key")
        raise HTTPException(502, f"parry.gg: {e.details() or code.name}")


def _tournament_service(ch):
    from parrygg.services.tournament_service_pb2_grpc import TournamentServiceStub
    return TournamentServiceStub(ch)


def check_token(token: str) -> bool:
    from parrygg.services.tournament_service_pb2 import GetTournamentsRequest
    try:
        return _call(lambda ch: _tournament_service(ch).GetTournaments, GetTournamentsRequest(), token) is not None
    except HTTPException:
        return False


def _date(ts):
    return ts.ToDatetime(tzinfo=timezone.utc).date().isoformat() if ts and ts.seconds else None


def resolve_event(url: str):
    """The tournament and Melee event a parry.gg link points to. The link's shape isn't assumed: each part
    of its path is tried as a tournament slug, and a later part that names one of its events picks that one."""
    from parrygg.services.tournament_service_pb2 import GetTournamentRequest
    parts = [p for p in urlsplit(url if "//" in url else "https://" + url).path.split("/") if p]
    parts = [p for p in parts if p.lower() not in NOT_SLUGS]
    if not parts:
        raise HTTPException(400, "that parry.gg link doesn't name a tournament")
    for i, part in enumerate(parts[:3]):
        r = _call(lambda ch: _tournament_service(ch).GetTournament, GetTournamentRequest(tournament_slug=part))
        if r and r.tournament.id:
            t = r.tournament
            break
    else:
        raise HTTPException(404, "parry.gg couldn't find that tournament")
    by_slug = {e.slug: e for e in t.events}
    named = [by_slug[p] for p in parts[i + 1:] if p in by_slug]
    if named:
        return t, named[0]
    melee = [e for e in t.events if "melee" in e.game.name.lower()]
    singles = [e for e in melee if "singles" in e.name.lower()] if len(melee) > 1 else melee
    if not melee:
        raise HTTPException(404, "this tournament has no Melee event")
    if len(singles) != 1:
        raise HTTPException(400, "this tournament has several events: paste the link to the event itself")
    return t, singles[0]


def lookup(url: str):
    t, e = resolve_event(url)
    return {"event": f"{t.name} - {e.name.strip()}", "date": _date(e.start_date) or _date(t.start_date)}


def _entrant_tag(ee):
    users = list(ee.entrant.users) if ee.entrant else []
    if len(users) == 1 and users[0].gamer_tag:
        return users[0].gamer_tag
    return ee.name or "?"


def bracket_sets(url: str, wanted: list[str]):
    """Same answer as start.gg's: the sets in the event played by any of `wanted`, best matches first."""
    from parrygg.models.filter_pb2 import MatchesFilter
    from parrygg.models.event_pb2 import EventIdentifier
    from parrygg.services.match_service_pb2 import GetMatchesRequest
    from parrygg.services.match_service_pb2_grpc import MatchServiceStub
    t, e = resolve_event(url)
    r = _call(lambda ch: MatchServiceStub(ch).GetMatches,
              GetMatchesRequest(filter=MatchesFilter(event=EventIdentifier(id=e.id))))
    want = {re.sub(r"\s+", " ", n).strip().lower() for n in wanted if n.strip()}
    seen_names, sets = set(), []
    for ctx in (r.matches if r else []):
        tags = {s.id: _entrant_tag(s.event_entrant) for s in ctx.seeds}
        slots = sorted([s for s in ctx.match.slots if s.seed_id in tags], key=lambda s: s.slot)
        if len(slots) != 2:
            continue                                        # a bye, or a set still waiting for a player
        names = [tags[s.seed_id] for s in slots]
        hits = [n for n in names if n.lower() in want]
        seen_names.update(n.lower() for n in hits)
        if not hits:
            continue
        scores = [s.score for s in slots]
        phase = next((p.name for p in ctx.hierarchy.paths if p.type == 2), "")   # 2 = PATH_TYPE_PHASE
        sets.append({
            "id": ctx.match.id, "round": ctx.round.label or "", "phase": phase, "players": names,
            "score": "-".join(str(int(x)) for x in scores) if all(x >= 0 for x in scores) and any(scores) else "",
            "both": len(hits) == 2, "completed_at": _date(ctx.match.ended_at),
            "_ended": ctx.match.ended_at.seconds,
        })
    sets.sort(key=lambda x: (not x["both"], -x["_ended"]))
    for x in sets:
        del x["_ended"]
    return {"event": f"{t.name} - {e.name.strip()}", "sets": sets,
            "missing": [n for n in wanted if n.strip().lower() not in seen_names]}
