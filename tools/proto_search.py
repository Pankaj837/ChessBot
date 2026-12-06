"""Throw-away prototype search to ground Phase 1 estimates (NOT the bot).

Iterative-deepening negamax alpha-beta + quiescence + dict TT + MVV-LVA,
material-only eval. Measures nodes/s and depth reached in a fixed budget,
and compares full legal generation vs staged (TT move, then captures, then rest).
    .venv/Scripts/python.exe tools/proto_search.py [budget_seconds]
"""
import sys
import time

import chess

sys.path.insert(0, __file__.rsplit("\\", 1)[0].rsplit("/", 1)[0])
from bench_primitives import make_positions  # noqa: E402

VAL = [0, 100, 320, 330, 500, 900, 0]
INF = 10**6


class Stop(Exception):
    pass


class Proto:
    def __init__(self, staged):
        self.staged = staged
        self.tt = {}
        self.nodes = 0

    def evaluate(self, b):
        s = 0
        w, bl = b.occupied_co
        for pt in range(1, 6):
            m = b.pieces_mask(pt, True)
            s += VAL[pt] * ((m & w).bit_count() - (m & bl).bit_count()) if False else 0
        for pt in range(1, 6):
            s += VAL[pt] * (b.pieces_mask(pt, True).bit_count() - b.pieces_mask(pt, False).bit_count())
        return s if b.turn else -s

    def qs(self, b, a, beta):
        self.nodes += 1
        if not self.nodes & 255 and time.perf_counter() > self.deadline:
            raise Stop
        stand = self.evaluate(b)
        if stand >= beta:
            return stand
        if stand > a:
            a = stand
        caps = sorted(b.generate_legal_captures(),
                      key=lambda m: -(VAL[b.piece_type_at(m.to_square) or 1] * 8 - VAL[b.piece_type_at(m.from_square)] // 100))
        for m in caps:
            b.push(m)
            s = -self.qs(b, -beta, -a)
            b.pop()
            if s >= beta:
                return s
            if s > a:
                a = s
        return a

    def ordered(self, b, ttm):
        if self.staged:
            if ttm is not None and b.is_legal(ttm):
                yield ttm
            caps = sorted((m for m in b.generate_legal_captures() if m != ttm),
                          key=lambda m: -(VAL[b.piece_type_at(m.to_square) or 1] * 8 - VAL[b.piece_type_at(m.from_square)] // 100))
            yield from caps
            for m in b.generate_legal_moves():
                if m != ttm and not b.is_capture(m):
                    yield m
        else:
            ms = list(b.legal_moves)
            ms.sort(key=lambda m: (m != ttm, -(VAL[b.piece_type_at(m.to_square) or 0] * 8) if b.is_capture(m) else 1))
            yield from ms

    def search(self, b, d, a, beta):
        if d <= 0:
            return self.qs(b, a, beta)
        self.nodes += 1
        if not self.nodes & 255 and time.perf_counter() > self.deadline:
            raise Stop
        key = hash(b._transposition_key())
        e = self.tt.get(key)
        ttm = None
        if e:
            ed, es, ef, ttm = e
            if ed >= d and (ef == 0 or (ef == 1 and es >= beta) or (ef == 2 and es <= a)):
                return es
        a0, best, bm, n = a, -INF, None, 0
        for m in self.ordered(b, ttm):
            n += 1
            b.push(m)
            s = -self.search(b, d - 1, -beta, -a)
            b.pop()
            if s > best:
                best, bm = s, m
                if s > a:
                    a = s
                    if s >= beta:
                        break
        if n == 0:
            return -INF + 1 if b.is_check() else 0
        self.tt[key] = (d, best, 1 if best >= beta else (0 if best > a0 else 2), bm)
        return best

    def go(self, b, budget):
        self.deadline = time.perf_counter() + budget
        self.nodes = 0
        depth = 0
        try:
            for d in range(1, 30):
                self.search(b, d, -INF, INF)
                depth = d
        except Stop:
            pass
        return depth, self.nodes


def main():
    budget = float(sys.argv[1]) if len(sys.argv) > 1 else 0.15
    P = make_positions(30, seed=11)
    for staged in (False, True):
        ds, ns = [], 0
        t = time.perf_counter()
        for b in P:
            d, n = Proto(staged).go(b, budget)
            ds.append(d); ns += n
        el = time.perf_counter() - t
        print(f"budget {budget}s staged={staged}: avg depth {sum(ds)/len(ds):.2f} (min {min(ds)}, max {max(ds)}), "
              f"{ns/el:.0f} nodes/s")


if __name__ == "__main__":
    main()
