# How ChessBot works (for the team: viva preparation)

This explains every part of `bot/bot.py` in plain language, why it is there, and what test showed it helps.
(This is a living draft, updated as features are accepted. The evidence lives in `results/`.)

---

## 0. The one-paragraph answer
> "Our bot is an alpha-beta search engine. Every move, it searches 1, 2, 3... moves deep (iterative deepening) until a safe deadline, using python-chess for all the rules. At the end of each line it keeps searching captures only (quiescence) so it never evaluates a position in the middle of an exchange. A transposition table remembers positions it has already searched, and good move ordering (hash move, captures by value, killer moves, history) makes alpha-beta cut most of the tree. Near the leaves we prune moves that cannot matter (futility pruning), and in quiescence we skip captures that obviously lose material. Positions are scored by a tapered evaluation: material plus piece-square bonuses from our own formulas, pawn structure, bishop pair, rook files, mobility and a mop-up term, blended between middlegame and endgame. Safety comes first: a hard deadline with a large reserve, a legal fallback move, and try/except around everything, so it is built never to time out, crash or play an illegal move."

---

## 1. The interface and safety layer: `get_move()` (bottom of the file)
- **Stopwatch first.** `start = time.perf_counter()` is the first line.
- **Legal moves and a fallback.** We list `board.legal_moves` and keep `legal[0]` as the answer *before thinking*. If anything goes wrong later, we still return a legal move. With exactly one legal move we return it immediately.
- **The time budget** (`CONFIG` section at the top):
  - `budget = min(0.80 × time_limit, time_limit + 0.05 − 0.150)`. The referee kills us at time_limit + 50 ms; we always keep **150 ms of reserve** before that point, because we measured rare system stalls of more than 130 ms *outside* our function.
  - minus 5 ms, minus 0.1 ms per move already played. The referee rebuilds the board from the whole move list before calling us, and that time counts against us but happens before our stopwatch starts.
  - minus 15% more on the first move of a game (a fresh process is slower: "cold start").
- **`try/except BaseException`** around the whole search: even an unexpected bug returns the fallback.
- **Final check:** we only return the search's move if it is in the legal list.
- **`gc.disable()`**: Python's garbage collector can pause for tens of milliseconds at random moments; our code creates no reference cycles worth collecting, so we switch it off.

**Viva question:** *"How do you guarantee you never time out?"* The search checks the clock at **every node** (about 0.1 µs per check), raises `OutOfTime` when the deadline passes, and we return the best move found so far. The deadline itself keeps ≥150 ms before the kill point. This is a large margin, not a hard guarantee: in the A/B match logs, run five games at a time, v11 still lost 11 of 4,089 games on time when the machine was busy.

## 2. Rules are never hard-coded
- Moves come only from `board.legal_moves` / `board.generate_legal_captures()`; check from `board.is_check()`; game end from `board.outcome()` and `board.is_variant_end()`.
- **Strict-rules mode:** if the board is not a plain `chess.Board` (i.e. a rule variant), every node asks the board whether the game is over (section 4.2 says how), and shortcuts that assume normal chess (hash-move legality shortcut, pruning) are switched off. This is why the bot plays legally under all 8 variants in `validate.py` step 6.
- The position key is `hash(board._transposition_key())`, the board's own definition of "same position", which automatically includes variant state (three-check counters, crazyhouse pockets).

## 3. Search
### 3.1 Iterative deepening (`Searcher.think`)
Search depth 1, then 2, then 3... Each iteration reuses what the previous one learned (best move first, transposition table). When time runs out mid-iteration we keep the best completed answer. If the new iteration already found a move that beats the previous best (the previous best is always searched first), we take it. We don't *start* a new depth after 45% of the budget, since it would almost certainly not finish.

### 3.1b Aspiration windows (`Searcher.think`)  [v9: +33 Elo]
From depth 3 on, we guess that the new score will be close to the previous iteration's and search the root with a narrow window (previous score ± 45). Narrow windows cut more. If the true score falls outside the window (fail-low or fail-high), we re-search with the full window. The root's TT entry is then stored as a bound, not an exact score.

### 3.2 Negamax alpha-beta with PVS (`Searcher.negamax`)
- **Negamax:** "my score = minus the opponent's best score", so one function handles both sides.
- **Alpha-beta:** alpha = the best score we are already guaranteed, beta = the most the opponent will allow. When a move scores ≥ beta the opponent would never allow this line, so we stop (a "cutoff"). With good move ordering this searches roughly the square root of the full tree.
- **PVS (principal variation search):** after the first move, we search the others with a *null window* (alpha, alpha+1), which only asks "is it better than alpha?" (cheap). Only if the answer is yes do we re-search with the full window.

### 3.3 Quiescence search (`Searcher.quiesce`)  [M1: +48 Elo]
At depth 0 we don't evaluate immediately: we keep searching **captures and promotions** until the position is quiet. Without this the bot would think "I just took a queen with my queen, +9!" without seeing the recapture (the *horizon effect*). "Stand pat": the side to move may also decline all captures, so the static evaluation is a lower bound. In check, all evasions are searched.
**Delta pruning** [part of M6]: a capture whose victim value + 150 still cannot reach alpha is skipped.
**Losing-capture pruning** [v4: +93 Elo, the biggest single gain after quiescence itself]: in quiescence we skip a capture where the moving piece is worth more than the victim *and* the target square is attacked by the opponent (e.g. queen takes a defended knight). It is a cheap stand-in for a full static exchange evaluation (SEE). Quiescence is where most of our nodes are, so pruning bad captures there buys real depth (2.7 -> 2.9 plies in matches).

### 3.4 Transposition table (TT)  [part of v1: +271 Elo together with M3+M4]
A dictionary `position key → (depth, score, bound type, best move)`. If we reach a position already searched at least as deep, we reuse the score (with the bound type: exact, lower bound or upper bound). Even when the depth is too small, its **best move is tried first**. Capped at 400k entries (~60 MB, well under 256 MB); cleared when full. Mate scores are stored relative to the node so they stay correct when reused at another ply.

### 3.5 Move ordering  [M3: killers + history +33 Elo by ablation]
Order: hash move → captures by **MVV-LVA** (most valuable victim, least valuable attacker: P×Q before Q×P) → promotions → two **killer moves** (quiet moves that caused a cutoff at the same ply in a sibling) → other quiet moves by the **history heuristic** (quiet moves that caused cutoffs anywhere get points, depth²).
**Staged generation:** the hash move is tried *before* generating all legal moves (it's checked with `board.is_legal`); if it causes a cutoff, we never pay for full move generation (~135 µs).

### 3.6 Frontier pruning  [M6: +40 Elo]
In null-window nodes near the leaves (not in check):
- **Reverse futility pruning:** if static eval − 70 × depth ≥ beta, we're so far ahead that we return immediately.
- **Futility pruning:** at depth 1–2, if static eval + margin (110/220) ≤ alpha, quiet non-checking moves cannot rescue the position, so they are skipped.
- The margins were tuned by A/B tests: looser (120; 180/360) −46, our first values (90; 140/280) −40, even tighter (55; 85/170) −23 vs the final ones.

### 3.7 Draws inside the search
A position counts as a draw if the game is at ply 200 (the league's cap; ignored if the game started past it) or the 50-move counter reached 100 and the side to move is not checkmated (the referee checks mate first), if material is insufficient, or the position **already occurred** since the last capture or pawn move (we keep our own list of position keys; a repeat means the opponent can force a draw). Mate scores are `MATE − ply`, so a faster mate scores higher and the bot converts quickly, which matters with the 200-ply cap.

## 4. Evaluation (`evaluate`)
- **Tapered:** every piece has a middlegame and an endgame value; the game phase (knights and bishops count 1, rooks 2, queens 4, so 24 = full board) blends the two.
- **Piece-square bonuses from our own formulas** (`_square_bonus`): knights and bishops like the centre; pawns gain value as they advance (much more in the endgame); rooks like the 7th rank; the king likes shelter (back rank, wing files) in the middlegame and the centre in the endgame. We designed these formulas ourselves; no public table was copied.
- **Integer arithmetic rounding toward zero**, so the eval is exactly colour-symmetric (tested: eval(position) == eval(mirrored position) on 200 random positions).
- **Pawn structure** [v3: +25 Elo together with the next three]: doubled and isolated pawns are penalised; passed pawns (no enemy pawn in front on the same or neighbouring files) get a bonus growing with their rank, much bigger in the endgame. Cached by the two pawn bitboards, since pawn structures repeat a lot during a search.
- **Bishop pair** bonus; **rooks** on open (no pawns) or half-open (no own pawns) files.
- **Mop-up**: with a big material lead, few pieces left and no enemy pawns, a bonus for pushing the losing king to the edge and bringing our king closer, so the bot actually mates before ply 200.
- **King support of passed pawns** [v10: +19 Elo over all games, +13 in fresh games, where the interval includes zero]: in the endgame, for each passed pawn, a bonus that grows with the pawn's rank when the enemy king is far from the square in front of it (it can't stop the pawn) and our own king is close (it escorts the pawn).
- **Mobility** [v5: +30 Elo]: for each knight, bishop, rook and queen, the number of squares it attacks that aren't occupied by our own pieces (`board.attacks_mask`), minus a typical count so material stays calibrated.

### 4.1 Variant profiles (finals readiness)
When the board is a rule variant, `variant_eval` adjusts the score toward that variant's goal: antichess/giveaway/suicide: fewer own pieces = better; three-check: a bonus for checks already given (`board.remaining_checks`); king of the hill: the king's closeness to the centre; crazyhouse: pieces in hand count as material (`board.pockets`). Measured vs the plain eval under each variant: +70, +215, 100% and +156 Elo. Unknown variants use the normal evaluation.

### 4.2 Fast game-end detection for variants
For variant boards we call `board.is_variant_end()` at every node (< 1 µs) and `board.outcome()` only when no legal move is left, unless the variant class redefines `outcome()` itself, in which case we ask `outcome()` at every node. This is equivalent for every python-chess variant and about 40% faster (+66 to +122 Elo under variants).

## 5. What we tried that did NOT help
| Idea | Result | Why we think it failed |
|---|---|---|
| Null-move pruning + late-move reductions + check extension | −24 Elo @0.25 s | depth 2–3 is too shallow for them; the check extension grows the tree |
| Null-move pruning alone | −9 Elo @0.5 s | same: still only depth ~4 |
| Texel-tuned piece-square tables (2,000 self-play games) | −72 Elo | too few positions (142k for 768 numbers), noisy shallow games; the hold-out improvement was tiny |
| Starting a new depth later (soft limit 62% instead of 45%) | −1 Elo | an unfinished extra depth rarely changes the move |
| Late-move pruning (skip late quiet moves at depth ≤ 2) | −21 Elo | blind pruning hid good moves |
| Losing captures ordered after killers in the main search | +5 Elo over 1,200 games | no measurable effect |
| Evaluation cache | no speed gain | too few repeated evaluations |
| Pawn shield / king on open file | +10 on v4, +1 on v7 (1,000 games) | no measurable effect |
| Check extension | −3 Elo | grows shallow trees |
| Late-move reductions alone at 0.5 s | +12 over 1,600 games | not provable; left out |
| Mobility weights ×1.5 / ×0.6 | −45 / −24 | current weights are a local optimum |
| Passed-pawn bonus ×1.3 | −5 | — |
| Counter-move heuristic | −6 | — |
| Endgame draw-scaling | −35 | — |
| Razoring | −7 | — |
| TT probe inside quiescence | −2 | — |
| History penalty for failed quiet moves | −24 | — |
| Aspiration width ±25 / ±70 (vs ±45) | +1 / −17 | ±45 kept |
| Root moves ordered by previous scores | +38 first, then +8 / −7 on fresh positions | failed confirmation |
| Tempo 20 (vs 10) | +3 | — |
| Internal iterative reduction | −15 | — |
| King danger (attacks on the king zone) | −7 Elo | the cost wasn't repaid at our depth |

## 6. Strength progression (A/B tests vs the previous version, 0.25 s/move)
| Version | Added | Gain |
|---|---|---|
| v0-safe | alpha-beta, material, safety layer | baseline (8.8% vs Stockfish-1320) |
| M1 | quiescence | +48 |
| v1 | TT, PVS, killers/history, tapered PST eval | +271 vs M1 |
| v2 | futility / reverse futility / delta pruning | +40 |
| v3 | pawn structure, bishop pair, rook files, mop-up | +25 |
| v4 | quiescence losing-capture pruning (+ variant profiles) | +93 |
| v5 | mobility | +30 |
| v6 | 80% time fraction (only changes 0.5 s / 1 s) | +45 @0.5 s |
| v7 | same evaluation, computed 18% faster (direct attack-table lookups) | identical play, +7% nodes/s |
| v8 | tighter futility margins (reverse futility 70/ply; futility 110/220) | +40, confirmed +29 @0.25 s; neutral @0.5 s |
| v9 | aspiration windows at the root (±45 cp, full re-search on failure) | **+33 [+15, +50]** (1,131 games), +32 @0.5 s |
| v10 | king support of passed pawns in the endgame | **+19 [+4, +33]** (1,600 games, including the 1,000 that selected the change, so optimistic); fresh games only: +13 [−11, +36] @0.25 s (600), +10 [−18, +37] @0.5 s (400) |
| **v11** | same search tree, ~1.4x faster: packed eval, lazy legality, check test without playing the move, quiescence loop | **+73 [+48, +99]** (600, fresh) @0.25 s, **+43 [+13, +73]** @0.5 s; v11 itself +69 [+37, +103] (348) |
| **v10 absolute** | | **51% vs kit stockfish1500, 10.6% vs stockfish2100 (80 games each; v8: 62.5% / 8.3% in 60 games); 100% vs house level 2** |
| **v5 absolute** | | **74% vs Stockfish-1320, 56% vs Stockfish-1500** (60 games each) |

## 7. How we tested
- `tools/match.py` uses the **organisers' own referee code** (`starter-kit/core`): a separate process per bot, the real time limit + 50 ms, the 200-ply cap, random Chess960 positions played with both colours.
- **SPRT** (sequential probability ratio test): we keep playing until the data proves "better by ≥ 0" or "not better by 20 Elo" with 95% confidence. We report Elo with a 95% interval computed on game *pairs* (same position, both colours) to cancel position luck.
- `tools/stress.py`: hundreds of odd positions (one legal move, promotions, Chess960 castling, long histories, all variants), also under CPU load and in a Linux/WSL environment with a 256 MB, 1-CPU limit (like the arena's Docker containers).
- `tools/compliance.py` + the kit's `validate.py` before every tagged version; `tools/similarity.py` checks we're not similar to public engines (0.5% vs Sunfish).
