from pathlib import Path
from db import Session, Game, GamePlayer
from parse import parse_slp

path = Path("../testreplays/20261111T011732Z_p1_vs_p2_s28_b8883552.slp")
info = parse_slp(str(path))

game = Game(
    filename=path.name,
    file_path=str(path.resolve()),
    stage=info["stage"],
    played_at=info["played_at"],
    duration_frames=info["duration_frames"],
    end_method=info["end_method"],
    players=[
        GamePlayer(
            port=p["port"], character=p["character"], costume=p["costume"],
            tag=p["tag"], connect_code=p["connect_code"],
            stocks_left=p["stocks_left"], won=p["won"],
        )
        for p in info["players"]
    ],
)

with Session() as s:
    s.add(game)
    s.commit()
    print("inserted game id", game.id)