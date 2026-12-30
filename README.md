# ChessBot

![CI](https://github.com/Pankaj837/ChessBot/actions/workflows/ci.yml/badge.svg)
![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![python-chess](https://img.shields.io/badge/python--chess-1.11-black)
![Search](https://img.shields.io/badge/Search-alpha--beta%20%2B%20PVS-6f42c1)
![Testing](https://img.shields.io/badge/Testing-SPRT%20A%2FB-0b7285)
![License](https://img.shields.io/badge/License-MIT-green)

A chess engine in pure Python, built on [python-chess](https://python-chess.readthedocs.io/), that plays under a strict per-move time limit (0.25–1 s) and keeps working when the rules of chess are changed (Chess960, three-check, king of the hill, antichess, crazyhouse and other variants).

> **Note:** This is a personal project. I built it while preparing for the Quant Club (IIT Bombay) *Chessbot League 2026*, but I am no longer taking part in the league, and this repository is **not** a submission to it. It is published as a record of the engine and of the testing process behind it.

## Highlights

- **Search:** iterative-deepening negamax alpha-beta with principal variation search and aspiration windows, a transposition table, quiescence search (with delta pruning and skipping obviously losing captures), hash-move / MVV-LVA / killer / history move ordering, and reverse-futility and futility pruning.
- **Evaluation:** tapered middlegame/endgame score with piece-square bonuses generated from my own formulas, pawn structure, passed-pawn king support, bishop pair, rook files, mobility, and a mop-up term for converting won endings.
- **Never hard-codes the rules:** legal moves, check and game end always come from the board object, so the engine stays legal under rule variants. Small evaluation profiles exist for common variants.
- **Time safety:** a hard deadline well inside the limit, a clock check at every node, a legal fallback move chosen before searching, and the whole search wrapped so it always returns a legal move.
- **Speed without changing play:** on a plain `chess.Board`, v11 uses python-chess's lower-level pieces (lazy legality checks, attack tables for check detection, a packed evaluation). This searches the identical tree about 1.4× faster, verified at fixed depth (same move and same node count) on 400–600 positions per change.

## Strength

Every change was kept only if A/B matches (SPRT, random Chess960 start positions played with both colours, real time limits) showed a gain. Ideas that failed, such as null-move pruning, late-move reductions and Texel-tuned tables, were rejected; their match logs are kept.

Final engine (v11) against the starter kit's strength-limited Stockfish opponents:

| Opponent (0.25 s per move) | Score | 95% interval |
|---|---|---|
| Stockfish limited to 1500, idle laptop | 58.6% (76 games) | 48-69% |
| Stockfish limited to 1500, earlier run | 38.8% (80 games) | 29-49% |
| Stockfish limited to 2100, idle laptop | 11.2% (80 games) | 5-17% |

So the engine is roughly level with Stockfish's 1500 setting, and the result depends on how much processor time it gets:
the earlier run searched about 12% fewer positions per second. The idle run had 80 games, but Stockfish failed to load in
four, which are not counted. These settings are not the same scale as human ratings.

The match logs behind every accepted and rejected idea, with Elo estimates and confidence intervals, are in [`results/`](results/).

## Repository layout

| Path | What it is |
|---|---|
| `bot/bot.py` | The engine (v12). Entry point: `get_move(board, time_limit) -> chess.Move` |
| `bot/README.md` | One-page description of the approach |
| `versions/` | Every tagged version (`v0_safe.py` … `v11.py`), the rule-fix release `v12.py`, and every candidate that was tested (`cand_*.py`) |
| `tools/` | Match runner (`match.py`), statistics (`stats.py`, pentanomial Elo / GSPRT), stress and compliance tests, benchmarks, Texel tuner |
| `results/` | Summaries of every match and benchmark |
| `docs/` | A plain-language explanation of the engine, notes on the specification, and how to adapt the engine |
| `tests/` | Fast `pytest` checks of `get_move` (legal moves in standard chess, Chess960 and every python-chess variant, mate in one, checkmate / stalemate, time limits) |

Git tags `v0-safe`, `v1` … `v11` and `FINAL` mark each accepted version (`release-candidate` marks the release-verified v10 commit that preceded v11).

v12 is v11 with two rule fixes and one time-out fix: a checkmate on ply 200 or on the 100th half-move now scores as a mate, not a draw (from a FEN past move 100 every line used to score 0), and the transposition table is cleared when the rule set changes between calls. If time runs out in an aspiration search that failed low, it now keeps the previous depth's move instead of a move that only had a higher upper bound. Otherwise it searches the same tree as v11 (same move and node count on 330 random positions across all rule sets), so the v11 results above still apply.

### Known issue

Futility pruning skips quiet moves that look hopeless, but the score a node then stores in the transposition table covers only the moves it did search, so a stored upper bound can be too low. The fix is to raise the node's best score to at least the static evaluation plus the margin whenever a move is skipped. In 448 test searches at depth 4 the fix changed the score or the move in 4. It is not applied here, because it would change the search tree and the match results above belong to this exact engine.

## Large files (in the Releases)

Some files are too large for the repository or are build outputs. They are attached to the [**FINAL release**](https://github.com/Pankaj837/ChessBot/releases/tag/FINAL):

- `ChessBot_raw_results.tar.gz`: the raw per-game logs of every match (`results/raw/*.jsonl`)
- `ChessBot_v*.zip`: the packaged bot for each version

## Running it

Requires Python 3.11.

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

Use the engine from Python:

```python
import chess
from bot.bot import get_move

board = chess.Board()
print(get_move(board, 0.5))   # best move found within 0.5 s
```

## Tests

The tests exercise only the engine's public API and need only `requirements.txt` plus `pytest`; the whole suite runs in a few seconds. CI runs them on Python 3.11 together with `ruff check tests tools`.

```powershell
.venv\Scripts\pip install pytest ruff
.venv\Scripts\python -m pytest -q
```

## Research tools

The match runner and test tools use the league's starter kit (its referee and validation code). It is not included here. Clone it into `starter-kit/` first:

```powershell
git clone https://github.com/amritas191106/chessbot-league-starter-kit starter-kit
.venv\Scripts\python tools\match.py versions\v11.py versions\v10.py --games 200 --time 0.25 --sprt
```

Stockfish (used only as a practice opponent) goes in `tools/ext/` and is not included either.

## Credits

- Pankaj Gurjar: author.
- The problem statement PDF ([`chessbot_league_2026_problem_statement.pdf`](chessbot_league_2026_problem_statement.pdf)) belongs to the Chessbot League 2026 organisers (Quant Club, IIT Bombay).

## License

Code and documentation: [MIT](LICENSE). The problem statement PDF is the organisers' and is not covered by this license.
