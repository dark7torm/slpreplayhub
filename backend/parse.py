import io
import struct
import unicodedata

import ubjson
from slippi import Game
from slippi.event import End, Start
from slippi.metadata import Metadata

def clean(s):
    if not s:
        return None
    return unicodedata.normalize("NFKC", s).strip() or None

SLP_HEADER = b"{U\x03raw[$U#l"


def is_empty_replay(path, exc=None):
    """True when the file is a replay that recorded no gameplay (0 bytes, zero-length data, or no frames)."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(15)
    except OSError:
        return False
    if not head:
        return True
    if not head.startswith(SLP_HEADER):
        return False
    if len(head) == 15 and int.from_bytes(head[11:15], "big") == 0:
        return True
    return isinstance(exc, IndexError)


def failure_reason(path, exc):
    """A short, human explanation of why a replay could not be parsed."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(15)
    except OSError:
        return "could not read the file"
    if not head:
        return "the file is empty (0 bytes)"
    if not head.startswith(SLP_HEADER):
        return "not a Slippi replay (unrecognised file header)"
    if len(head) == 15 and int.from_bytes(head[11:15], "big") == 0:
        return "empty replay: the game recorded no data (Dolphin likely closed or crashed before the game started)"
    if isinstance(exc, IndexError):
        return "replay has no frames (recording was cut off at the start)"
    return f"replay is truncated or corrupt ({type(exc).__name__}: {exc})"[:300]


EV_PAYLOADS, EV_START, EV_POST, EV_END = 0x35, 0x36, 0x38, 0x39
POST_STOCKS = 32          # offset of the stocks byte in a post-frame payload (after the command byte)


def _read_fast(path):
    """Read only what parse_slp needs: game start, game end, metadata and each port's last stock count.

    py-slippi builds Python objects for every event of every frame (~0.3 s a replay); this walks the
    raw event stream by payload size and only decodes the stocks byte of post-frame events.
    Returns (start, end, metadata, {port_index: stocks}).
    """
    with open(path, "rb") as fh:
        data = fh.read()
    if not data.startswith(SLP_HEADER):
        raise ValueError("not a Slippi replay")
    (raw_len,) = struct.unpack_from(">l", data, 11)
    pos = 15
    if data[pos] != EV_PAYLOADS:
        raise ValueError("missing event payloads")
    n = data[pos + 1] - 1
    sizes = {}
    for i in range(pos + 2, pos + 2 + n, 3):
        sizes[data[i]] = struct.unpack_from(">H", data, i + 1)[0]
    pos += 2 + n
    raw_end = 15 + raw_len if raw_len else len(data)

    start = end = None
    stocks = {}
    while pos < raw_end:
        code = data[pos]
        size = sizes[code]
        if code == EV_POST:
            if not data[pos + 6]:                                    # leader, not Nana
                stocks[data[pos + 5]] = data[pos + 1 + POST_STOCKS]
        elif code == EV_START:
            start = Start._parse(io.BytesIO(data[pos + 1:pos + 1 + size]))
        elif code == EV_END:
            end = End._parse(io.BytesIO(data[pos + 1:pos + 1 + size]))
            pos += 1 + size
            break
        pos += 1 + size

    if start is None or not stocks:
        raise IndexError("replay has no frames")
    mpos = data.find(b"U\x08metadata", 15 + raw_len if raw_len else pos)
    if mpos < 0:
        raise ValueError("missing metadata")
    meta = Metadata._parse(ubjson.load(io.BytesIO(data[mpos + 10:])))
    return start, end, meta, stocks


def _read_full(path):
    g = Game(path)
    last = g.frames[-1]
    stocks = {i: port.leader.post.stocks for i, port in enumerate(last.ports) if port}
    return g.start, g.end, g.metadata, stocks


def parse_slp(path):
    try:
        start, end, meta, final_stocks = _read_fast(path)
    except Exception:
        start, end, meta, final_stocks = _read_full(path)    # slower, but handles anything py-slippi can
    players = []
    for i, p in enumerate(start.players):
        if p is None:
            continue
        mp = meta.players[i] if meta and meta.players else None
        netplay = mp.netplay if mp else None
        players.append({
            "port": i + 1,
            "character": p.character.name.replace("_", " ").title(),
            "costume": p.costume,
            "tag": clean(p.tag),
            "connect_code": clean(netplay.code) if netplay else None,
            "stocks_left": final_stocks[i],
            "won": None,
        })

    # winner by stocks (ties and quit-outs need smarter handling later)
    if len(players) == 2 and players[0]["stocks_left"] != players[1]["stocks_left"]:
        winner = max(players, key=lambda x: x["stocks_left"])
        for p in players:
            p["won"] = p is winner

    return {
        "stage": start.stage.name.replace("_", " ").title(),
        "played_at": meta.date,
        "duration_frames": meta.duration,
        "end_method": end.method.name,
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