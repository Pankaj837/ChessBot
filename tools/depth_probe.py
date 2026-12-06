"""Single-process depth/speed probe: run get_move of one or more bot files on the same
positions at a given time limit; print avg depth, nodes/s and avg time. No parallel load.
    python tools/depth_probe.py --time 0.25 versions/a.py versions/b.py"""
import argparse, importlib.util, random, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import chess
from bench_primitives import make_positions

ap = argparse.ArgumentParser(); ap.add_argument("bots", nargs="+"); ap.add_argument("--time", type=float, default=0.25)
ap.add_argument("--n", type=int, default=30); ap.add_argument("--profile", action="store_true")
a = ap.parse_args()
P = make_positions(a.n, seed=5)
for path in a.bots:
    spec = importlib.util.spec_from_file_location(Path(path).stem, path); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    depths, nodes, secs = [], 0, 0.0
    if a.profile:
        import cProfile, pstats; pr = cProfile.Profile(); pr.enable()
    for b in P:
        b = b.copy(); m._moves_played = 5
        t = time.perf_counter(); mv = m.get_move(b, a.time); dt = time.perf_counter() - t
        depths.append(getattr(m.ENGINE, "last_depth", 0)); nodes += m.ENGINE.nodes; secs += dt
    if a.profile:
        pr.disable(); pstats.Stats(pr).sort_stats("tottime").print_stats(14)
    print(f"{Path(path).stem}: depth {sum(depths)/len(depths):.2f}, nodes/s {nodes/secs:,.0f}, nodes/move {nodes/len(P):,.0f}, avg time {secs/len(P):.3f}s")
