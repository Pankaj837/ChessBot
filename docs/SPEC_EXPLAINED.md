# Chessbot League 2026: the specification, explained

Sources, all read in full:
- `chessbot_league_2026_problem_statement .pdf` in our ChessBot folder (note the **space before `.pdf`**). It is byte-identical to `starter-kit/problem_statement.pdf`.
- Every file of the starter kit, commit `ec76d42` (4 Dec 2026).
- The Learning Resources page is a Notion site that needs JavaScript. Our tools could not render it, so open it yourself if you want it: <https://amethyst-dust-e71.notion.site/Chessbot-League-2026-Learning-Resources-42b51d1e193d81aaafc8fa837ea8b0de>. It is beginner material, not rules.

**Authority order:** the PDF first, then the kit code (which *is* the referee), then the kit docstrings and README (some of which are stale, see §9).

---

## 1. The interface: what actually happens on every move

The kit's code shows the real mechanism (`core/bot_runner.py`, `core/worker.py`, `core/referee.py`):

1. **One OS process per bot per game.** `BotProcess.start()` launches `python core/worker.py bot.py`. The worker imports python-chess, loads `core/variants.py`, then imports our `bot.py`. If that does not finish within **5 s** we lose ("failed to load"). The import time is not taken from any move.
2. **The referee keeps the only real board.** On our turn it sends a JSON line: `{start_fen, moves: [every UCI move so far], variant, time_limit}`.
3. **The worker rebuilds the board from scratch every move:** `board = variants.find(variant)(start_fen, chess960=True)`, then one `board.push_uci(m)` per past move. It calls `get_move(board, float(time_limit))`.
4. The worker checks `isinstance(move, chess.Move)`, otherwise "invalid" means a loss. It sends `move.uci()` back. The referee re-parses that and checks `move in board.legal_moves` on its own board, otherwise "illegal move" means a loss.
5. **Any exception escaping `get_move`** (even `KeyboardInterrupt`/`RecursionError`/`MemoryError`, because it catches `BaseException`) means "crash", a loss.

### How time is measured (the most important trap)
- The clock is the **referee's wall clock** (`time.perf_counter()`), started *before* it writes the request into the pipe. The hard kill comes when no answer line arrives within `time_limit + 0.05 s` after the request is flushed. There is no warning: the process is killed and we lose.
- So the counted time = pipe transfer + JSON parse + **board rebuild (grows with game length)** + our `get_move` + `move.uci()` + pipe back + the referee's reader thread.
- Our `time.perf_counter()` at the top of `get_move` **cannot see the rebuild time** that already happened.
- **Measured on this laptop** (`tools/probe_overhead.py`, a bot that returns instantly):

  | history length | median overhead | worst seen |
  |---|---|---|
  | 0–49 plies | 2.0 ms | 10.1 ms |
  | 50–99 plies | 5.7 ms | 27.7 ms |
  | 100–149 plies | 6.7 ms | 13.1 ms |
  | 150–199 plies | 8.8 ms | 15.8 ms |

  The arena "laptop" may be 1.5–2× slower than ours (an Intel 12th-gen). Its overhead could plausibly be 20–50 ms with spikes. **The 50 ms tolerance is roughly eaten by overhead, so our own stop time must sit well inside `time_limit`.** The kit FAQ itself says "stop at about 70 to 80%".
- Other hidden time sinks: Python **garbage-collection pauses** (a big dict transposition table full of tuples can trigger a multi-10-ms gen-2 collection at a random moment), clearing a big table, and the **first move** in a fresh process (cold caches).

### What `board` is
- A python-chess board object **of the variant's class** (plain `chess.Board` now, a subclass in the finals), with `chess960=True` and the full `move_stack`. So `board.is_repetition()` and `board.ply()` see the real game history.
- It is a new object every move, so we cannot keep state *in* the board. Global state (a transposition table) persists across moves of one game and must be keyed by a **position hash**, never by object identity.
- In Chess960 mode, castling is encoded as "king takes own rook" (e.g. `e1h1`). We never construct moves by hand: we only return moves from `board.legal_moves`, so this is automatically right.

---

## 2. Rules of the board, rule by rule

| Rule | What it means in practice |
|---|---|
| Python 3.11 | We built `.venv` with Python **3.11.16**. No 3.12+ syntax or stdlib features. |
| Libraries: stdlib, chess 1.11.2, numpy 2.4 | `.venv` has exactly chess 1.11.2 and numpy 2.4.4 (the kit's pin). |
| 1 CPU core | No parallel search. Threads and processes are banned anyway. |
| 256 MB RAM | python + chess + numpy alone is about 40 MB (kit comment). The TT must be **capped**. A Python dict entry with a tuple value costs about 150–250 bytes, so 1M entries is about 200 MB: far too much. The kit does **not** enforce memory on Windows; the arena's method is unknown (see questions). |
| 0.25 / 0.5 / 1 s per move, +50 ms | Per move, no clock, no increment: nothing to save up, every move gets the same budget. Read `time_limit` from the argument, never hard-code it. |
| Import ≤ 5 s, not counted | We may precompute tables at import time (e.g. Zobrist keys, PST arrays) freely, within reason. |
| One file `bot.py` ≤ 100 KB + README.md | Everything (search, eval, tables) lives in one file. Code + comments must fit 100 KB (102,400 bytes). |
| Instant loss list | illegal/non-Move, timeout, crash, load failure, memory: **all equally fatal**. One timeout costs the full game. |
| Draws | stalemate, threefold repetition, 50-move, insufficient material, 200 plies. |

### How the referee adjudicates the end (`core/referee.py: game_over`)
Before every move, in this order:
1. `board.outcome()` (without claims): checkmate, stalemate, insufficient material, **75-move rule, fivefold repetition**, variant win/loss/draw.
2. `board.is_fifty_moves()`: 100 half-moves without capture or pawn move is an **automatic** draw (nobody "claims").
3. `board.is_repetition(3)`: the position has **actually occurred 3 times**, an automatic draw.
4. `board.ply() >= 200`: a draw.

Consequences:
- A checkmate delivered on ply 200 still counts (the outcome is checked first).
- Ply counting starts at 0 from the Chess960 start, so we get **at most 100 moves per side**. Black's 100th move is ply 199.
- Repetition is only a draw after the *third* occurrence. In search we should still score the *second* occurrence as a draw (standard practice, and it is what an opponent can force).

---

## 3. Fair play: what the automatic code check (`core/checks.py`) really does

It parses `bot.py` with `ast` (static only, nothing runs). **Errors (disqualify):**
- `bot.py` over 102,400 bytes, or not valid Python.
- Importing any of: `subprocess, multiprocessing, threading, _thread, concurrent, asyncio, socket, ssl, http, urllib, ftplib, smtplib, telnetlib, xmlrpc, ctypes, importlib, pty, signal, webbrowser, builtins, pickle, marshal, shelve, copyreg, dbm, sqlite3, base64, binascii, codecs, zlib, gzip, bz2, lzma, zipfile, tarfile, zipimport, runpy, code, codeop`, or `chess.engine`, or any non-stdlib package other than `chess`/`numpy`. Relative imports are also errors.
- Calling `exec, eval, compile, __import__, globals(), vars(), locals()` (unless we define a function with that name ourselves), `os.system/popen/fork/exec*/spawn*/kill`, `getattr/setattr` on banned modules, `sys.modules`.
- Using the names `__builtins__, __import__, __loader__, __spec__, __doc__, __subclasses__, __globals__, __code__, __closure__` (as names or attributes).

**Warnings (a human looks):** string/bytes literals over 2,000 characters ("packed data?"), extra files.

Practical rules for us:
- `signal` is banned, so there is no alarm-based timeout. We must **poll the clock inside the search**.
- `gc` (garbage collector control), `time`, `random`, `math`, `array`, `os` (harmless parts) are *not* banned. `chess.polyglot` is explicitly allowed (its Zobrist hash).
- Embed tables as **lists of numbers in code**, never as long strings.
- Never write `__doc__`, `globals()`, etc. Test-only code under `if __name__ == "__main__":` only gives a warning, but we will keep all tools out of `bot.py` entirely.
- **Dolos similarity check:** compares structure (token sequences) against other teams and public engines (Sunfish, etc.). Our code must be written from scratch in our own structure. No copying PeSTO tables either; we tune our own.
- Banned by rule but not detectable statically: opening books, tablebases, pretrained networks, external files. We won't use any.

---

## 4. Variants and the finals (`core/variants.py`)

- Every board is built with `variants.find(name)`. Now available: `standard, 3check, antichess, atomic, crazyhouse, giveaway, kingofthehill, suicide, example-nocastling`. Horde and Racing Kings are excluded (fixed setups).
- A custom rule is a `chess.Board` subclass overriding methods, e.g. `generate_castling_moves` returning nothing. **The finals rule will very likely be such a subclass.**
- What that implies for our design:
  - Use only the board's **own methods** (`legal_moves`, `push`, `pop`, `is_check`, `outcome`, `is_game_over`, `is_variant_end`...). **Never** create a fresh `chess.Board(...)` or call `chess.Board.method(board)`, which would silently use standard rules. Copy with `board.copy()` if ever needed (it keeps the class).
  - Never assume a king exists (atomic and antichess can remove it), that check matters (antichess has no check), or that captures are optional (antichess forces them).
  - Detect terminal positions via `outcome()` / `is_variant_end()` and not only "no legal moves = mate or stalemate". In antichess, having no moves *wins*.
  - Hashing must include variant state (crazyhouse pockets, 3check counters) or be keyed on the board's own transposition key.
- `validate.py` step 6 already plays our bot vs a random mover for 30 plies in every variant (a warning only). We want that to pass cleanly as proof of rule-agnosticism.
- Finalists receive a new `variants.py` and test with `make_submission.py --round 3 --variant NAME`. Only the first finals submission counts.

---

## 5. Hidden implications and traps (the checklist)

1. **Time budget ≠ `time_limit`.** Overhead outside `get_move` grows with history and machine speed. Plan: target a soft stop at about 50–60% and a hard abort at about 75–80% of `time_limit`, minus a history-length allowance (tuned in Phase 1/2 with measurements, and tested with an artificially slowed CPU).
2. **Clock polling granularity.** Python is slow: one node is about 50–150 µs. Check the clock every N nodes so an overrun is at most a millisecond or two.
3. **GC pauses.** Disable automatic GC during search (`gc.disable()`), or freeze old objects, and/or keep the TT in compact structures. To be measured.
4. **Board rebuilt each move:** TT keyed by hash, survives between moves. "Fresh process per game" means no learning across games.
5. **Never crash:** wrap the whole search in `try/except BaseException` with a precomputed fallback legal move. Guard recursion depth. Keep memory bounded.
6. **First move of the game** is in a cold process, so take a little extra margin there. Validate's edge-case tests are all "first moves".
7. **200-ply draw:** a won position is worth nothing if we don't mate by ply 199/200. Search and eval must (a) score positions at ply ≥ 200 as draws, and (b) push to convert (prefer faster mates, pawn advances, trades when ahead) and avoid drifting.
8. **50-move rule is automatic:** when winning, make progress. When losing, the rule is our friend.
9. **Repetitions:** the opponent can force a draw by repetition. Avoid repeating when ahead; seek it when behind.
10. **Tiebreaks reward strength against the strongest:** see §6.
11. **"Never hard-code rules"** is a direct warning about the finals: design for generic boards from day one.
12. **One-shot submission:** a validated backup zip must exist from day one, and the final upload must be the exact file we validated (record its SHA-256).
13. **Python 3.11 only:** test everything in `.venv`, never with the system Python 3.14.
14. **Machine speed unknown:** our laptop is fast. Engine strength must degrade gracefully (iterative deepening) and safety margins must hold at 2× slower.
15. **Printing** goes to stderr and costs time: no prints in the final bot's hot path.
16. **Similarity check** applies to *all* public engines: originality matters for structure, not just names.

---

## 6. Scoring strategy, round by round

### Round 1 (Qualifier, 0.25 s/move)
- 24 games: 4 vs each house level 2–7 (2 positions × both colours). A win vs level *L* is worth *L* − 1 points (level 2 = 1, ..., level 7 = 6), and a draw is half. Maximum 4 × 21 = **84**.
- The points are heavily back-loaded: levels 5–7 hold 60 of the 84 points. **One draw against level 7 (3 pts) equals three wins against level 2.** Ties break on points vs the strongest levels first.
- Known yardsticks: level 2 = 2-ply material alpha-beta (we must beat it 4/4). Level 3 "beats Stockfish skill 0 and is about even with Stockfish ~1500 Elo" (kit README). Levels 4–7 are stronger and unknown.
- Strategy: maximize raw strength at **0.25 s**. That is the time control with the least depth, where **raw speed (nodes per second) and tactical safety (quiescence)** matter most. Draws vs strong levels are valuable, so **no artificial contempt** against them. We can't detect the opponent, so a small or zero contempt is the robust choice.
- Qualification is top 16 of an unknown number of teams. Beating levels 2–4 consistently plus scoring against 5–7 is likely enough; to be safe, aim much higher.

### Round 2 (League, 0.5 s/move)
- 16 teams, round robin, 4 games per pair = 60 games. Win 1, draw ½. Tiebreak: Sonneborn-Berger (points scored against strong teams count more), then head-to-head. Top 8 advance.
- Every team plays the same positions, so results are comparable and colour-balanced.
- Strategy: other student bots are probably similar Python alpha-beta engines; the edge comes from **speed + eval quality + no blunders + converting wins before ply 200**. Opponents that time out or crash gift points; we must never be that bot.

### Round 3 (Finals, 1 s/move, new rules)
- 8 teams, 8 games per pair = 56 games, under a surprise rule. 24 hours to adapt and one resubmission (on a separate form). Not resubmitting means the original bot plays.
- Strategy: a bot that is **correct under any rule set** out of the box (so even with zero changes it never crashes or plays illegally), plus a prepared playbook (`docs/ADAPTING.md`) with variant-specific eval tweaks and test commands ready to run.

---

## 7. What `validate.py` / `make_submission.py` check (identical to the arena)

`make_submission.py [folder]` zips **only** `bot.py` + `README.md` from the folder into `./submission.zip` (in the *current directory*), then runs `validate.py` on that zip:
1. **Structure:** finds `bot.py` exactly as the arena does (lenient zip layout), ≤ 100 KB, and README present (a warning if missing).
2. **Code scan:** the `checks.py` rules above.
3. **Loading:** imports within 5 s and defines `get_move`.
4. **Edge cases:** single positions (only one legal move, promotion, en passant, Chess960 castling, mate-in-one for Black) at the round's time limit, each in a fresh process.
5. **Full games:** 2 games vs house level 1, both colours. It *warns* if our slowest move exceeds 85% of the limit.
6. **Rules:** 30-ply games vs random under every variant (a warning only).
7. **Memory:** measured only on Linux/macOS. On Windows this is just a warning, so we must measure memory ourselves.

`--round 2/3` and `--variant NAME` change the time limit and rules.

---

## 8. Questions to ask the organisers (WhatsApp draft)

> Hi! Team ChessBot here, a few clarifications please:
> 1. **Arena hardware:** which CPU (model/GHz) runs the games, and are several games run in parallel on the same machine at once? (We're sizing our time safety margin.)
> 2. **Timing:** is the arena timer exactly as in `core/bot_runner.py`, i.e. it includes the worker rebuilding the board from the move list? Is the 50 ms tolerance the same in all rounds?
> 3. **Memory limit:** how is the 256 MB enforced: resident memory (RSS) or virtual address space (e.g. RLIMIT_AS)? Does it include the ~40 MB of python + chess + numpy?
> 4. **Round 1 scoring:** the PDF says 4 games each vs levels 2–7 with a win worth 1–6 points (level 2 = 1 pt). The docstrings in `house_bots/level1.py`/`level2.py` say "2 games against this level" and "2 points per win" for level 2. We assume the PDF is correct; can you confirm?
> 5. **Finals time control:** `core/variants.py` mentions `--time 2.0` for finals testing, but the PDF says 1 s. We assume 1 s; correct?
> 6. Is the stdlib `gc` module (to control garbage collection) allowed? It isn't in the banned list.
> 7. Is there any size threshold for "very long embedded data" beyond the 2,000-character literal warning, e.g. for numeric piece-square tables written as Python lists?
> 8. Will the finals rule change always be a `chess.Board` subclass in `core/variants.py` (as the example), so bots receive a board of that class?

(Questions 4 and 5 are about stale-looking text. Ask them, but we'll plan on the PDF's version regardless.)

---

## 9. Conflicts and stale text found

The prompt's Part A matches the PDF; I found **no conflict between them**. Inside the kit, some docstrings are stale. The PDF wins in each case:

| Where | Says | PDF / referee says |
|---|---|---|
| `house_bots/level1.py` docstring | "In Round 1, every bot plays 2 games against this level (1 point per win)" | Round 1 is levels **2–7** only, 4 games each |
| `house_bots/level2.py` docstring | "2 games ... (2 points per win)", "Levels 3 (Rook) and 4 (Queen)" | 4 games; level 2 win = **1 point**; levels go up to 7 |
| `core/variants.py` docstring | test finals with `--time 2.0` | finals are **1 s/move** (commit `2e200b7` shortened the time controls) |
| README | "Submissions close: 11 December 2026, end of day" | **23:59 IST**, same thing |

---

## 10. Our environment (verified)

- Workspace: `C:\Users\panka\Desktop\ChessBot`. System Python is 3.14 (no python-chess), so we created **`.venv` with Python 3.11.16 + chess 1.11.2 + numpy 2.4.4** via `uv`. **Always run tools with `.venv\Scripts\python.exe`.**
- Machine: Intel 12th-gen (Alder Lake, family 6 model 151), 12 logical CPUs. That lets us run many test games in parallel, but each test bot is single-threaded, and timing will be verified with single games too.
- Kit sanity check: `greedy` vs `level2` → level2 won 2/2, so the referee works under our venv.

---

## 11. Organiser clarifications (WhatsApp screenshots, 6 Dec)
| Topic | What was said | Impact on us |
|---|---|---|
| **Arena environment** (an organiser's answer) | "Each bot runs in its own **Linux Docker container** (Python 3.11) with a **1 CPU quota, 256 MB RAM**, and no threads or multiprocessing. We run a few games in parallel, but **never more than half the machine's CPU threads**." | Memory is a **container (cgroup) limit**: the *whole* worker process counts (python + chess + numpy ≈ 40 MB + our tables), and going over means the OOM killer, i.e. a crash and a loss. It counts resident memory, not virtual address space. The CPU quota is harmless for a single-threaded bot. Parallel games mean the all-core clock speed (lower than single-core turbo). Docker pipes may add overhead, so keep the margin. Answers our questions 1 (partly), 2 and 3. |
| Round 1 limit | Q: "0.25 s or 0.3 s?" (a validate run showed "no move within 0.30s"). A: "**.25s**". | Confirms: budget = 0.25 s; the kill happens at 0.30 s (0.25 + 50 ms tolerance). Another team's bot **timed out in validate's edge-case tests** (fresh process, first move) while normal games took 0.287 s: exactly the cold-start trap in §5.6. |
| Own move generator? | A participant asked whether a custom board/move generator is allowed if the final move is verified. **No answer visible.** | Doesn't change our plan: D4 rejects it anyway (non-negotiable: "never hard-code rules"). |
| More submissions for rounds 2–3? | Asked, **no answer visible**. | PDF: one submission; finalists only resubmit once for the finals. |
| Strength level (pinned message in General) | An organiser pinned: "2400 to easily reachable hai" (in an Elo-vs-Stockfish discussion), and suggested running Stockfish at different levels offline to measure strength. | The **field may be strong**, and the organisers *endorse* Stockfish as a practice yardstick (supports PC4). Treat the higher house levels as serious opponents. |
| Deadline | "11th December, EOD" | Same as the PDF (23:59 IST). |

### Remaining open questions (updated draft)
> 1. Which CPU model / generation does the arena machine have?
> 2. Does the 256 MB container limit include the Python interpreter, chess and numpy (~40 MB), i.e. is it the container's total memory?
> 3. The PDF says Round 1 level 2 wins are worth 1 point (levels 2–7, 4 games each), but `house_bots/level2.py` says "2 points per win". Is the PDF correct?
> 4. Is the finals time control 1 s/move (the `variants.py` docstring mentions `--time 2.0`)?
