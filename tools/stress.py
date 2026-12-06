"""Stress harness: thousands of move requests through the OFFICIAL kit BotProcess.

Cases: consecutive positions of random Chess960 games (long histories up to ply 199),
hand-made odd positions (one legal move, promotions, many queens, Chess960 castling,
mate-in-1, lone kings, halfmove clock 99, ply 199), and rule-variant games.
Each batch = one fresh bot process (so every batch's first move is a cold start),
as in a real game. Measures referee-side move time, legality, crashes, peak RSS,
import time. Optional CPU contention: --load N busy processes (emulates a slower arena).

    .venv/Scripts/python.exe tools/stress.py bot/bot.py --time 0.25 --batches 40 --load 0
Prints one summary line; details go to results/raw/stress_<tag>.jsonl.
"""
import argparse
import json
import os
import random
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "starter-kit"))
import chess  # noqa: E402
from core import variants  # noqa: E402
from core.bot_runner import BotFailure, BotProcess  # noqa: E402

ODD_FENS = [
    "7k/8/8/8/8/8/6q1/7K w - - 0 1",                          # one legal move
    "8/P6k/8/8/8/8/8/K7 w - - 0 1",                            # promotion
    "4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 1",                       # en passant
    "1r3k1r/pppppppp/8/8/8/8/PPPPPPPP/1R3K1R w HBhb - 0 1",    # 960 castling
    "6k1/8/8/8/8/8/q4PPP/6K1 b - - 0 1",                       # mate in one (black)
    "1PPPPPP1/8/8/2k5/8/8/8/K7 w - - 0 1",                     # six promotions possible
    "Q1Q1Q1Q1/8/1Q1Q1Q1k/8/Q1Q1Q1Q1/8/8/K7 w - - 0 1",         # huge move list
    "rk5r/8/8/8/8/8/8/RK5R w HAha - 0 1",                      # castling with rook beside king
    "brkr4/8/8/8/8/8/8/BRKR4 w DBdb - 0 1",                    # 960 castling: rooks on b,d
    "8/8/8/8/8/5k2/8/5K1R w - - 99 120",                       # halfmove clock 99
    "8/8/4k3/8/8/3QK3/8/8 w - - 0 99",                         # KQ vs K, late ply
    "k7/8/1K6/8/8/8/8/7R w - - 0 1",                           # mate in 1 with rook
    "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1",                   # back-rank mate in 1
    "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1",                    # standard castling both sides
    "8/2P5/8/8/8/8/5p2/K6k w - - 0 1",                         # promotion race
    "4k3/4P3/4K3/8/8/8/8/8 b - - 0 1",                         # stalemate-ish trap
]


def random_game(rng, variant="standard", max_plies=199):
    """Returns (start_fen, list of uci moves) of a game played by a capture-loving random mover."""
    cls = variants.find(variant)
    b = cls.from_chess960_pos(rng.randrange(960))
    start = b.fen()
    target = rng.randrange(20, max_plies + 1)
    while b.ply() < target:
        if b.is_game_over() or b.is_repetition(3):
            break
        ms = list(b.legal_moves)
        caps = [m for m in ms if b.is_capture(m)]
        b.push(rng.choice(caps) if caps and rng.random() < 0.3 else rng.choice(ms))
    return start, [m.uci() for m in b.move_stack]


def requestable(start, moves, variant):
    b = variants.find(variant)(start, chess960=True)
    for u in moves:
        b.push_uci(u)
    return (b, b.outcome() is None and not b.is_fifty_moves() and not b.is_repetition(3) and b.ply() < 200
            and any(True for _ in b.legal_moves))


def peak_rss_mb(proc):
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            class PMC(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                            ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                            ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
            c = PMC(); c.cb = ctypes.sizeof(PMC)
            ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(int(proc._handle)), ctypes.byref(c), c.cb)
            return c.PeakWorkingSetSize / 2**20
        for line in open(f"/proc/{proc.pid}/status"):
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) / 1024
    except Exception:
        return -1.0
    return -1.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("bot")
    ap.add_argument("--time", type=float, default=0.25)
    ap.add_argument("--batches", type=int, default=30, help="random-game batches (one fresh process each)")
    ap.add_argument("--per-batch", type=int, default=40, help="consecutive positions per batch (max)")
    ap.add_argument("--variants", action="store_true", help="also run one batch per rule variant")
    ap.add_argument("--load", type=int, default=0, help="busy processes to run alongside (CPU contention)")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--tag", default="")
    args = ap.parse_args()
    rng = random.Random(args.seed)
    bot = str(Path(args.bot).resolve())
    if sys.platform == "win32" and getattr(sys, "_base_executable", sys.executable) != sys.executable:
        # the venv python.exe is a launcher that spawns the real interpreter: start the real one
        # directly (with the venv's packages on PYTHONPATH) so peak memory is the bot's own
        import site
        os.environ["PYTHONPATH"] = os.pathsep.join(site.getsitepackages())
        sys.executable = sys._base_executable

    batches = [("odd", "standard", [(f, []) for f in ODD_FENS])]
    for _ in range(args.batches):
        start, moves = random_game(rng)
        # consecutive positions of one game, from the end backwards (long histories first)
        ks = sorted(rng.sample(range(len(moves) + 1), min(args.per_batch, len(moves) + 1)))
        batches.append(("game", "standard", [(start, moves[:k]) for k in ks]))
    if args.variants:
        for v in variants.available():
            if v == "standard":
                continue
            cases = []
            for _ in range(6):
                start, moves = random_game(rng, v, 120)
                cases += [(start, moves[:k]) for k in sorted(rng.sample(range(len(moves) + 1), min(5, len(moves) + 1)))]
            batches.append(("variant", v, cases))

    hogs = [subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(args.load)]
    out = ROOT / "results" / "raw" / f"stress_{args.tag or Path(bot).stem}_{args.time}s_load{args.load}.jsonl"
    n = fails = 0
    times, peak, imports, fail_lines = [], 0.0, [], []
    t_start = time.time()
    try:
        with open(out, "w", encoding="utf-8") as f:
            for kind, variant, cases in batches:
                proc = BotProcess(bot, name="bot", stderr=subprocess.DEVNULL)
                t0 = time.perf_counter()
                try:
                    proc.start()
                except BotFailure as e:
                    fails += 1; fail_lines.append(f"load: {e.message[:200]}"); continue
                imports.append(time.perf_counter() - t0)
                try:
                    for start, moves in cases:
                        board, ok = requestable(start, moves, variant)
                        if not ok:
                            continue
                        n += 1
                        rec = {"kind": kind, "variant": variant, "ply": len(moves), "fen": board.fen()}
                        try:
                            ans = proc.request_move(start, moves, args.time, variant)
                            rec["t"] = ans.seconds
                            times.append(ans.seconds)
                            mv = chess.Move.from_uci(ans.uci)
                            if mv not in board.legal_moves:
                                rec["fail"] = f"illegal {ans.uci}"
                        except BotFailure as e:
                            rec["fail"] = f"{e.reason}: {e.message.strip().splitlines()[-1][:200]}"
                        except ValueError as e:
                            rec["fail"] = f"bad uci: {e}"
                        f.write(json.dumps(rec) + "\n")
                        if "fail" in rec:
                            fails += 1; fail_lines.append(f"{variant} ply {rec['ply']}: {rec['fail']}")
                            proc.close(); proc = BotProcess(bot, name="bot", stderr=subprocess.DEVNULL); proc.start()
                    peak = max(peak, peak_rss_mb(proc.proc))
                finally:
                    proc.close()
    finally:
        for h in hogs:
            h.kill()
    times.sort()
    p99 = times[int(0.99 * (len(times) - 1))] if times else 0
    limit = args.time + 0.05
    print(f"stress {Path(bot).stem} @{args.time}s load={args.load}: {n} moves, {fails} FAILS, "
          f"max {max(times, default=0):.3f}s p99 {p99:.3f}s (kill at {limit:.2f}s, headroom {limit - max(times, default=0):.3f}s), "
          f"peak RSS {peak:.0f} MB, import max {max(imports, default=0):.2f}s, {time.time() - t_start:.0f}s"
          + "".join(f"\n  FAIL {x}" for x in fail_lines[:10]))


if __name__ == "__main__":
    main()
