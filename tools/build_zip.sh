#!/usr/bin/env bash
# Build ChessBot.zip from bot/ with the OFFICIAL make_submission.py (which also validates it),
# then store it as results/backup/ChessBot.zip (+ a tagged copy) and print its SHA-256.
# Usage: bash tools/build_zip.sh <tag> [extra validate args, e.g. --round 2]
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TAG="${1:-untagged}"; shift || true
PY="$ROOT/.venv/Scripts/python.exe"; [ -x "$PY" ] || PY="$HOME/cbvenv/bin/python"
mkdir -p "$ROOT/results/backup" && cd "$ROOT/results/backup"
rm -f submission.zip
"$PY" "$ROOT/starter-kit/make_submission.py" "$ROOT/bot" "$@" > "build_$TAG.log" 2>&1 || { tail -30 "build_$TAG.log"; echo "BUILD/VALIDATE FAILED"; exit 1; }
mv -f submission.zip ChessBot.zip
cp -f ChessBot.zip "ChessBot_$TAG.zip"
grep -E "PASSED|FAILED|FAIL |max think" "build_$TAG.log" | sed 's/^ *//'
sha256sum ChessBot.zip | cut -c1-64 | sed "s/^/SHA-256 ($TAG): /"
