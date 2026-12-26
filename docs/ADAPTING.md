# ADAPTING.md: 24-hour playbook for the finals rule change

When: the rule change is revealed on **13 Dec** to the top 8; adapted bots are resubmitted **once** on the separate finals form within 24 hours. Finals: **1 s/move**, 8 games per pair.
Golden rule: **the current bot already plays legally under any rules python-chess can express** (it only uses board methods, plus "strict mode" for non-standard boards). So *doing nothing is safe*. Every change must beat "doing nothing" in a test, or it doesn't go in.

---

## Hour 0–1: get the rules and check the baseline
```bash
cd starter-kit && git pull            # or copy the organisers' new core/variants.py into starter-kit/core/
cd .. && .venv/Scripts/python.exe -c "import sys; sys.path.insert(0,'starter-kit'); from core import variants; print(variants.available())"
```
1. Read the new class in `starter-kit/core/variants.py`: **which methods does it override?** Write the rule down in one sentence.
   - `generate_legal_moves` / `generate_pseudo_legal_moves` / `generate_castling_moves` → which moves exist
   - `is_variant_end` / `is_variant_win` / `is_variant_loss` / `is_variant_draw` → new ways to win, lose or draw
   - `outcome`, `is_checkmate`, `is_stalemate`, `is_insufficient_material`, `is_fifty_moves`, `is_repetition` → changed end/draw rules
   - `push` / `_push_capture` → moves with side effects (atomic-style)
   - `_transposition_key` → extra state that defines a position
2. Baseline test with the **unchanged** bot (NAME = the new variant name):
```bash
cd starter-kit
../.venv/Scripts/python.exe validate.py --round 3 --variant NAME ../bot
../.venv/Scripts/python.exe play_local.py --me ../bot --vs level2 --variant NAME --time 1.0 --games 6
cd .. && .venv/Scripts/python.exe tools/stress.py bot/bot.py --time 1.0 --batches 10 --variants
```
   (`tools/stress.py --variants` covers every variant in the kit's variants.py, so the new one is included automatically.)

## Hour 1–3: check our shortcuts against the rule
Our bot assumes normal chess in a few places, but **only when `type(board) is chess.Board`**. For any variant class, strict mode turns them off. Check that the remaining logic still makes sense:

| Place in bot.py | Assumption | If the rule breaks it |
|---|---|---|
| `Searcher.is_drawn` | ply cap 200, 50-move, repetition, insufficient material | if draw rules change, call the board's own methods instead (`board.is_fifty_moves()`, `board.is_repetition(2)`) |
| `outcome_score` | game over is scored by `board.outcome()` | correct by construction |
| `quiesce` | "captures" and promotions are the noisy moves | if captures are forced or meaningless, consider quiescence = `generate_legal_moves` filtered differently, or stand pat only |
| `evaluate` | material/PST values of normal chess | add a **variant profile** (below) |
| frontier pruning, delta pruning, hash-move shortcut | off in strict mode already | can be re-enabled per variant after an A/B test |
| `GAME_PLY_CAP` | 200 plies | change if the organisers change it |
| `evaluate` mobility (attack tables) | pieces move as in normal chess | if a rule changes how a piece moves, use `board.attacks_mask(square)` there instead (slower, rule-aware); legality is never affected |

## Hour 3–12: variant evaluation profile (only if it tests better)
Add the smallest possible change in `evaluate()`, keyed on the board class, e.g. `if board.uci_variant == "NAME": ...`. Prepared ideas for likely rule families:

| Rule family (python-chess class) | Eval idea | Search idea |
|---|---|---|
| Three-check (`ThreeCheckBoard`) | big bonus per check already given: `board.remaining_checks` | extend checking moves; king safety matters a lot more |
| King of the Hill (`KingOfTheHillBoard`) | bonus for king closeness to d4/e4/d5/e5 (centre distance), growing in the endgame | `is_variant_end()` already ends the search at a centre arrival |
| Atomic (`AtomicBoard`) | captures next to the enemy king are huge; keep kings apart is irrelevant | quiescence on captures still fits |
| Antichess / giveaway / suicide | **material is bad**: negate the piece values (fewer pieces = better) | captures are forced: legal moves are already filtered by python-chess |
| Crazyhouse (`CrazyhouseBoard`) | pieces in the pocket count as material (`board.pockets[colour].count(kind)`), king safety ×2 | many more moves (drops), so expect shallower depth |
| No castling / different castling | nothing: moves come from the board | — |
| Changed draw rules / ply cap | adjust `is_drawn` / `GAME_PLY_CAP` | — |
| Changed win condition | `outcome()` / `is_variant_end()` already drive the search | maybe an eval bonus toward the new goal |

**Test every change** under the new rules (`--variant NAME`) at 1 s/move:
```bash
cp bot/bot.py versions/finals_cand.py
.venv/Scripts/python.exe tools/match.py versions/finals_cand.py versions/<submitted_version>.py --variant NAME --time 1.0 --games 200 --sprt --workers 5
```
Keep only what passes (or what clearly fixes a bug).

### Ready-made option: eval-based pruning for chess-like rules
`versions/cand_chesslike.py` keeps frontier pruning + quiescence losing-capture/delta pruning ON for chess-like variant classes (it only adds `self.chess_like`, everything else is v8). Measured vs v8: no-castling **+23** @0.25 s (400 games) and **+16** @1 s (200 games), king of the hill +9, three-check **−32**. If the new rule is chess-like (captures and material behave normally, checks are not the goal), port the `chess_like` switch into bot.py and test it under the new rule:
```bash
.venv/Scripts/python.exe tools/match.py versions/finals_cand.py bot/bot.py --variant NAME --time 1.0 --games 200 --sprt
```

## Hour 12–20: hardening (same checklist as the main submission)
```bash
.venv/Scripts/python.exe tools/compliance.py
.venv/Scripts/python.exe tools/stress.py bot/bot.py --time 1.0 --batches 30 --variants
bash tools/build_zip.sh finals --round 3 --variant NAME     # official make_submission + validate at 1 s under the new rules
```
Also run the WSL arena mimic (1 core, 256 MB), from the repo folder (WSL starts in the current folder):
```bash
wsl -d Ubuntu -- bash -c 'systemd-run --user --scope -q -p MemoryMax=256M -p CPUQuota=100% taskset -c 0 $HOME/cbvenv/bin/python tools/stress.py bot/bot.py --time 1.0 --batches 10 --variants --tag finals_wsl'
```

## Hour 20–24: submit
- Rename `results/backup/ChessBot.zip` per the organisers' instructions; record its SHA-256.
- One member uploads it on the **finals form**. The first finals submission counts.
- If anything is doubtful, **don't resubmit**: the original bot plays the finals and is legal under any rules.
