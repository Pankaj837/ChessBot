"""
ChessBot - our entry for the Chessbot League 2026 (Quant Club, IIT Bombay).

Version: v5-dev  (v1 + M5: null-move pruning, late-move reductions, check extension)

How a move is chosen (big picture):
  1. get_move() starts a stopwatch and computes a hard deadline well inside
     the time limit (the referee also counts time spent outside our function).
  2. A legal fallback move is ready before any thinking starts.
  3. The Searcher looks 1, 2, 3, ... plies ahead (iterative deepening) with a
     negamax alpha-beta search (principal variation search), a transposition
     table, and a capture-only quiescence search at the horizon.
  4. Whatever happens (timeout, bug, unknown rules), we return a move that is
     in board.legal_moves.

Rules are NEVER hard-coded: moves, check and game end all come from the board
object we are given (it may be a rule-variant subclass in the finals).
"""

import gc
import os
import time

import chess

# ----------------------------------------------------------------------------
# CONFIG
# ----------------------------------------------------------------------------
HARD_FRACTION = 0.70        # stop searching at this fraction of time_limit ...
STALL_RESERVE = 0.150       # ... and always keep this many seconds before the referee's kill point
REFEREE_TOLERANCE = 0.05    # (the kill point is time_limit + 50 ms)
BASE_MARGIN = 0.005         # ... minus a fixed safety margin (seconds) ...
PER_PLY_MARGIN = 0.0001     # ... minus this per ply of game history (board rebuild cost)
COLD_START_MARGIN = 0.15    # extra fraction held back on the first move of a process
SOFT_FRACTION = 0.45        # do not START a new depth after this share of the budget
MAX_DEPTH = 64
MAX_PLY = 96                # hard cap on recursion (search + quiescence)
TT_MAX_ENTRIES = 400_000    # ~150 bytes each: keeps the table near 60 MB
GAME_PLY_CAP = 200          # the league declares a draw at 200 plies

# Search refinements (switches make it easy to turn one off if a rule change breaks it)
USE_NULL_MOVE = True        # null-move pruning (standard rules only: unsound in e.g. antichess)
NULL_MIN_DEPTH = 3
USE_LMR = True              # late move reductions
LMR_MIN_DEPTH = 3
LMR_FIRST_MOVE = 3          # moves before this index are never reduced
CHECK_EXTENSION = True

MATE = 30000                # score of "checkmate now"; mate in n plies = MATE - n
MATE_BOUND = MATE - 1000    # scores beyond this are mate scores
INF = 10 ** 6
PIECE_VALUE = (0, 100, 300, 315, 500, 900, 0)   # none, P, N, B, R, Q, K (our own round numbers)

PROMOTION_SQUARES = chess.BB_RANK_1 | chess.BB_RANK_8
PROMOTION_RANKS = chess.BB_RANK_2 | chess.BB_RANK_7   # pawns one step from promoting (either colour)

EXACT, LOWER, UPPER = 0, 1, 2   # transposition-table bound types

TELEMETRY = os.environ.get("CBOT_TELEMETRY") == "1"   # set only by our own test tools

gc.disable()                # no surprise garbage-collection pauses inside a search


class OutOfTime(Exception):
    """Raised deep inside the search when the deadline passes."""


# ----------------------------------------------------------------------------
# SMALL HELPERS
# ----------------------------------------------------------------------------
def position_key(board):
    """Hashable identity of a position, as the board itself defines it (variant state included)."""
    return hash(board._transposition_key())


def pack_move(move):
    """A move as one small int (cheaper to store than a Move object)."""
    if move is None:
        return 0
    return (move.from_square | move.to_square << 6 | (move.promotion or 0) << 12
            | (move.drop or 0) << 15 | 1 << 18)


def unpack_move(code):
    if not code:
        return None
    return chess.Move(code & 63, code >> 6 & 63, code >> 12 & 7 or None, code >> 15 & 7 or None)


def to_table_score(score, ply):
    """Mate scores are stored relative to the node, not the root."""
    if score > MATE_BOUND:
        return score + ply
    if score < -MATE_BOUND:
        return score - ply
    return score


def from_table_score(score, ply):
    if score > MATE_BOUND:
        return score - ply
    if score < -MATE_BOUND:
        return score + ply
    return score


# ----------------------------------------------------------------------------
# EVALUATION  (score from the side-to-move's point of view, in centipawns)
#
# Tapered evaluation: every piece has a middlegame (mg) and an endgame (eg) value,
# made of its material value plus a square bonus. The game phase (how much
# non-pawn material is left) blends the two: phase 24 = all pieces, 0 = bare.
# The square bonuses come from simple formulas of our own (below), not tables
# copied from anywhere; they are later tuned on our own games.
# ----------------------------------------------------------------------------
MATERIAL_MG = (0, 90, 310, 325, 470, 950, 0)     # none, P, N, B, R, Q, K
MATERIAL_EG = (0, 120, 290, 315, 520, 940, 0)
PHASE_WEIGHT = (0, 0, 1, 1, 2, 4, 0)
PHASE_TOTAL = 24
TEMPO = 10                                         # small bonus for having the move


def _centre_distance(square):
    """Manhattan distance from the board centre: 1 (d4/e4/d5/e5) ... 7 (corners)."""
    file, rank = chess.square_file(square), chess.square_rank(square)
    return int(abs(file - 3.5) + abs(rank - 3.5))


def _square_bonus(kind, square):
    """(mg, eg) bonus for a WHITE piece of this kind on this square."""
    file, rank = chess.square_file(square), chess.square_rank(square)
    centre = _centre_distance(square)
    edge_file = file in (0, 7)
    if kind == chess.PAWN:
        push = (0, 0, 2, 6, 14, 28, 50, 0)[rank]
        middle = 8 if file in (3, 4) and rank in (3, 4) else 0
        return push + middle - (4 if edge_file else 0), (0, 0, 6, 14, 28, 50, 85, 0)[rank]
    if kind == chess.KNIGHT:
        return 28 - 9 * centre, 18 - 7 * centre
    if kind == chess.BISHOP:
        return 14 - 4 * centre, 10 - 4 * centre
    if kind == chess.ROOK:
        seventh = 18 if rank == 6 else 0
        return seventh + (4 if file in (2, 3, 4, 5) else 0), seventh // 2
    if kind == chess.QUEEN:
        return 6 - 2 * centre - (8 if rank == 0 else 0) // 2, 14 - 4 * centre
    if kind == chess.KING:
        shelter = -22 * min(rank, 3) + (12 if file in (0, 1, 6, 7) else -6 if file in (3, 4) else 0)
        return shelter, 30 - 9 * centre
    return 0, 0


def _build_tables():
    """MG[colour][kind][square] / EG[...] = material + square bonus (Black mirrored vertically)."""
    mg = [[[0] * 64 for _ in range(7)] for _ in range(2)]
    eg = [[[0] * 64 for _ in range(7)] for _ in range(2)]
    for kind in range(1, 7):
        for square in range(64):
            bonus_mg, bonus_eg = _square_bonus(kind, square)
            mirrored = chess.square_mirror(square)
            mg[chess.WHITE][kind][square] = MATERIAL_MG[kind] + bonus_mg
            eg[chess.WHITE][kind][square] = MATERIAL_EG[kind] + bonus_eg
            mg[chess.BLACK][kind][mirrored] = MATERIAL_MG[kind] + bonus_mg
            eg[chess.BLACK][kind][mirrored] = MATERIAL_EG[kind] + bonus_eg
    return mg, eg


TABLE_MG, TABLE_EG = _build_tables()


def evaluate(board):
    mg = eg = phase = 0
    for colour, sign in ((chess.WHITE, 1), (chess.BLACK, -1)):
        own = board.occupied_co[colour]
        table_mg, table_eg = TABLE_MG[colour], TABLE_EG[colour]
        for kind in (1, 2, 3, 4, 5, 6):
            bits = board.pieces_mask(kind, colour) & own
            if not bits:
                continue
            phase += PHASE_WEIGHT[kind] * bits.bit_count()
            square_mg, square_eg = table_mg[kind], table_eg[kind]
            while bits:
                low = bits & -bits
                square = low.bit_length() - 1
                mg += sign * square_mg[square]
                eg += sign * square_eg[square]
                bits ^= low
    phase = min(phase, PHASE_TOTAL)
    blended = mg * phase + eg * (PHASE_TOTAL - phase)
    # divide rounding toward zero, so White and Black are treated exactly alike
    score = blended // PHASE_TOTAL if blended >= 0 else -(-blended // PHASE_TOTAL)
    return (score if board.turn == chess.WHITE else -score) + TEMPO


def outcome_score(board, ply):
    """Score a finished game (any rule set) for the side to move."""
    result = board.outcome()
    if result is None or result.winner is None:
        return 0
    return MATE - ply if result.winner == board.turn else -(MATE - ply)


# ----------------------------------------------------------------------------
# SEARCH
# ----------------------------------------------------------------------------
class Searcher:
    def __init__(self):
        self.table = {}             # position key -> (depth, score, bound, packed best move)
        self.deadline = 0.0
        self.nodes = 0
        self.strict_rules = False   # True for any non-standard board class
        self.history_keys = []      # positions of the game since the last irreversible move
        self.keys = []              # history_keys + the current search path
        self.killers = [[None, None] for _ in range(MAX_PLY + 2)]   # quiet cutoff moves per ply
        self.history = [0] * (2 * 64 * 64)    # quiet-move success scores: [side][from][to]

    # -- move ordering scores (lower sorts first)
    def capture_order(self, board, move):
        victim = board.piece_type_at(move.to_square) or chess.PAWN   # en passant: pawn
        attacker = board.piece_type_at(move.from_square) or 0
        return -(10 * PIECE_VALUE[victim] - attacker)

    def order_full(self, board, moves, ply):
        """Captures (MVV-LVA) > promotions > the two killer moves > quiet moves by history."""
        first_killer, second_killer = self.killers[ply]
        history = self.history
        side = 4096 if board.turn else 0
        def key(move):
            if board.is_capture(move):
                return self.capture_order(board, move) - 3_000_000
            if move.promotion:
                return -2_000_000 - PIECE_VALUE[move.promotion]
            if move == first_killer:
                return -1_900_000
            if move == second_killer:
                return -1_800_000
            return -history[side + move.from_square * 64 + move.to_square]
        moves.sort(key=key)
        return moves

    def reward_quiet(self, board, move, depth, ply):
        """A quiet move caused a beta cutoff: remember it as a killer and raise its history."""
        killers = self.killers[ply]
        if killers[0] != move:
            killers[1] = killers[0]
            killers[0] = move
        index = (4096 if board.turn else 0) + move.from_square * 64 + move.to_square
        self.history[index] += depth * depth

    # -- move ordering: hash move, then captures (most valuable victim, cheapest attacker)
    def order_moves(self, board, moves, first=None):
        def key(move):
            if move == first:
                return -10 ** 6
            if board.is_capture(move):
                victim = board.piece_type_at(move.to_square) or chess.PAWN   # en passant: pawn
                attacker = board.piece_type_at(move.from_square) or 0
                return -(10 * PIECE_VALUE[victim] - attacker)
            return 0 if move.promotion is None else -PIECE_VALUE[move.promotion]
        moves.sort(key=key)
        return moves

    @staticmethod
    def has_pieces(board):
        """Does the side to move have anything besides pawns and king? (null-move safety)"""
        own = board.occupied_co[board.turn]
        return bool(own & ~board.pawns & ~board.kings)

    def is_drawn(self, board, key):
        """Draw rules checked before the side to move plays (not at the root)."""
        if board.ply() >= GAME_PLY_CAP or board.halfmove_clock >= 100:
            return True
        if board.is_insufficient_material():
            return True
        # a repetition of any position since the last irreversible move: treat as a draw
        reversible = board.halfmove_clock
        return reversible >= 4 and key in self.keys[-reversible:]

    def negamax(self, board, depth, alpha, beta, ply):
        self.nodes += 1
        if time.perf_counter() > self.deadline:
            raise OutOfTime
        if self.strict_rules or board.is_variant_end():
            if board.outcome() is not None:
                return outcome_score(board, ply)
        key = position_key(board)
        if self.is_drawn(board, key):
            return 0
        in_check = board.is_check()
        if in_check and CHECK_EXTENSION:
            depth += 1              # never stop the search while the king is attacked
        if depth <= 0 or ply >= MAX_PLY:
            return self.quiesce(board, alpha, beta, ply)

        hash_move = None
        entry = self.table.get(key)
        if entry is not None:
            hash_move = unpack_move(entry[3])
            if entry[0] >= depth:
                score = from_table_score(entry[1], ply)
                bound = entry[2]
                if bound == EXACT or (bound == LOWER and score >= beta) or (bound == UPPER and score <= alpha):
                    return score

        # Null-move pruning: let the opponent move twice in a row. If our position is STILL
        # at least beta after a reduced search, a real move would be even better, so we cut.
        # Not in check, not with only pawns left (zugzwang risk), and only under standard rules.
        null_window = beta - alpha == 1
        if (USE_NULL_MOVE and null_window and not in_check and depth >= NULL_MIN_DEPTH
                and not self.strict_rules and abs(beta) < MATE_BOUND and self.has_pieces(board)
                and evaluate(board) >= beta):
            reduction = 2 + depth // 4
            self.keys.append(key)
            board.push(chess.Move.null())
            try:
                score = -self.negamax(board, depth - 1 - reduction, -beta, -beta + 1, ply + 1)
            finally:
                board.pop()
                self.keys.pop()
            if score >= beta:
                return beta if score > MATE_BOUND else score

        # Staged move generation: the hash move is tried BEFORE generating the full move list,
        # because it often causes a cutoff on its own (then the expensive generation is skipped).
        # Under non-standard rules we skip this shortcut and only trust the generated list.
        queue = []
        if hash_move is not None and not self.strict_rules and board.is_legal(hash_move):
            queue.append(hash_move)
        else:
            hash_move = None
        generated = False

        alpha_start = alpha
        best, best_move = -INF, None
        self.keys.append(key)
        index = 0
        while True:
            if index == len(queue):
                if generated:
                    break
                generated = True
                moves = list(board.legal_moves)
                if not moves:
                    self.keys.pop()
                    return outcome_score(board, ply)
                if hash_move is not None:
                    moves = [m for m in moves if m != hash_move]
                queue.extend(self.order_full(board, moves, ply))
                if index == len(queue):
                    break
            move = queue[index]
            quiet = move.promotion is None and not board.is_capture(move)
            board.push(move)
            if index == 0:
                score = -self.negamax(board, depth - 1, -beta, -alpha, ply + 1)
            else:
                # Late move reduction: a quiet move far down the ordered list is probably bad;
                # search it one ply shallower first, and fully only if it surprises us.
                reduction = 0
                if (USE_LMR and quiet and depth >= LMR_MIN_DEPTH and index >= LMR_FIRST_MOVE
                        and not in_check and not board.is_check()):
                    reduction = 1 if index < 8 or depth < 5 else 2
                # principal variation search: prove the move is no better with a null window,
                # and re-search with the full window only if that proof fails
                score = -self.negamax(board, depth - 1 - reduction, -alpha - 1, -alpha, ply + 1)
                if reduction and score > alpha:
                    score = -self.negamax(board, depth - 1, -alpha - 1, -alpha, ply + 1)
                if alpha < score < beta:
                    score = -self.negamax(board, depth - 1, -beta, -alpha, ply + 1)
            board.pop()
            index += 1
            if score > best:
                best, best_move = score, move
                if score > alpha:
                    alpha = score
                    if alpha >= beta:
                        if quiet:
                            self.reward_quiet(board, move, depth, ply)
                        break
        self.keys.pop()

        bound = LOWER if best >= beta else (EXACT if best > alpha_start else UPPER)
        self.table[key] = (depth, to_table_score(best, ply), bound, pack_move(best_move))
        return best

    def quiesce(self, board, alpha, beta, ply):
        """Quiescence: at the horizon, keep playing captures (and promotions) until the
        position is quiet, so the evaluation is never taken in the middle of an exchange.
        'Stand pat': the side to move may decline all captures, so the static eval is a
        lower bound. In check there is no standing pat: every evasion is searched."""
        self.nodes += 1
        if time.perf_counter() > self.deadline:
            raise OutOfTime
        if self.strict_rules or board.is_variant_end():
            if board.outcome() is not None:
                return outcome_score(board, ply)
        if board.is_check():
            moves = list(board.legal_moves)
            if not moves:
                return outcome_score(board, ply)
            best = -INF
        else:
            best = evaluate(board)
            if best >= beta or ply >= MAX_PLY:
                return best
            if best > alpha:
                alpha = best
            moves = list(board.generate_legal_captures())
            pawns = board.pieces_mask(chess.PAWN, board.turn)
            if pawns & PROMOTION_RANKS:   # non-capturing promotions are tactical too
                moves += [m for m in board.generate_legal_moves(pawns, PROMOTION_SQUARES)
                          if m.promotion and not board.is_capture(m)]
            if not moves:
                return best
        for move in self.order_moves(board, moves):
            board.push(move)
            score = -self.quiesce(board, -beta, -alpha, ply + 1)
            board.pop()
            if score > best:
                best = score
                if score > alpha:
                    alpha = score
                    if alpha >= beta:
                        break
        return best

    def search_root(self, board, moves, depth, first):
        """One iteration at the root. Returns (best_move, score); raises OutOfTime."""
        alpha, beta = -INF, INF
        best, best_move = -INF, None
        root_key = position_key(board)
        self.keys = self.history_keys + [root_key]
        for index, move in enumerate(self.order_moves(board, moves, first)):
            board.push(move)
            try:
                if index == 0:
                    score = -self.negamax(board, depth - 1, -beta, -alpha, 1)
                else:
                    score = -self.negamax(board, depth - 1, -alpha - 1, -alpha, 1)
                    if score > alpha:
                        score = -self.negamax(board, depth - 1, -beta, -alpha, 1)
            finally:
                board.pop()
            if score > best:
                best, best_move = score, move
                self.partial_best = move        # usable even if this iteration is cut short
                alpha = max(alpha, score)
        self.table[root_key] = (depth, to_table_score(best, 0), EXACT, pack_move(best_move))
        return best_move, best

    def collect_history(self, board):
        """Keys of the game positions since the last irreversible move (for repetition checks)."""
        keys = []
        probe = board.copy()
        for _ in range(min(board.halfmove_clock, len(probe.move_stack))):
            probe.pop()
            keys.append(position_key(probe))
        keys.reverse()
        self.history_keys = keys

    def think(self, board, moves, deadline, soft_deadline):
        self.deadline = deadline
        self.nodes = 0
        self.strict_rules = type(board) is not chess.Board
        if len(self.table) > TT_MAX_ENTRIES:
            self.table.clear()
        self.history = [value >> 2 for value in self.history]   # old knowledge fades
        self.killers = [[None, None] for _ in range(MAX_PLY + 2)]
        self.collect_history(board)
        best_move, depth_done = moves[0], 0
        entry = self.table.get(position_key(board))
        if entry is not None:
            remembered = unpack_move(entry[3])
            if remembered in moves:
                best_move = remembered
        start_len = len(board.move_stack)
        for depth in range(1, MAX_DEPTH + 1):
            if depth > 1 and time.perf_counter() > soft_deadline:
                break
            self.partial_best = None
            try:
                move, score = self.search_root(board, moves, depth, best_move)
            except OutOfTime:
                # a move that beat the previous best (searched first) is trustworthy
                if self.partial_best is not None:
                    best_move = self.partial_best
                break
            finally:
                while len(board.move_stack) > start_len:   # undo anything left on the board
                    board.pop()
            best_move, depth_done = move, depth
            if abs(score) > MATE_BOUND:                   # forced mate found: stop early
                break
        return best_move, depth_done


ENGINE = Searcher()
_moves_played = 0


def get_move(board: chess.Board, time_limit: float) -> chess.Move:
    global _moves_played
    start = time.perf_counter()
    _moves_played += 1
    try:
        legal = list(board.legal_moves)
    except BaseException:
        legal = []
    if not legal:                      # cannot happen in a running game; never crash anyway
        return chess.Move.null()
    choice = legal[0]                  # the fallback, ready before any thinking
    if len(legal) == 1:
        return choice
    try:
        budget = min(time_limit * HARD_FRACTION, time_limit + REFEREE_TOLERANCE - STALL_RESERVE)
        budget -= BASE_MARGIN + PER_PLY_MARGIN * len(board.move_stack)
        if _moves_played == 1:
            budget -= COLD_START_MARGIN * time_limit
        budget = max(budget, 0.25 * time_limit)
        deadline = start + budget
        move, depth = ENGINE.think(board, legal, deadline, start + SOFT_FRACTION * budget)
        ENGINE.last_depth = depth
        if move in legal:
            choice = move
        if TELEMETRY:
            print(f"#T {depth} {ENGINE.nodes} {time.perf_counter() - start:.4f}")
    except BaseException:
        pass
    return choice
