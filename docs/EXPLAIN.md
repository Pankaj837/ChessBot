# How ChessBot works (for the team: viva preparation)

This explains every part of `bot/bot.py` in plain language, why it is there, and what test showed it helps.
(This is a living draft, updated as features are accepted. The evidence lives in `results/`.)

---

## 0. The one-paragraph answer
> "Our bot is an alpha-beta search engine. Every move, it searches 1, 2, 3... moves deep (iterative deepening) until a safe deadline, using python-chess for all the rules. At the end of each line it keeps searching captures only (quiescence) so it never evaluates a position in the middle of an exchange. A transposition table remembers positions it has already searched, and good move ordering (hash move, captures by value, killer moves, history) makes alpha-beta cut most of the tree. Near the leaves we prune moves that cannot matter (futility pruning). Positions are scored by a tapered evaluation: material plus piece-square bonuses that we designed from our own formulas, blended between middlegame and endgame. Safety comes first: a hard deadline with a large reserve, a legal fallback move, and try/except around everything, so it can never time out, crash or play an illegal move."

---

## 1. The interface and safety layer: `get_move()` (bottom of the file)
- **Stopwatch first.** `start = time.perf_counter()` is the first line.
- **Legal moves and a fallback.** We list `board.legal_moves` and keep `legal[0]` as the answer *before thinking*. If anything goes wrong later, we still return a legal move. With exactly one legal move we return it immediately.
- **The time budget** (`CONFIG` section at the top):
  - `budget = min(0.70 × time_limit, time_limit + 0.05 − 0.150)`. The referee kills us at time_limit + 50 ms; we always keep **150 ms of reserve** before that point, because we measured rare system stalls of more than 130 ms *outside* our function.
  - minus 5 ms, minus 0.1 ms per move already played. The referee rebuilds the board from the whole move list before calling us, and that time counts against us but happens before our stopwatch starts.
  - minus 15% more on the first move of a game (a fresh process is slower: "cold start").
- **`try/except BaseException`** around the whole search: even an unexpected bug returns the fallback.
- **Final check:** we only return the search's move if it is in the legal list.
- **`gc.disable()`**: Python's garbage collector can pause for tens of milliseconds at random moments; our code creates no reference cycles worth collecting, so we switch it off.

**Viva question:** *"How do you guarantee you never time out?"* The search checks the clock at **every node** (about 0.1 µs per check), raises `OutOfTime` when the deadline passes, and we return the best move found so far. The deadline itself keeps ≥150 ms before the kill point.

## 2. Rules are never hard-coded
- Moves come only from `board.legal_moves` / `board.generate_legal_captures()`; check from `board.is_check()`; game end from `board.outcome()` and `board.is_variant_end()`.
- **Strict-rules mode:** if the board is not a plain `chess.Board` (i.e. a rule variant), every node asks `board.outcome()` whether the game is over, and shortcuts that assume normal chess (hash-move legality shortcut, pruning) are switched off. This is why the bot plays legally under all 8 variants in `validate.py` step 6.
- The position key is `hash(board._transposition_key())`, the board's own definition of "same position", which automatically includes variant state (three-check counters, crazyhouse pockets).

## 3. Search
### 3.1 Iterative deepening (`Searcher.think`)
Search depth 1, then 2, then 3... Each iteration reuses what the previous one learned (best move first, transposition table). When time runs out mid-iteration we keep the best completed answer. If the new iteration already found a move that beats the previous best (the previous best is always searched first), we take it. We don't *start* a new depth after 45% of the budget, since it would almost certainly not finish.

### 3.2 Negamax alpha-beta with PVS (`Searcher.negamax`)
- **Negamax:** "my score = minus the opponent's best score", so one function handles both sides.
- **Alpha-beta:** alpha = the best score we are already guaranteed, beta = the most the opponent will allow. When a move scores ≥ beta the opponent would never allow this line, so we stop (a "cutoff"). With good move ordering this searches roughly the square root of the full tree.
- **PVS (principal variation search):** after the first move, we search the others with a *null window* (alpha, alpha+1), which only asks "is it better than alpha?" (cheap). Only if the answer is yes do we re-search with the full window.

### 3.3 Quiescence search (`Searcher.quiesce`)  [M1: +48 Elo]
At depth 0 we don't evaluate immediately: we keep searching **captures and promotions** until the position is quiet. Without this the bot would think "I just took a queen with my queen, +9!" without seeing the recapture (the *horizon effect*). "Stand pat": the side to move may also decline all captures, so the static evaluation is a lower bound. In check, all evasions are searched.
**Delta pruning** [part of M6]: a capture whose victim value + 150 still cannot reach alpha is skipped.

### 3.4 Transposition table (TT)  [part of v1: +271 Elo together with M3+M4]
A dictionary `position key → (depth, score, bound type, best move)`. If we reach a position already searched at least as deep, we reuse the score (with the bound type: exact, lower bound or upper bound). Even when the depth is too small, its **best move is tried first**. Capped at 400k entries (~60 MB, well under 256 MB); cleared when full. Mate scores are stored relative to the node so they stay correct when reused at another ply.

### 3.5 Move ordering  [M3: killers + history +33 Elo by ablation]
Order: hash move → captures by **MVV-LVA** (most valuable victim, least valuable attacker: P×Q before Q×P) → promotions → two **killer moves** (quiet moves that caused a cutoff at the same ply in a sibling) → other quiet moves by the **history heuristic** (quiet moves that caused cutoffs anywhere get points, depth²).
**Staged generation:** the hash move is tried *before* generating all legal moves (it's checked with `board.is_legal`); if it causes a cutoff, we never pay for full move generation (~135 µs).

### 3.6 Frontier pruning  [M6: +40 Elo]
In null-window nodes near the leaves (not in check):
- **Reverse futility pruning:** if static eval − 90 × depth ≥ beta, we're so far ahead that we return immediately.
- **Futility pruning:** at depth 1–2, if static eval + margin (140/280) ≤ alpha, quiet non-checking moves cannot rescue the position, so they are skipped.

### 3.7 Draws inside the search
A position counts as a draw if the game is at ply 200 (the league's cap), the 50-move counter reached 100, material is insufficient, or the position **already occurred** since the last capture or pawn move (we keep our own list of position keys; a repeat means the opponent can force a draw). Mate scores are `MATE − ply`, so a faster mate scores higher and the bot converts quickly, which matters with the 200-ply cap.

## 4. Evaluation (`evaluate`)
- **Tapered:** every piece has a middlegame and an endgame value; the game phase (knights and bishops count 1, rooks 2, queens 4, so 24 = full board) blends the two.
- **Piece-square bonuses from our own formulas** (`_square_bonus`): knights and bishops like the centre; pawns gain value as they advance (much more in the endgame); rooks like the 7th rank; the king likes shelter (back rank, wing files) in the middlegame and the centre in the endgame. We designed these formulas ourselves; no public table was copied.
- **Integer arithmetic rounding toward zero**, so the eval is exactly colour-symmetric (tested: eval(position) == eval(mirrored position) on 200 random positions).
- *(M7a under test: pawn structure (doubled/isolated/passed), bishop pair, rooks on open files, mop-up for KX-vs-K conversion.)*

## 5. What we tried that did NOT help (honesty matters in a viva)
- **M5: null-move pruning + late-move reductions + check extension: −24 Elo.** At 0.25 s we only reach depth 2–3, where these techniques rarely fire but still cost time. They may help at 1 s (finals); kept as a documented option.
- **A heavy evaluation (mobility + king safety)** was 3× slower than the simple one; it is being tested in cheaper pieces.

## 6. How we tested
- `tools/match.py` uses the **organisers' own referee code** (`starter-kit/core`): a separate process per bot, the real time limit + 50 ms, the 200-ply cap, random Chess960 positions played with both colours.
- **SPRT** (sequential probability ratio test): we keep playing until the data proves "better by ≥ 0" or "not better by 20 Elo" with 95% confidence. We report Elo with a 95% interval computed on game *pairs* (same position, both colours) to cancel position luck.
- `tools/stress.py`: hundreds of odd positions (one legal move, promotions, Chess960 castling, long histories, all variants), also under CPU load and in a Linux/WSL environment with a 256 MB, 1-CPU limit (like the arena's Docker containers).
- `tools/compliance.py` + the kit's `validate.py` before every tagged version; `tools/similarity.py` checks we're not similar to public engines (0.5% vs Sunfish).
