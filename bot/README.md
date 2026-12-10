# Team name: ChessBot

**Member:** Pankaj Gurjar (24B0328), a one-person team

## Our approach
**Search.** Iterative-deepening negamax alpha-beta with principal variation search and aspiration windows, using only python-chess for the rules. It is backed by:
- a transposition table: a dictionary keyed by the board's own position key, capped in size;
- a quiescence search on captures and promotions, which skips captures that obviously lose material and uses delta pruning;
- move ordering: hash move first (tried before full move generation), then captures by MVV-LVA, killer moves and the history heuristic;
- reverse-futility and futility pruning near the leaves;
- repetition, 50-move and 200-ply awareness, with mate scores preferring faster wins.
- speed work that keeps the search tree identical: a packed evaluation, legality tested only for moves actually tried (python-chess's own test), and check detection from python-chess's attack tables. These are used on a normal chess.Board only; any other board class uses board.legal_moves as it is.

**Evaluation.** A tapered (middlegame/endgame) score:
- material plus piece-square bonuses generated from our own formulas (centralisation, pawn advancement, king shelter in the middlegame, king activity in the endgame);
- pawn structure (doubled, isolated and passed pawns, cached), king support of passed pawns in the endgame, bishop pair and rooks on open files;
- mobility of knights, bishops, rooks and queens;
- a mop-up term to convert won endings before the 200-ply limit.

**Time and safety.** The deadline is min(80% of the limit, limit + 50 ms − 150 ms), with extra margin for the length of the move history and for the first move. The clock is checked at every node. A legal fallback move is chosen before searching, and the whole search is inside try/except, so it always returns a legal move.

**Rule changes.** Every rule comes from the board object: legal moves, check, and game end via `outcome()` and `is_variant_end()`. For variant boards, shortcuts that assume normal chess are switched off, and small evaluation profiles exist for common variants (three-check, king of the hill, antichess, crazyhouse).

**Testing.** Every feature was kept only if A/B matches using the kit's own referee (SPRT, random Chess960 positions played with both colours, real time limits) showed a gain. Ideas that failed these tests, such as null-move pruning, late-move reductions and Texel-tuned tables, were left out.

## AI tools used
Claude (Anthropic) helped with design discussion, code drafting and the test tools (match runner, statistics, stress tests). Every design decision was tested and documented, and the member can explain every part of the bot.
