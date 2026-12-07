"""Code-similarity self-check in the spirit of Dolos (k-gram fingerprints with winnowing).

Python source -> token stream with identifiers/literals normalised (so renaming
variables does NOT hide copying) -> hashes of every k consecutive tokens ->
winnowing keeps the minimum hash of each window -> fingerprint set.
Similarity(A, B) = |FP(A) & FP(B)| / min(|FP(A)|, |FP(B)|).

    .venv/Scripts/python.exe tools/similarity.py bot/bot.py [refs...]
Default references: tools/ref/*.py (public engines), the kit's example/house bots.
Calibration lines (self, a renamed copy) show what "copied" looks like.
"""
import hashlib
import io
import keyword
import sys
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
K, W = 12, 8


def tokens(src):
    out = []
    for t in tokenize.generate_tokens(io.StringIO(src).readline):
        if t.type in (tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT,
                      tokenize.DEDENT, tokenize.ENCODING, tokenize.ENDMARKER):
            continue
        if t.type == tokenize.NAME:
            out.append(t.string if keyword.iskeyword(t.string) else "ID")
        elif t.type == tokenize.NUMBER:
            out.append("NUM")
        elif t.type == tokenize.STRING:
            out.append("STR")
        else:
            out.append(t.string)
    return out


def fingerprints(src):
    toks = tokens(src)
    # stable hash (Python's built-in str hash is randomised per process)
    hs = [int.from_bytes(hashlib.blake2b(" ".join(toks[i:i + K]).encode(), digest_size=8).digest(), "big")
          for i in range(max(0, len(toks) - K + 1))]
    fp = set()
    for i in range(max(1, len(hs) - W + 1)):
        win = hs[i:i + W]
        if win:
            fp.add(min(win))
    return fp


def sim(a, b):
    return len(a & b) / max(1, min(len(a), len(b)))


def main():
    target = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "bot" / "bot.py")
    refs = [Path(p).resolve() for p in sys.argv[2:]] or (sorted((ROOT / "tools" / "ref").glob("*.py"))
                                              + [ROOT / "starter-kit" / "house_bots" / "level2.py",
                                                 ROOT / "starter-kit" / "examples" / "greedy_bot.py",
                                                 ROOT / "starter-kit" / "my_bot" / "bot.py"])
    src = target.read_text(encoding="utf-8")
    fa = fingerprints(src)
    renamed = src.replace("board", "brd").replace("move", "mv").replace("score", "val")
    rows = [("calibration: self", 1.0 if fa else 0.0), ("calibration: renamed copy", sim(fa, fingerprints(renamed)))]
    for r in refs:
        if r.exists():
            rows.append((r.relative_to(ROOT).as_posix(), sim(fa, fingerprints(r.read_text(encoding="utf-8", errors="replace")))))
    worst = max((v for n, v in rows if not n.startswith("calibration")), default=0)
    print(f"similarity {target.name}: max vs references {100 * worst:.1f}% (copy ~100%) | "
          + " | ".join(f"{n} {100 * v:.1f}%" for n, v in rows))


if __name__ == "__main__":
    main()
