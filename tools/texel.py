"""Texel tuning of our evaluation tables from our own self-play positions (offline, numpy).

Idea: the eval is linear in its parameters (material + square bonuses, middlegame
and endgame parts blended by the game phase). For each training position we know
the game result r in {0, 0.5, 1}. We choose parameters w minimising
    mean( (r - sigmoid(K * eval_w(position) / 400))^2 )
i.e. "how well does the eval predict who wins". K is fitted first and then fixed.
Only quiet positions are used (the bot's quiescence score equals its static eval),
so the eval is not blamed for pending captures.

    .venv/Scripts/python.exe tools/texel.py versions/v1.py results/raw/selfplay_*.txt --out results/texel_tables.py
Writes the tuned MG/EG tables (ints) as Python source to paste into bot.py.
"""
import argparse
import glob
import importlib.util
import sys
import time

import chess
import numpy as np

KINDS = 6
N_PST = KINDS * 64          # (kind, white-relative square)
N_PARAM = 2 * N_PST + 1     # mg block, eg block, tempo
# Everything else the bot's eval adds (pawn structure, rook files, ...) enters as a FIXED
# offset per position, so the tables are tuned in the presence of those terms.


def load_bot(path):
    spec = importlib.util.spec_from_file_location("tbot", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def features(board, phase_weight, phase_total):
    """Sparse feature list (index, value) such that eval_white = sum(w[i] * v)."""
    phase = 0
    pieces = []
    for colour, sign in ((chess.WHITE, 1.0), (chess.BLACK, -1.0)):
        for kind in range(1, 7):
            bits = board.pieces_mask(kind, colour)
            phase += phase_weight[kind] * bits.bit_count()
            for sq in chess.scan_forward(bits):
                rel = sq if colour == chess.WHITE else chess.square_mirror(sq)
                pieces.append(((kind - 1) * 64 + rel, sign))
    phase = min(phase, phase_total)
    mg, eg = phase / phase_total, (phase_total - phase) / phase_total
    idx, val = [], []
    for i, s in pieces:
        idx += [i, N_PST + i]; val += [s * mg, s * eg]
    idx.append(2 * N_PST); val.append(1.0 if board.turn == chess.WHITE else -1.0)
    return idx, val


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("bot"); ap.add_argument("data", nargs="+")
    ap.add_argument("--out", default="results/texel_tables.py")
    ap.add_argument("--epochs", type=int, default=400); ap.add_argument("--lr", type=float, default=2.0)
    ap.add_argument("--reg", type=float, default=2e-6, help="L2 pull toward the starting (formula) values")
    ap.add_argument("--max", type=int, default=2_000_000)
    a = ap.parse_args()
    bot = load_bot(a.bot)
    files = [f for pat in a.data for f in glob.glob(pat)]
    lines = [l.strip() for f in files for l in open(f, encoding="utf-8") if ";" in l][: a.max]
    print(f"{len(lines)} raw positions from {len(files)} files")

    # starting weights = the bot's current tables
    w0 = np.zeros(N_PARAM, dtype=np.float64)
    for kind in range(1, 7):
        for sq in range(64):
            w0[(kind - 1) * 64 + sq] = bot.TABLE_MG[chess.WHITE][kind][sq]
            w0[N_PST + (kind - 1) * 64 + sq] = bot.TABLE_EG[chess.WHITE][kind][sq]
    w0[2 * N_PST] = bot.TEMPO
    w0_lookup = w0.__getitem__
    offsets = []

    # quiet filter + features
    eng = bot.ENGINE
    eng.deadline = float("inf"); eng.strict_rules = False
    rows_idx, rows_val, results, t0 = [], [], [], time.time()
    kept = 0
    for line in lines:
        fen, res = line.rsplit(";", 1)
        b = chess.Board(fen, chess960=True)
        static = bot.evaluate(b)
        if eng.quiesce(b, -bot.INF, bot.INF, 0) != static:
            continue
        i, v = features(b, bot.PHASE_WEIGHT, bot.PHASE_TOTAL)
        white_eval = static if b.turn == chess.WHITE else -static
        table_part = sum(w0_lookup(ii) * vv for ii, vv in zip(i, v))
        offsets.append(white_eval - table_part)
        rows_idx.append(i); rows_val.append(v); results.append(float(res)); kept += 1
    print(f"{kept} quiet positions kept ({time.time() - t0:.0f}s)")
    width = max(len(i) for i in rows_idx)
    I = np.zeros((kept, width), dtype=np.int32); V = np.zeros((kept, width), dtype=np.float32)
    for r, (i, v) in enumerate(zip(rows_idx, rows_val)):
        I[r, :len(i)] = i; V[r, :len(v)] = v
    R = np.array(results, dtype=np.float32)
    OFF = np.array(offsets, dtype=np.float64)
    # hold out the last 10% of positions (later games) to check we generalise, not memorise
    split = int(kept * 0.9)
    I_val, V_val, R_val, OFF_val = I[split:], V[split:], R[split:], OFF[split:]
    I, V, R, OFF = I[:split], V[:split], R[:split], OFF[:split]
    print(f"offset (non-table eval terms): mean |offset| {np.abs(OFF).mean():.1f} cp")
    w = w0.copy()

    def scores(wv):
        return (wv[I] * V).sum(axis=1) + OFF

    def loss(wv, k):
        p = 1.0 / (1.0 + np.power(10.0, -k * scores(wv) / 400.0))
        return float(np.mean((R - p) ** 2))

    ks = np.linspace(0.05, 3.0, 60)
    K = float(ks[np.argmin([loss(w, k) for k in ks])])
    print(f"K = {K:.2f}, start loss {loss(w, K):.5f}")

    # Adam on the full batch
    m = np.zeros_like(w); v2 = np.zeros_like(w); b1, b2, eps = 0.9, 0.999, 1e-8
    c = np.log(10) * K / 400.0
    for ep in range(1, a.epochs + 1):
        s = scores(w)
        p = 1.0 / (1.0 + np.power(10.0, -K * s / 400.0))
        d = (-2.0 * (R - p) * p * (1 - p) * c / len(R)).astype(np.float64)
        g = np.zeros_like(w)
        np.add.at(g, I.ravel(), (V * d[:, None]).ravel())
        g += 2 * a.reg * (w - w0)
        m = b1 * m + (1 - b1) * g; v2 = b2 * v2 + (1 - b2) * g * g
        w -= a.lr * (m / (1 - b1 ** ep)) / (np.sqrt(v2 / (1 - b2 ** ep)) + eps)
        if ep % 50 == 0:
            print(f"epoch {ep}: loss {loss(w, K):.5f}")
    final = loss(w, K)
    def val_loss(wv):
        sv = (wv[I_val] * V_val).sum(axis=1) + OFF_val
        pv = 1.0 / (1.0 + np.power(10.0, -K * sv / 400.0))
        return float(np.mean((R_val - pv) ** 2))
    print(f"final loss {final:.5f} (start {loss(w0, K):.5f}); HOLD-OUT loss {val_loss(w):.5f} (start {val_loss(w0):.5f})")

    W = np.rint(w).astype(int)
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(f"# Texel-tuned from {kept} quiet self-play positions, K={K:.2f}, loss {final:.5f}\n")
        f.write(f"TUNED_TEMPO = {int(W[2 * N_PST])}\n")
        for name, off in (("TUNED_MG", 0), ("TUNED_EG", N_PST)):
            f.write(f"{name} = (\n")
            for kind in range(1, 7):
                vals = W[off + (kind - 1) * 64: off + kind * 64]
                rows = [", ".join(f"{x:4d}" for x in vals[r * 8:(r + 1) * 8]) for r in range(8)]
                f.write("    (  # " + chess.piece_name(kind) + "\n" + "".join(f"        {row},\n" for row in rows) + "    ),\n")
            f.write(")\n")
    print(f"wrote {a.out}")


if __name__ == "__main__":
    main()
