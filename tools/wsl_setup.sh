#!/usr/bin/env bash
# One-time: arena-matched Python in WSL Ubuntu (Linux arena mimic). Run: wsl -d Ubuntu -- bash tools/wsl_setup.sh
set -e
if [ ! -x "$HOME/.local/bin/uv" ]; then curl -LsSf https://astral.sh/uv/install.sh | sh >/dev/null 2>&1; fi
export PATH="$HOME/.local/bin:$PATH"
[ -x "$HOME/cbvenv/bin/python" ] || uv venv --python 3.11 "$HOME/cbvenv" >/dev/null 2>&1
uv pip install --python "$HOME/cbvenv/bin/python" chess==1.11.2 numpy==2.4.4 2>&1 | tail -1
"$HOME/cbvenv/bin/python" -c "import sys,chess,numpy;print('WSL venv:',sys.version.split()[0],chess.__version__,numpy.__version__)"
