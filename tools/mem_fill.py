"""Worst-case memory probe: think for long on several positions so the transposition table
fills up to its cap, then print the table size and the process's peak memory (Linux VmHWM).
    python tools/mem_fill.py bot.py [seconds_per_move] [moves]"""
import importlib.util, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import chess
from bench_primitives import make_positions
path = sys.argv[1]; secs = float(sys.argv[2]) if len(sys.argv) > 2 else 3.0; n = int(sys.argv[3]) if len(sys.argv) > 3 else 20
spec = importlib.util.spec_from_file_location("bot", path); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
peak_table = 0
for b in make_positions(n, seed=9):
    m.get_move(b.copy(), secs); peak_table = max(peak_table, len(m.ENGINE.table))
hwm = "n/a"
try:
    for line in open("/proc/self/status"):
        if line.startswith("VmHWM"): hwm = line.split(":")[1].strip()
except OSError:
    pass
print(f"{Path(path).name}: {n} moves x {secs}s, peak TT entries {peak_table:,}, peak memory {hwm}")
