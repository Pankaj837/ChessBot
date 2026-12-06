"""A/B match runner that uses the OFFICIAL referee code from the starter kit.

Each game: a fresh process per bot (kit BotProcess), the kit's play_game (same
adjudication, 200-ply cap, time limit + 50 ms tolerance). Random Chess960
positions, each played twice with colours swapped. Games run in parallel
(default 6 = half of this laptop's threads, like the arena's policy).

Telemetry: bots started by this runner get CBOT_TELEMETRY=1 in their environment;
our bot then prints one line per move to stderr: "#T depth nodes seconds".
Those lines are captured to a temp file and summarised (avg depth, nodes/s).

    .venv/Scripts/python.exe tools/match.py A.py B.py --games 200 --time 0.25 [--sprt] [--tag name]

One summary line goes to stdout; every game goes to results/raw/<tag>.jsonl.
"""
import argparse
import json
import os
import sys
import tempfile
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KIT = ROOT / "starter-kit"
sys.path.insert(0, str(KIT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from stats import fmt, summarize  # noqa: E402

NAMED = {"level1": KIT / "house_bots" / "level1.py", "level2": KIT / "house_bots" / "level2.py",
         "greedy": KIT / "examples" / "greedy_bot.py", "random": KIT / "examples" / "random_bot.py"}
for _n in ("stockfish1320", "stockfish1500", "stockfish2100", "stockfish_skill0"):
    NAMED[_n] = KIT / "practice" / f"{_n}.py"
SF_EXE = next((ROOT / "tools" / "ext").rglob("stockfish*.exe"), None) if (ROOT / "tools" / "ext").exists() else None


def _telemetry(path):
    depths, nodes, secs, smax, inner = [], 0, 0.0, 0.0, []
    try:
        for line in open(path, encoding="utf-8", errors="replace"):
            if line.startswith("#T "):
                p = line.split()
                depths.append(int(p[1])); nodes += int(p[2]); secs += float(p[3]); smax = max(smax, float(p[3])); inner.append(round(float(p[3]), 4))
    except OSError:
        pass
    return {"moves": len(depths), "depth": sum(depths) / len(depths) if depths else 0.0,
            "nps": nodes / secs if secs > 0 else 0.0, "inner_max": smax, "inner": inner}


def play_one(job):
    """Runs in a pool worker. job = (index, pair, pid, a_path, b_path, a_white, time, variant)."""
    from core.bot_runner import BotProcess
    from core.referee import play_game
    i, pair, pid, a_path, b_path, a_white, tl, variant = job
    os.environ["CBOT_TELEMETRY"] = "1"
    if SF_EXE:
        os.environ.setdefault("STOCKFISH_PATH", str(SF_EXE))
    tmp = Path(tempfile.mkdtemp(prefix="cbm_"))
    fa, fb = open(tmp / "a.err", "w"), open(tmp / "b.err", "w")
    try:
        A, B = BotProcess(a_path, name="A", stderr=fa), BotProcess(b_path, name="B", stderr=fb)
        white, black = (A, B) if a_white else (B, A)
        t0 = time.time()
        r = play_game(white, black, pid, tl, variant=variant)
        fa.close(); fb.close()
        ta, tb = r.think_times.get("A", []), r.think_times.get("B", [])
        rec = {"i": i, "pair": pair, "pid": pid, "a_white": a_white, "result": r.result, "reason": r.reason,
               "plies": r.plies, "score_a": r.score_for(a_white), "maxt_a": max(ta, default=0.0),
               "maxt_b": max(tb, default=0.0), "tel_a": _telemetry(tmp / "a.err"), "tel_b": _telemetry(tmp / "b.err"),
               "times_a": [round(x, 4) for x in ta], "times_b": [round(x, 4) for x in tb],
               "error": r.error.strip().splitlines()[-1][:300] if r.error else "", "wall": time.time() - t0}
        if r.error:  # keep the full error text for diagnosis
            rec["error_full"] = r.error[-2000:]
            rec["stderr_a"] = (tmp / "a.err").read_text(errors="replace")[-1500:]
        return rec
    finally:
        for f in (fa, fb):
            if not f.closed:
                f.close()
        for f in tmp.iterdir():
            try: f.unlink()
            except OSError: pass
        try: tmp.rmdir()
        except OSError: pass


FAIL_WORDS = ("timeout", "crash", "illegal", "invalid", "failed")


def failures(games, side):
    """Count losses by rule failure for side 'A' or 'B'."""
    out = {}
    for g in games:
        a_lost = g["score_a"] == 0.0
        loser_is = "A" if a_lost else ("B" if g["score_a"] == 1.0 else None)
        if loser_is == side:
            for w in FAIL_WORDS:
                if w in g["reason"]:
                    out[w] = out.get(w, 0) + 1
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("a"); ap.add_argument("b")
    ap.add_argument("--games", type=int, default=100)
    ap.add_argument("--time", type=float, default=0.25)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--variant", default="standard")
    ap.add_argument("--sprt", action="store_true", help="stop early when SPRT(elo0, elo1) decides")
    ap.add_argument("--elo0", type=float, default=0.0); ap.add_argument("--elo1", type=float, default=20.0)
    ap.add_argument("--tag", default=None)
    args = ap.parse_args()

    a = str(NAMED.get(args.a, Path(args.a).resolve())); b = str(NAMED.get(args.b, Path(args.b).resolve()))
    import random
    seed = args.seed if args.seed is not None else random.randrange(10**9)
    n_pairs = (args.games + 1) // 2
    rng = random.Random(seed)
    pids = [rng.randrange(960) for _ in range(n_pairs)]   # may repeat after 960 pairs; fine
    jobs = []
    for p, pid in enumerate(pids):
        jobs.append((2 * p, p, pid, a, b, True, args.time, args.variant))
        jobs.append((2 * p + 1, p, pid, a, b, False, args.time, args.variant))
    tag = args.tag or f"{Path(a).stem}_vs_{Path(b).stem}_{args.time}s_{int(time.time())}"
    out = ROOT / "results" / "raw" / f"{tag}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)

    games, t0, voids = [], time.time(), 0
    with open(out, "w", encoding="utf-8") as f, ProcessPoolExecutor(args.workers) as ex:
        pending = {ex.submit(play_one, j) for j in jobs}
        stop = False
        while pending:
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for fu in done:
                try:
                    g = fu.result()
                except Exception as e:  # infrastructure error, not a bot result
                    print(f"[match] job error: {e!r}", file=sys.stderr)
                    continue
                games.append(g)
                f.write(json.dumps(g) + "\n"); f.flush()
            if args.sprt and not stop:
                s = summarize(games, args.elo0, args.elo1)
                if s["verdict"] != "-":
                    stop = True
                    for fu in pending:
                        fu.cancel()
                    pending = {fu for fu in pending if not fu.cancelled()}
    s = summarize(games, args.elo0, args.elo1)
    fa, fb = failures(games, "A"), failures(games, "B")
    mta = max((g["maxt_a"] for g in games), default=0); mtb = max((g["maxt_b"] for g in games), default=0)
    def tel(k):
        ts = [g[k] for g in games if g[k]["moves"]]
        if not ts: return "-"
        return (f"d{sum(t['depth'] for t in ts) / len(ts):.1f}/{sum(t['nps'] for t in ts) / len(ts) / 1000:.1f}knps"
                f"/inner{max(t.get('inner_max', 0) for t in ts):.3f}")
    plies = sum(g["plies"] for g in games) / max(1, len(games))
    reasons = {}
    for g in games:
        reasons[g["reason"]] = reasons.get(g["reason"], 0) + 1
    top = ", ".join(f"{k}:{v}" for k, v in sorted(reasons.items(), key=lambda kv: -kv[1])[:4])
    print(f"{Path(a).stem} vs {Path(b).stem} @{args.time}s: {fmt(s)} | fails A{fa or ''} B{fb or ''} | "
          f"maxT A {mta:.3f} B {mtb:.3f} | A {tel('tel_a')} B {tel('tel_b')} | avg {plies:.0f} plies | {top} | "
          f"void {voids} | {time.time() - t0:.0f}s seed {seed} -> {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
