"""Compliance check for bot.py: the kit's own static scan (identical to the arena's)
plus stricter checks of our own. Prints ONE summary line; exit code 1 on any error.

    .venv/Scripts/python.exe tools/compliance.py [bot/bot.py]
"""
import ast
import re
import sys
import tempfile
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "starter-kit"))
from core import checks, config  # noqa: E402

# Our stricter list: anything an honest bot never needs (some are allowed by the kit, but we avoid them).
EXTRA_BANNED_IMPORTS = {"threading", "multiprocessing", "subprocess", "socket", "pickle", "base64", "zlib",
                        "marshal", "importlib", "ctypes", "signal", "shelve", "json", "io", "pathlib", "shutil",
                        "tempfile", "glob", "urllib", "http", "requests", "asyncio", "concurrent", "codecs", "lzma",
                        "bz2", "gzip", "zipfile", "tarfile", "runpy", "chess.engine", "chess.syzygy", "chess.gaviota",
                        "chess.polyglot"}
EXTRA_BANNED_CALLS = {"open", "exec", "eval", "compile", "__import__", "globals", "locals", "vars", "input",
                      "breakpoint", "getattr", "setattr", "delattr"}
ALLOWED_IMPORTS = {"chess", "time", "gc", "os", "math", "random", "sys"}


def main():
    path = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "bot" / "bot.py").resolve()
    data = path.read_bytes()
    errors, notes = [], []
    with tempfile.TemporaryDirectory() as tmp:          # kit scan wants a folder holding only bot.py
        shutil.copy(path, Path(tmp) / "bot.py")
        k_err, k_warn = checks.scan(tmp)
    errors += [f"kit: {e}" for e in k_err]
    notes += [f"kit-warning: {w}" for w in k_warn]
    tree = ast.parse(data)
    for n in ast.walk(tree):
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""]
            for name in names:
                if name in EXTRA_BANNED_IMPORTS or name.split(".")[0] in EXTRA_BANNED_IMPORTS:
                    errors.append(f"line {n.lineno}: import {name} (our stricter list)")
                elif name.split(".")[0] not in ALLOWED_IMPORTS:
                    notes.append(f"line {n.lineno}: import {name} (not on our short allow-list; check)")
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in EXTRA_BANNED_CALLS:
            errors.append(f"line {n.lineno}: call {n.func.id}()")
        elif isinstance(n, ast.Constant) and isinstance(n.value, (str, bytes)) and len(n.value) > 1000:
            notes.append(f"line {n.lineno}: long literal ({len(n.value)} chars)")
    src = data.decode("utf-8", errors="replace")
    for pat in (r"\bThread\b", r"\bPool\(", r"__\w+__\s*\(", r"\bprint\("):
        for m in re.finditer(pat, src):
            line = src.count("\n", 0, m.start()) + 1
            if pat == r"\bprint\(":
                notes.append(f"line {line}: print() (must be telemetry-gated)")
            elif not re.match(r"__(init|name|main)__", m.group(0).lstrip()):
                notes.append(f"line {line}: suspicious '{m.group(0)}'")
    size = len(data)
    if size > config.MAX_SUBMISSION_BYTES:
        errors.append(f"size {size} > {config.MAX_SUBMISSION_BYTES}")
    status = "PASS" if not errors else "FAIL"
    print(f"compliance {status}: {path.name} {size} bytes ({100 * size / config.MAX_SUBMISSION_BYTES:.0f}% of limit), "
          f"{len(errors)} errors, {len(notes)} notes" + ("".join(f"\n  ERROR {e}" for e in errors))
          + ("".join(f"\n  note  {x}" for x in notes)))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
