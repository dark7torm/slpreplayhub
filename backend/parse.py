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
STATS_VERSION = 1         # bump when the stats below change, so old games are worked out again

# Post-frame payload offsets, counted from the command byte (Slippi replay spec)
P_FRAME, P_PORT, P_FOLLOWER, P_STATE, P_PERCENT = 0x01, 0x05, 0x06, 0x08, 0x16
P_LAST_ATTACK, P_STOCKS, P_LCANCEL = 0x1E, 0x21, 0x33
PUNISH_RESET_FRAMES = 45  # a punish ends once the victim has been back in control this long (as Slippi's own stats do)

# Melee move ids (the "last attack landed" byte), as Slippi names them
MOVES = {2: "Jab", 3: "Jab", 4: "Jab", 5: "Rapid jabs", 6: "Dash attack", 7: "Forward tilt", 8: "Up tilt",
         9: "Down tilt", 10: "Forward smash", 11: "Up smash", 12: "Down smash", 13: "Neutral air",
         14: "Forward air", 15: "Back air", 16: "Up air", 17: "Down air", 18: "Neutral B", 19: "Side B",
         20: "Up B", 21: "Down B", 50: "Getup attack", 51: "Getup attack", 52: "Pummel", 53: "Forward throw",
         54: "Back throw", 55: "Up throw", 56: "Down throw", 61: "Ledge attack", 62: "Ledge attack"}


def _being_hit(state):
    return 75 <= state <= 91 or state == 38 or 223 <= state <= 232      # damaged, tumble, grabbed


def _in_control(state):
    return 14 <= state <= 24 or 39 <= state <= 41 or 44 < state <= 64 or state == 212


class _Stats:
    """Per-player technical stats for a 1v1, worked out frame by frame from post-frame events.

    A punish (Slippi calls it a conversion) starts when a player gets hit and lasts until they've been
    back in control for 45 frames or lose a stock. Its opening is a neutral win, unless the attacker was
    being punished at that moment (then it's a counter hit).
    """

    def __init__(self, ports):
        self.ports = ports
        self.prev = {}                        # port -> (state, percent, stocks)
        self.last_frame = {}
        self.punish = {}                      # victim port -> {"start": percent, "reset": n}
        self.out = {p: {"l_cancel_ok": 0, "l_cancel_fail": 0, "openings": 0, "neutral_wins": 0,
                        "counter_hits": 0, "kills": 0, "damage": 0.0, "kill_moves": []} for p in ports}
        self.last_attack = {}

    def post(self, data, pos, size):
        port = data[pos + P_PORT]
        if port not in self.out:
            return
        frame = struct.unpack_from(">i", data, pos + P_FRAME)[0]
        if frame <= self.last_frame.get(port, -1000):
            return                            # a frame sent again after a rollback
        self.last_frame[port] = frame
        state = struct.unpack_from(">H", data, pos + P_STATE)[0]
        percent = struct.unpack_from(">f", data, pos + P_PERCENT)[0]
        stocks = data[pos + P_STOCKS]
        self.last_attack[port] = data[pos + P_LAST_ATTACK]
        if size >= P_LCANCEL:
            lc = data[pos + P_LCANCEL]
            if lc == 1:
                self.out[port]["l_cancel_ok"] += 1
            elif lc == 2:
                self.out[port]["l_cancel_fail"] += 1

        attacker = next(p for p in self.ports if p != port)
        prev = self.prev.get(port)
        self.prev[port] = (state, percent, stocks)
        if prev is None:
            return
        _, prev_percent, prev_stocks = prev
        hit = _being_hit(state) or (percent > prev_percent and stocks == prev_stocks)
        pun = self.punish.get(port)
        if hit:
            if pun is None:
                pun = self.punish[port] = {"start": prev_percent, "reset": 0}
                a = self.out[attacker]
                a["openings"] += 1
                a["counter_hits" if attacker in self.punish else "neutral_wins"] += 1
            pun["reset"] = 0
        if pun is None:
            return
        if stocks < prev_stocks:              # died during the punish: a kill
            a = self.out[attacker]
            a["kills"] += 1
            a["damage"] += max(prev_percent - pun["start"], 0)
            move = MOVES.get(self.last_attack.get(attacker))
            if move:
                a["kill_moves"].append(move)
            del self.punish[port]
            return
        if pun["reset"] or (_in_control(state) and not hit):
            pun["reset"] += 1
        if pun["reset"] > PUNISH_RESET_FRAMES:
            self.out[attacker]["damage"] += max(percent - pun["start"], 0)
            del self.punish[port]

    def result(self):
        for victim, pun in self.punish.items():   # still going when the game ended
            attacker = next(p for p in self.ports if p != victim)
            self.out[attacker]["damage"] += max(self.prev[victim][1] - pun["start"], 0)
        self.punish = {}
        for o in self.out.values():
            o["damage"] = round(o["damage"], 1)
        return self.out


def _read_fast(path, with_stats=True):
    """Read what parse_slp needs: game start, game end, metadata, each port's last stock count and,
    for 1v1 games, technical stats.

    py-slippi builds Python objects for every event of every frame (~0.3 s a replay); this walks the
    raw event stream by payload size and only decodes the post-frame bytes it uses.
    Returns (start, end, metadata, {port_index: stocks}, {port_index: stats} or None).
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
    stats = None
    while pos < raw_end:
        code = data[pos]
        size = sizes[code]
        if code == EV_POST:
            if not data[pos + 6]:                                    # leader, not Nana
                stocks[data[pos + 5]] = data[pos + 1 + POST_STOCKS]
                if stats:
                    stats.post(data, pos, size)
        elif code == EV_START:
            start = Start._parse(io.BytesIO(data[pos + 1:pos + 1 + size]))
            ports = [i for i, p in enumerate(start.players) if p is not None]
            if with_stats and len(ports) == 2:
                stats = _Stats(ports)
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
    return start, end, meta, stocks, stats.result() if stats else None


def _read_full(path):
    g = Game(path)
    last = g.frames[-1]
    stocks = {i: port.leader.post.stocks for i, port in enumerate(last.ports) if port}
    return g.start, g.end, g.metadata, stocks, None


STAT_FIELDS = ("l_cancel_ok", "l_cancel_fail", "openings", "neutral_wins", "counter_hits", "kills", "damage")


def stat_columns(st):
    """One player's stats as GamePlayer column values (all None when there are none, e.g. doubles)."""
    if not st:
        return {f: None for f in STAT_FIELDS} | {"kill_moves": None}
    return {f: st[f] for f in STAT_FIELDS} | {"kill_moves": ",".join(st["kill_moves"]) or None}


def replay_stats(path):
    """{port number: stat columns} for a saved replay, for games imported before stats existed."""
    try:
        start, *_, stats = _read_fast(path)
    except Exception:
        return {}
    return {i + 1: stat_columns((stats or {}).get(i)) for i, p in enumerate(start.players) if p is not None}


def parse_slp(path):
    try:
        start, end, meta, final_stocks, stats = _read_fast(path)
    except Exception:
        start, end, meta, final_stocks, stats = _read_full(path)    # slower, but handles anything py-slippi can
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
            **stat_columns((stats or {}).get(i)),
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
        "stats_v": STATS_VERSION,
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