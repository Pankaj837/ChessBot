"""
ChessBot - our entry for the Chessbot League 2026 (Quant Club, IIT Bombay).

Version: v2-dev  (M2: transposition table + PVS + own repetition tracking)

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
# ----------------------------------------------------------------------------
def evaluate(board):
    white, black = board.occupied_co[chess.WHITE], board.occupied_co[chess.BLACK]
    total = 0
    for kind in (chess.PAWN, chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN):
        kind_mask = board.pieces_mask(kind, chess.WHITE) | board.pieces_mask(kind, chess.BLACK)
        total += PIECE_VALUE[kind] * ((kind_mask & white).bit_count() - (kind_mask & black).bit_count())
    return total if board.turn == chess.WHITE else -total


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

        moves = list(board.legal_moves)
        if not moves:
            return outcome_score(board, ply)

        alpha_start = alpha
        best, best_move = -INF, None
        self.keys.append(key)
        for index, move in enumerate(self.order_moves(board, moves, hash_move)):
            board.push(move)
            if index == 0:
                score = -self.negamax(board, depth - 1, -beta, -alpha, ply + 1)
            else:
                # principal variation search: prove the move is no better with a null window,
                # and re-search with the full window only if that proof fails
                score = -self.negamax(board, depth - 1, -alpha - 1, -alpha, ply + 1)
                if alpha < score < beta:
                    score = -self.negamax(board, depth - 1, -beta, -alpha, ply + 1)
            board.pop()
            if score > best:
                best, best_move = score, move
                if score > alpha:
                    alpha = score
                    if alpha >= beta:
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
        if move in legal:
            choice = move
        if TELEMETRY:
            print(f"#T {depth} {ENGINE.nodes} {time.perf_counter() - start:.4f}")
    except BaseException:
        pass
    return choice
