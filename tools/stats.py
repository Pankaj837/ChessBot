"""Match statistics: Elo with error bars and SPRT, computed on game PAIRS.

Every Chess960 position is played twice (each bot once with White), so we treat
the pair as one sample (the "pentanomial" model: a pair scores 0, 0.5, 1, 1.5 or 2).
This removes most of the noise from unbalanced start positions.

    python tools/stats.py results/raw/some_match.jsonl     # re-summarise a log
"""
import json
import math
import sys


def elo_from_score(s):
    s = min(max(s, 1e-6), 1 - 1e-6)
    return -400.0 * math.log10(1.0 / s - 1.0)


def score_from_elo(e):
    return 1.0 / (1.0 + 10 ** (-e / 400.0))


def pair_scores(games):
    """games: list of dicts with 'pid', 'pair', 'score_a'. Returns per-pair mean score in [0,1] for complete pairs."""
    pairs = {}
    for g in games:
        pairs.setdefault(g["pair"], []).append(g["score_a"])
    return [sum(v) / 2.0 for v in pairs.values() if len(v) == 2]


MIN_PAIRS = 40          # no SPRT verdict before this many complete game pairs
VAR_FLOOR = 0.01        # per-pair variance floor (all-draw samples must not look certain)


def summarize(games, elo0=0.0, elo1=20.0, alpha=0.05, beta=0.05):
    """Returns a dict: n, w, d, l, score, elo, elo_lo, elo_hi, llr, verdict."""
    w = sum(1 for g in games if g["score_a"] == 1.0)
    d = sum(1 for g in games if g["score_a"] == 0.5)
    l = sum(1 for g in games if g["score_a"] == 0.0)
    n = w + d + l
    out = {"n": n, "w": w, "d": d, "l": l, "score": (w + d / 2) / n if n else 0.5,
           "elo": 0.0, "elo_lo": -999.0, "elo_hi": 999.0, "llr": 0.0, "verdict": "-"}
    ps = pair_scores(games)
    if len(ps) >= 2:
        m = sum(ps) / len(ps)
        var = sum((x - m) ** 2 for x in ps) / (len(ps) - 1)
        var = max(var, VAR_FLOOR)
        se = math.sqrt(var / len(ps))
        out["elo"] = elo_from_score(m)
        out["elo_lo"] = elo_from_score(m - 1.96 * se)
        out["elo_hi"] = elo_from_score(m + 1.96 * se)
        # GSPRT (normal approximation), as used by chess-engine testing frameworks
        s0, s1 = score_from_elo(elo0), score_from_elo(elo1)
        out["llr"] = len(ps) * (s1 - s0) * (2 * m - s0 - s1) / (2 * var)
        lo, hi = math.log(beta / (1 - alpha)), math.log((1 - beta) / alpha)
        if len(ps) >= MIN_PAIRS:
            out["verdict"] = "H1 (better)" if out["llr"] >= hi else ("H0 (not better)" if out["llr"] <= lo else "-")
        out["bounds"] = (lo, hi)
    return out


def fmt(s):
    return (f"{s['n']} games  +{s['w']} ={s['d']} -{s['l']}  score {100 * s['score']:.1f}%  "
            f"Elo {s['elo']:+.0f} [{s['elo_lo']:+.0f},{s['elo_hi']:+.0f}]  LLR {s['llr']:+.2f} {s['verdict']}")


if __name__ == "__main__":
    games = [json.loads(x) for x in open(sys.argv[1], encoding="utf-8") if x.strip()]
    print(fmt(summarize(games)))
