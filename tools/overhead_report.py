"""Per-move 'outside get_move' overhead from a match log: referee time minus the bot's own
measured time (telemetry), for every move. Prints the distribution and the worst cases.
    python tools/overhead_report.py results/raw/<log>.jsonl"""
import json, sys
outs, rows = [], []
for line in open(sys.argv[1], encoding="utf-8"):
    g = json.loads(line)
    for side in ("a", "b"):
        ref, inn = g.get(f"times_{side}", []), g[f"tel_{side}"].get("inner", [])
        # moves with exactly one legal move return before telemetry, so align only when counts match
        if len(ref) == len(inn):
            for k, (r, i) in enumerate(zip(ref, inn)):
                outs.append(r - i); rows.append((r - i, r, g["i"], k))
outs.sort()
if outs:
    q = lambda f: outs[min(len(outs) - 1, int(f * len(outs)))]
    print(f"{len(outs)} moves: outside overhead median {q(.5)*1000:.1f} ms, p99 {q(.99)*1000:.1f} ms, "
          f"p99.9 {q(.999)*1000:.1f} ms, max {outs[-1]*1000:.1f} ms; >50ms: {sum(o > .05 for o in outs)}, >100ms: {sum(o > .1 for o in outs)}")
    print("worst:", sorted(rows, reverse=True)[:5])
