"""
ChessBot - our entry for the Chessbot League 2026 (Quant Club, IIT Bombay).

Version: v1-dev  (M1: quiescence search)

How a move is chosen (big picture):
  1. get_move() starts a stopwatch and computes a hard deadline well inside
     the time limit (the referee also counts time spent outside our function).
  2. A legal fallback move is ready before any thinking starts.
  3. The Searcher looks 1, 2, 3, ... plies ahead (iterative deepening) with
     negamax alpha-beta, until the deadline. Every node checks the clock.
  4. Whatever happens (timeout, bug, unknown rules), we return a move that is
     in board.legal_moves.

Rules are NEVER hard-coded: moves, check, game end all come from the board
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
BASE_MARGIN = 0.005         # ... minus a fixed safety margin (seconds) ...
PER_PLY_MARGIN = 0.0001     # ... minus this per ply of game history (board rebuild cost)
COLD_START_MARGIN = 0.15    # extra fraction held back on the first move of a process
SOFT_FRACTION = 0.45        # do not START a new depth after this share of the budget
MAX_DEPTH = 64
MAX_PLY = 96                # hard cap on recursion (search + quiescence)

MATE = 30000                # score of "checkmate now"; mate in n plies = MATE - n
INF = 10 ** 6
PIECE_VALUE = (0, 100, 300, 315, 500, 900, 0)   # none, P, N, B, R, Q, K (our own round numbers)

PROMOTION_SQUARES = chess.BB_RANK_1 | chess.BB_RANK_8
PROMOTION_RANKS = chess.BB_RANK_2 | chess.BB_RANK_7   # pawns one step from promoting (either colour)

TELEMETRY = os.environ.get("CBOT_TELEMETRY") == "1"   # set only by our own test tools

gc.disable()                # no surprise garbage-collection pauses inside a search


class OutOfTime(Exception):
    """Raised deep inside the search when the deadline passes."""


# ----------------------------------------------------------------------------
# EVALUATION  (score from the side-to-move's point of view, in centipawns)
# ----------------------------------------------------------------------------
def material_balance(board):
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
        self.deadline = 0.0
        self.nodes = 0
        self.strict_rules = False   # True for any non-standard board class
        self.root_ply = 0

    # -- move ordering: captures first, most valuable victim / cheapest attacker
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

    def is_drawn(self, board):
        """Draw rules that apply before the side to move plays."""
        if board.ply() >= 200:                  # the league's ply cap
            return True
        if board.halfmove_clock >= 100 or board.is_insufficient_material():
            return True
        return board.is_repetition(2)

    def negamax(self, board, depth, alpha, beta, ply):
        self.nodes += 1
        if time.perf_counter() > self.deadline:
            raise OutOfTime
        if self.strict_rules or board.is_variant_end():
            if board.outcome() is not None:
                return outcome_score(board, ply)
        if ply > 0 and self.is_drawn(board):
            return 0
        if depth <= 0:
            return self.quiesce(board, alpha, beta, ply)
        moves = list(board.legal_moves)
        if not moves:
            return outcome_score(board, ply)
        best = -INF
        for move in self.order_moves(board, moves):
            board.push(move)
            score = -self.negamax(board, depth - 1, -beta, -alpha, ply + 1)
            board.pop()
            if score > best:
                best = score
                if score > alpha:
                    alpha = score
                    if alpha >= beta:
                        break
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
            best = material_balance(board)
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
        """One full-width iteration. Returns (best_move, score); raises OutOfTime."""
        alpha, best_move, best = -INF, None, -INF
        for move in self.order_moves(board, moves, first):
            board.push(move)
            try:
                score = -self.negamax(board, depth - 1, -INF, -alpha, 1)
            finally:
                board.pop()
            if score > best:
                best, best_move = score, move
                self.partial_best = move        # usable even if this iteration is cut short
                alpha = max(alpha, score)
        return best_move, best

    def think(self, board, moves, deadline, soft_deadline):
        self.deadline = deadline
        self.nodes = 0
        self.strict_rules = type(board) is not chess.Board
        best_move, depth_done = moves[0], 0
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
            if abs(score) >= MATE - MAX_DEPTH:            # forced mate found: stop early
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
        budget = time_limit * HARD_FRACTION - BASE_MARGIN - PER_PLY_MARGIN * len(board.move_stack)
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
