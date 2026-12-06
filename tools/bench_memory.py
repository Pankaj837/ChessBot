"""Measure transposition-table memory per entry and garbage-collection pause times.

Compares TT layouts: dict[int -> tuple], dict[int -> list], and parallel arrays
(array('q') / numpy) indexed by hash & mask. Reports bytes per entry (tracemalloc)
and the time of a full gc.collect() with the table alive.
    .venv/Scripts/python.exe tools/bench_memory.py
"""
import array
import gc
import random
import time
import tracemalloc

import chess

N = 200_000
rng = random.Random(5)
keys = [rng.getrandbits(63) for _ in range(N)]
mv = chess.Move.from_uci("e2e4")


def measure(name, build):
    gc.collect()
    tracemalloc.start()
    t0 = time.perf_counter()
    obj = build()
    build_t = time.perf_counter() - t0
    cur, _ = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    t0 = time.perf_counter()
    gc.collect()
    gc_t = time.perf_counter() - t0
    t0 = time.perf_counter()
    gc.collect(0)
    gc0 = time.perf_counter() - t0
    print(f"{name:42s} {cur / N:7.1f} B/entry  build {build_t*1e3:6.0f} ms  full gc {gc_t*1e3:6.1f} ms  gen0 gc {gc0*1e3:5.2f} ms"
          f"  -> 1M entries ~ {cur / N * 1e6 / 2**20:5.0f} MB")
    return obj


d1 = measure("dict int->tuple(depth,score,flag,Move)", lambda: {k: (5, 123, 1, mv) for k in keys})
del d1
d2 = measure("dict int->tuple(depth,score,flag,int move)", lambda: {k: (5, rng.randrange(-999, 999), 1, 1234) for k in keys})
del d2
d3 = measure("dict int->int (packed fields)", lambda: {k: (rng.randrange(1 << 40)) for k in keys})
del d3


def arrays():
    a = array.array("q", bytes(8 * N))
    b = array.array("q", bytes(8 * N))
    for i, k in enumerate(keys):
        a[i] = k
        b[i] = 12345
    return a, b


d4 = measure("2 x array('q') slots (key, packed data)", arrays)
del d4
