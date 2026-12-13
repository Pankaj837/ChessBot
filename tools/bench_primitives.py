"""Benchmark python-chess primitives on this machine (Phase 1 grounding numbers).

Prints one line per primitive: microseconds per call, averaged over a set of
realistic middlegame-ish Chess960 positions. Run with the .venv interpreter:
    .venv/Scripts/python.exe tools/bench_primitives.py > results/bench_primitives.txt
"""
import gc
import random
import sys
import time

import chess
import chess.polyglot


def make_positions(n=60, seed=1):
    rng = random.Random(seed)
    out = []
    while len(out) < n:
        b = chess.Board.from_chess960_pos(rng.randrange(960))
        for _ in range(rng.randrange(16, 50)):
            moves = list(b.legal_moves)
            if not moves:
                break
            # prefer captures a little so material comes off like a real game
            caps = [m for m in moves if b.is_capture(m)]
            b.push(rng.choice(caps) if caps and rng.random() < 0.4 else rng.choice(moves))
        if not b.is_game_over() and len(list(b.legal_moves)) > 5:
            out.append(b)
    return out


def bench(name, fn, positions, reps=200):
    gc.collect()
    t = time.perf_counter()
    calls = 0
    for _ in range(reps):
        for b in positions:
            calls += fn(b)
    dt = time.perf_counter() - t
    print(f"{name:45s} {dt / calls * 1e6:8.2f} us/call")


def main():
    P = make_positions()
    moves_of = {id(b): list(b.legal_moves) for b in P}
    avg_moves = sum(len(v) for v in moves_of.values()) / len(P)
    print(f"python {sys.version.split()[0]}, chess {chess.__version__}, {len(P)} positions, avg {avg_moves:.1f} legal moves")

    def legal_list(b):
        list(b.legal_moves); return 1

    def pseudo_list(b):
        list(b.generate_pseudo_legal_moves()); return 1

    def legal_caps(b):
        list(b.generate_legal_captures()); return 1

    def push_pop(b):
        ms = moves_of[id(b)]
        for m in ms:
            b.push(m); b.pop()
        return len(ms)

    def push_pop_legal_child(b):  # the realistic inner-node unit: push, gen children, pop
        ms = moves_of[id(b)][:8]
        for m in ms:
            b.push(m); list(b.legal_moves); b.pop()
        return len(ms)

    def is_check(b):
        for _ in range(10): b.is_check()
        return 10

    def gives_check(b):
        ms = moves_of[id(b)]
        for m in ms: b.gives_check(m)
        return len(ms)

    def is_capture(b):
        ms = moves_of[id(b)]
        for m in ms: b.is_capture(m)
        return len(ms)

    def piece_type_at(b):
        ms = moves_of[id(b)]
        for m in ms: b.piece_type_at(m.to_square)
        return len(ms)

    def tkey(b):
        for _ in range(10): b._transposition_key()
        return 10

    def tkey_hash(b):
        for _ in range(10): hash(b._transposition_key())
        return 10

    def zob(b):
        chess.polyglot.zobrist_hash(b); return 1

    def copy_nostack(b):
        b.copy(stack=False); return 1

    def copy_stack(b):
        b.copy(); return 1

    def is_rep2(b):
        b.is_repetition(2); return 1

    def outcome(b):
        b.outcome(); return 1

    def is_checkmate(b):
        b.is_checkmate(); return 1

    def any_legal(b):
        any(b.generate_legal_moves()); return 1

    def is_insufficient(b):
        b.is_insufficient_material(); return 1

    def material_popcount(b):
        for _ in range(10):
            w, k = b.occupied_co[True], 0  # noqa: F841 (the read is part of what is timed)
            for pt, v in ((1, 100), (2, 300), (3, 300), (4, 500), (5, 900)):
                bb = b.pieces_mask(pt, True); k += v * bb.bit_count()
                bb = b.pieces_mask(pt, False); k -= v * bb.bit_count()
        return 10

    def pst_scan(b):  # iterate all pieces with bit tricks (the core of a PST eval)
        tot = 0
        for color in (True, False):
            occ = b.occupied_co[color]
            while occ:
                lsb = occ & -occ
                sq = lsb.bit_length() - 1
                tot += sq
                occ ^= lsb
        return 1

    def piece_map(b):
        b.piece_map(); return 1

    def attacks_all(b):  # attack masks of every piece (mobility eval)
        occ = b.occupied
        n = 0
        while occ:
            lsb = occ & -occ
            sq = lsb.bit_length() - 1
            b.attacks_mask(sq)
            occ ^= lsb
            n += 1
        return 1

    def attackers(b):
        for sq in (b.king(True), b.king(False)):
            if sq is not None:
                b.attackers_mask(not b.color_at(sq), sq)
        return 1

    for name, fn, reps in [
        ("list(legal_moves)", legal_list, 100),
        ("list(generate_pseudo_legal_moves)", pseudo_list, 100),
        ("list(generate_legal_captures)", legal_caps, 100),
        ("push+pop (per move)", push_pop, 30),
        ("push + list(legal_moves) + pop (per child)", push_pop_legal_child, 20),
        ("is_check", is_check, 100),
        ("gives_check (per move)", gives_check, 30),
        ("is_capture (per move)", is_capture, 100),
        ("piece_type_at (per move)", piece_type_at, 100),
        ("_transposition_key()", tkey, 100),
        ("hash(_transposition_key())", tkey_hash, 100),
        ("polyglot.zobrist_hash", zob, 100),
        ("copy(stack=False)", copy_nostack, 100),
        ("copy() with stack", copy_stack, 30),
        ("is_repetition(2) (history ~16-50 plies)", is_rep2, 100),
        ("outcome()", outcome, 100),
        ("is_checkmate()", is_checkmate, 100),
        ("any(generate_legal_moves)", any_legal, 100),
        ("is_insufficient_material()", is_insufficient, 100),
        ("material via pieces_mask+bit_count (both)", material_popcount, 100),
        ("scan all pieces via lsb loop", pst_scan, 200),
        ("piece_map()", piece_map, 100),
        ("attacks_mask for every piece", attacks_all, 50),
        ("attackers_mask on both kings", attackers, 100),
    ]:
        bench(name, fn, P, reps)


if __name__ == "__main__":
    main()
