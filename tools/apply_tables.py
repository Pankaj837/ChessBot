"""Create a candidate bot with Texel-tuned tables written in as plain numbers.

    python tools/apply_tables.py versions/v3.py results/texel_tables.py versions/cand_texel.py

The tuned tables (material + square bonus, White's view, a1 = index 0) replace the
formula-built ones. The formula functions stay in the file (they document where the
starting values came from, and are reused by the tuner); TEMPO is replaced too.
"""
import re
import sys
from pathlib import Path

src, tables, out = (Path(p) for p in sys.argv[1:4])
code = src.read_text(encoding="utf-8")
tuned = tables.read_text(encoding="utf-8")

marker = "TABLE_MG, TABLE_EG = _build_tables()\n"
assert code.count(marker) == 1, "table marker not found"
block = ("\n# Texel-tuned values (our own self-play games; see tools/texel.py). Each table is\n"
         "# material + square bonus for a WHITE piece, a1 first, h8 last; Black uses the mirror.\n"
         + tuned.replace("TUNED_TEMPO", "TUNED_TEMPO") + "\n\n"
         "def _tables_from_tuned():\n"
         "    mg = [[[0] * 64 for _ in range(7)] for _ in range(2)]\n"
         "    eg = [[[0] * 64 for _ in range(7)] for _ in range(2)]\n"
         "    for kind in range(1, 7):\n"
         "        for square in range(64):\n"
         "            mirrored = chess.square_mirror(square)\n"
         "            mg[chess.WHITE][kind][square] = mg[chess.BLACK][kind][mirrored] = TUNED_MG[kind - 1][square]\n"
         "            eg[chess.WHITE][kind][square] = eg[chess.BLACK][kind][mirrored] = TUNED_EG[kind - 1][square]\n"
         "    return mg, eg\n\n\n"
         "TABLE_MG, TABLE_EG = _tables_from_tuned()\n")
code = code.replace(marker, block)
code = re.sub(r"^TEMPO = \d+ ", "TEMPO = TUNED_TEMPO_PLACEHOLDER ", code, count=1, flags=re.M)
# TEMPO is defined before the tuned block; set it from the tuned value directly
tempo = re.search(r"TUNED_TEMPO = (-?\d+)", tuned).group(1)
code = code.replace("TEMPO = TUNED_TEMPO_PLACEHOLDER ", f"TEMPO = {tempo} ")
out.write_text(code, encoding="utf-8")
print(f"wrote {out} (tempo {tempo})")
