"""Measure the referee's hidden per-move overhead (time counted against us but outside get_move).

A probe bot returns its first legal move instantly and reports how long get_move itself took.
The referee measures request->answer wall time. The difference is the overhead we must budget for,
and we check how it grows with the length of the move history (the worker replays every move).
Usage: python tools/probe_overhead.py   (run with the .venv interpreter)
"""
import sys, time, statistics
from pathlib import Path
KIT = Path(__file__).resolve().parents[1] / "starter-kit"
sys.path.insert(0, str(KIT))
import chess
from core.bot_runner import BotProcess
from core.positions import start_board

PROBE = Path(__file__).with_name("_probe_bot.py")
PROBE.write_text("import chess\ndef get_move(board, t):\n    return next(iter(board.legal_moves))\n")

def main():
    import random
    rng = random.Random(1)
    bot = BotProcess(PROBE, name="probe", stderr=None)
    bot.start()
    board = start_board(rng.randrange(960))
    fen = board.fen()
    rows = {}
    # walk a random game of up to 200 plies, timing a request at each ply
    while board.ply() < 200:
        if board.is_game_over():
            board = start_board(rng.randrange(960)); fen = board.fen()
        moves = [m.uci() for m in board.move_stack]
        samples = []
        for _ in range(5):
            r = bot.request_move(fen, moves, 0.25)
            samples.append(r.seconds)
        rows.setdefault(len(moves) // 50 * 50, []).append(max(samples))
        board.push(rng.choice(list(board.legal_moves)))
    bot.close()
    for k in sorted(rows):
        v = rows[k]
        print(f"history {k:3d}-{k+49:3d} plies: median {statistics.median(v)*1000:5.1f} ms, max {max(v)*1000:5.1f} ms")
    PROBE.unlink()

if __name__ == "__main__":
    main()
