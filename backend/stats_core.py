"""Winrates, time series and a small win-probability model. No database code in here.

A "game" is a dict: id, ts (datetime or None), stage, set_id, mine, theirs, opp, won (True/False/None).
`mine` is your character, `theirs` the opponent's character, `opp` the opponent's name.
"""
import math
from collections import defaultdict
from math import comb


# ---------------------------------------------------------------- records

def record(games):
    decided = [g for g in games if g["won"] is not None]
    wins = sum(1 for g in decided if g["won"])
    n = len(decided)
    return {"games": n, "wins": wins, "losses": n - wins, "winrate": wins / n if n else None}


def set_results(games):
    """One entry per finished set (oldest first): when it started and whether you won it.
    Level sets (equal wins) are skipped. Only the games passed in are counted, so a stage filter narrows each set."""
    per_set = {}
    for g in games:
        if g["set_id"] is None or g["won"] is None:
            continue
        s = per_set.setdefault(g["set_id"], {"w": 0, "l": 0, "ts": g["ts"]})
        s["w" if g["won"] else "l"] += 1
        if g["ts"] and (s["ts"] is None or g["ts"] < s["ts"]):
            s["ts"] = g["ts"]
    out = [{"id": i, "ts": s["ts"], "won": s["w"] > s["l"]} for i, s in per_set.items() if s["w"] != s["l"]]
    out.sort(key=lambda s: (s["ts"] is not None, s["ts"].timestamp() if s["ts"] else 0, s["id"]))
    return out


def set_record(games):
    r = record(set_results(games))                    # a set result has the same shape as a game: ts + won
    return {"sets": r["games"], "won": r["wins"], "lost": r["losses"], "winrate": r["winrate"]}


def timeline(games, window):
    """Rolling winrate over the last `window` games, one point per game, oldest first."""
    decided = [g for g in games if g["won"] is not None]
    out = []
    for i, g in enumerate(decided):
        recent = decided[max(0, i - window + 1): i + 1]
        out.append({"date": g["ts"].date().isoformat() if g["ts"] else None,
                    "n": i + 1, "won": g["won"],
                    "wr": sum(1 for r in recent if r["won"]) / len(recent)})
    return out


def monthly(games):
    buckets = defaultdict(lambda: [0, 0])
    for g in games:
        if g["won"] is None or not g["ts"]:
            continue
        b = buckets[g["ts"].strftime("%Y-%m")]
        b[0] += 1
        b[1] += 1 if g["won"] else 0
    return [{"month": m, "games": n, "wins": w, "winrate": w / n} for m, (n, w) in sorted(buckets.items())]


# ---------------------------------------------------------------- win-probability model
# Logistic regression on one-hot features (opponent, characters, matchup, stage, matchup+stage),
# with L2 shrinkage so rare combinations stay close to your overall winrate.

def feats(opp, mine, theirs, stage):
    f = []
    if opp:
        f.append(f"opp:{opp}")
    if mine:
        f.append(f"mine:{mine}")
    if theirs:
        f.append(f"theirs:{theirs}")
    if mine and theirs:
        f.append(f"matchup:{mine}>{theirs}")
    if stage:
        f.append(f"stage:{stage}")
    if mine and theirs and stage:
        f.append(f"matchup_stage:{mine}>{theirs}@{stage}")
    return f


def fit(rows, lam=2.0, iters=80):
    agg = defaultdict(lambda: [0, 0])                 # identical feature sets are counted together
    for r in rows:
        a = agg[tuple(feats(r["opp"], r["mine"], r["theirs"], r["stage"]))]
        a[0] += 1
        a[1] += 1 if r["won"] else 0
    total = sum(n for n, _ in agg.values())
    count = defaultdict(float)
    for fs, (n, _) in agg.items():
        for f in fs:
            count[f] += n
    w = defaultdict(float)
    nf = 6                                            # most features one game can have; keeps the steps stable
    for _ in range(iters):
        grad, gbias = defaultdict(float), 0.0
        for fs, (n, wins) in agg.items():
            z = w["bias"] + sum(w[f] for f in fs)
            e = n / (1 + math.exp(-z)) - wins
            gbias += e
            for f in fs:
                grad[f] += e
        w["bias"] -= gbias / (0.25 * total * (nf + 1) + 1e-9)
        for f, g in grad.items():
            w[f] -= (g + lam * w[f]) / (0.25 * count[f] * nf + lam)
    return dict(w)


def logit(w, fs):
    return w.get("bias", 0.0) + sum(w.get(f, 0.0) for f in fs)


def prob(w, fs):
    return 1 / (1 + math.exp(-logit(w, fs)))


def evaluate(rows):
    """Train on the older 80% of games and test on the newest 20%, against 'always guess your usual result'."""
    rows = [r for r in rows if r["won"] is not None]
    if len(rows) < 40:
        return None
    cut = int(len(rows) * 0.8)
    train, test = rows[:cut], rows[cut:]
    w = fit(train)
    usual = sum(1 for r in train if r["won"]) * 2 >= len(train)
    model_ok = sum(1 for r in test if (prob(w, feats(r["opp"], r["mine"], r["theirs"], r["stage"])) >= 0.5) == r["won"])
    base_ok = sum(1 for r in test if usual == r["won"])
    return {"tested_on": len(test), "model_accuracy": model_ok / len(test), "baseline_accuracy": base_ok / len(test)}


def score_probs(p_first, first_to, p_rest=None):
    """Chance of each final score. Game 1 is won with p_first, every later game with p_rest (default: the same)."""
    p_rest = p_first if p_rest is None else p_rest
    states, final = {(0, 0): 1.0}, defaultdict(float)
    for n in range(2 * first_to - 1):
        p = p_first if n == 0 else p_rest
        nxt = defaultdict(float)
        for (w, l), pr in states.items():
            for w2, l2, q in ((w + 1, l, p), (w, l + 1, 1 - p)):
                if first_to in (w2, l2):
                    final[(w2, l2)] += pr * q
                else:
                    nxt[(w2, l2)] += pr * q
        states = nxt
    wins = [(f"{first_to}-{j}", final[(first_to, j)]) for j in range(first_to)]
    losses = [(f"{i}-{first_to}", final[(i, first_to)]) for i in range(first_to)]
    return wins + losses