"""Generate training positions for Texel tuning from OUR OWN self-play games.

Each game: random Chess960 start, 2-6 random plies for variety, then the bot plays
itself in-process at a short fixed time per move (no referee needed: legality is
guaranteed by python-chess). Every position after ply 8 that is not in check is
written with the final game result (1 = White won, 0.5 draw, 0 = Black won).

    .venv/Scripts/python.exe tools/selfplay_data.py versions/v1.py --games 500 --time 0.04 --workers 6 --out results/raw/selfplay_v1.txt
Output format per line: FEN;result
"""
import argparse
import importlib.util
import random
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path


def load_bot(path):
    spec = importlib.util.spec_from_file_location("selfplay_bot", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def play(job):
    bot_path, seed, tl = job
    import chess
    bot = load_bot(bot_path)   # fresh module per game = fresh transposition table, like the arena
    rng = random.Random(seed)
    board = chess.Board.from_chess960_pos(rng.randrange(960))
    for _ in range(rng.randrange(2, 7)):
        moves = list(board.legal_moves)
        if not moves:
            break
        board.push(rng.choice(moves))
    fens = []
    while True:
        if board.is_game_over() or board.is_repetition(3) or board.is_fifty_moves() or board.ply() >= 200:
            break
        if board.ply() >= 8 and not board.is_check():
            fens.append(board.fen())
        board.push(bot.get_move(board, tl))
    outcome = board.outcome()
    if outcome is None or outcome.winner is None:
        result = "0.5"
    else:
        result = "1" if outcome.winner == chess.WHITE else "0"
    return [f"{f};{result}" for f in fens], result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("bot"); ap.add_argument("--games", type=int, default=200)
    ap.add_argument("--time", type=float, default=0.04); ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--seed", type=int, default=1); ap.add_argument("--out", required=True)
    a = ap.parse_args()
    bot = str(Path(a.bot).resolve())
    jobs = [(bot, a.seed * 100000 + i, a.time) for i in range(a.games)]
    counts = {"1": 0, "0.5": 0, "0": 0}
    n, t0 = 0, time.time()
    with open(a.out, "a", encoding="utf-8") as f, ProcessPoolExecutor(a.workers) as ex:
        for lines, res in ex.map(play, jobs, chunksize=2):
            f.write("\n".join(lines) + ("\n" if lines else ""))
            n += len(lines); counts[res] += 1
    print(f"selfplay: {a.games} games (W {counts['1']} D {counts['0.5']} B {counts['0']}), {n} positions -> {a.out} "
          f"in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
