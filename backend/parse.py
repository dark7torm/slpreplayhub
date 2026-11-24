import unicodedata
from slippi import Game

def clean(s):
    if not s:
        return None
    return unicodedata.normalize("NFKC", s).strip() or None

def parse_slp(path):
    g = Game(path)
    last = g.frames[-1]
    players = []
    for i, p in enumerate(g.start.players):
        if p is None:
            continue
        mp = g.metadata.players[i] if g.metadata and g.metadata.players else None
        netplay = mp.netplay if mp else None
        players.append({
            "port": i + 1,
            "character": p.character.name.replace("_", " ").title(),
            "costume": p.costume,
            "tag": clean(p.tag),
            "connect_code": clean(netplay.code) if netplay else None,
            "stocks_left": last.ports[i].leader.post.stocks,
            "won": None,
        })

    # winner by stocks (ties and quit-outs need smarter handling later)
    if len(players) == 2 and players[0]["stocks_left"] != players[1]["stocks_left"]:
        winner = max(players, key=lambda x: x["stocks_left"])
        for p in players:
            p["won"] = p is winner

    return {
        "stage": g.start.stage.name.replace("_", " ").title(),
        "played_at": g.metadata.date,
        "duration_frames": g.metadata.duration,
        "end_method": g.end.method.name,
        "players": players,
    }

if __name__ == "__main__":
    from pathlib import Path
    from pprint import pprint

    for replay in sorted(Path("../testreplays").glob("*.slp")):
        print("=====", replay.name)
        try:
            pprint(parse_slp(str(replay)))
        except Exception as e:
            print("FAILED:", repr(e))