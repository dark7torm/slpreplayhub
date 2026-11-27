"""One-off fix: for sets whose Event field holds a link, move the link to event_url
and replace Event with the tournament title looked up from start.gg.

Run inside the API container:  docker compose exec api python backfill_events.py
"""
from sqlalchemy import select

from db import Session, GameSet
from main import lookup_link, LinkIn

with Session() as s:
    sets = s.scalars(select(GameSet).where(GameSet.event.ilike("http%"))).all()
    print(f"{len(sets)} set(s) have a link in the Event field")
    for gs in sets:
        url = gs.event.strip()
        try:
            result = lookup_link(LinkIn(url=url))
        except Exception as e:  # lookup errors are HTTPExceptions; skip and report
            print(f"  set {gs.id}: skipped ({e})")
            continue
        gs.event_url = url
        gs.source = result["source"]
        if result["looked_up"]:
            gs.event = result["event"]
        print(f"  set {gs.id}: event -> {gs.event}")
    s.commit()
print("done")