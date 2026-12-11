"""
ChessBot - our entry for the Chessbot League 2026 (Quant Club, IIT Bombay).
Author: Pankaj Gurjar (24B0328). Version: v11.

How a move is chosen (big picture):
  1. get_move() starts a stopwatch, keeps a legal fallback move ready, and sets a
     hard deadline well inside the time limit (the referee also counts time spent
     outside our function, so we always keep >= 150 ms in reserve).
  2. Searcher.think() runs iterative deepening (depth 1, 2, 3, ...) until the
     deadline, with aspiration windows around the previous score from depth 3 on.
  3. Searcher.negamax() is an alpha-beta search (principal variation search) with
     a transposition table, hash move first, MVV-LVA captures, killer moves and
     the history heuristic, plus reverse-futility and futility pruning near the
     leaves. Repetitions, the 50-move rule and the league's 200-ply cap are draws.
  4. Searcher.quiesce() keeps searching captures/promotions at the horizon, with
     delta pruning and skipping obviously losing captures.
  5. evaluate() is a tapered middlegame/endgame score: material + our own
     piece-square formulas, pawn structure, king support of passed pawns, bishop pair,
     rook files, mobility and a mop-up term (variant profiles adjust it under changed rules).
  6. Whatever happens (timeout, bug, unknown rules), the answer is a move from
     board.legal_moves.

Rules are NEVER hard-coded: moves, check and game end all come from the board
object we are given (it may be a rule-variant subclass in the finals).
Speed: python is slow, so on a plain chess.Board the search uses python-chess's
lower-level pieces directly (pseudo-legal moves checked with its own _is_safe test
only when a move is actually tried, its attack tables for "is this a check?").
These shortcuts search exactly the same tree, only faster, and they are switched
off for any other board class, where board.legal_moves etc. are used as they are.
"""

import gc
import os
import time

import chess

# ----------------------------------------------------------------------------
# CONFIG
# ----------------------------------------------------------------------------
# Time budget = min(HARD_FRACTION * time_limit, time_limit + REFEREE_TOLERANCE - STALL_RESERVE)
#               - BASE_MARGIN - PER_PLY_MARGIN * (plies played) [- COLD_START_MARGIN * time_limit on move 1]
HARD_FRACTION = 0.80        # use at most this fraction of time_limit
REFEREE_TOLERANCE = 0.05    # the referee kills a bot at time_limit + 50 ms ...
STALL_RESERVE = 0.150       # ... we always stop at least this long before that point
BASE_MARGIN = 0.005         # fixed safety margin (seconds)
PER_PLY_MARGIN = 0.0001     # per ply of game history: the referee rebuilds the board from all moves
COLD_START_MARGIN = 0.15    # extra share held back on the first move of a fresh process
SOFT_FRACTION = 0.45        # do not START a new depth after this share of the budget
MAX_DEPTH = 64
MAX_PLY = 96                # hard cap on recursion (search + quiescence)
TT_MAX_ENTRIES = 400_000    # ~150 bytes each: keeps the table near 60 MB
GAME_PLY_CAP = 200          # the league declares a draw at 200 plies

# Frontier pruning (shallow depths: where our search spends most of its time)
NULL_MIN_DEPTH = 3          # null-move pruning from this remaining depth
RFP_MAX_DEPTH = 3           # reverse futility: static eval far above beta -> cut
RFP_MARGIN = 70             # ... per ply of remaining depth
FUTILITY_MARGIN = (0, 110, 220)   # by depth: quiet moves that cannot lift eval to alpha are skipped
ASPIRATION = 45             # root aspiration half-width (centipawns)
DELTA_MARGIN = 150          # quiescence: a capture must be able to reach alpha with this slack

MATE = 30000                # score of "checkmate now"; mate in n plies = MATE - n
MATE_BOUND = MATE - 1000    # scores beyond this are mate scores
INF = 10 ** 6
PIECE_VALUE = (0, 100, 300, 315, 500, 900, 0)   # none, P, N, B, R, Q, K (our own round numbers)

BB_SQUARES = chess.BB_SQUARES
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

# --- extra evaluation terms (mg, eg) ------------------------------------------
BISHOP_PAIR = (28, 48)
DOUBLED_PAWN = (-8, -18)            # per extra pawn on a file
ISOLATED_PAWN = (-10, -12)          # no friendly pawn on a neighbouring file
PASSED_PAWN_MG = (0, 2, 6, 12, 24, 42, 70, 0)       # by rank, from the pawn's own side
PASSED_PAWN_EG = (0, 8, 14, 26, 46, 78, 120, 0)
ROOK_OPEN_FILE = (22, 10)
ROOK_HALF_OPEN_FILE = (10, 6)
# mobility: (mg weight, eg weight, typical number of reachable squares, subtracted to keep material calibrated)
MOBILITY = (None, None, (4, 4, 4), (4, 5, 6), (2, 4, 6), (1, 2, 12), None)
KING_PASSER_ENEMY = 4       # endgame: per rank of the passer x enemy king distance to its front square
KING_PASSER_OWN = 2         # ... minus our own king's distance
MOPUP_EDGE = 10                     # winning side: push the lone king to the edge ...
MOPUP_CLOSE = 4                     # ... and bring our own king close

FILE_MASKS = [chess.BB_FILES[f] for f in range(8)]
NEIGHBOUR_FILES = [(FILE_MASKS[f - 1] if f > 0 else 0) | (FILE_MASKS[f + 1] if f < 7 else 0) for f in range(8)]


def _front_spans():
    """PASSED_SPAN[colour][sq]: squares in front of a pawn on its own and neighbouring files."""
    spans = [[0] * 64 for _ in range(2)]
    for sq in range(64):
        f, r = chess.square_file(sq), chess.square_rank(sq)
        files = FILE_MASKS[f] | NEIGHBOUR_FILES[f]
        ahead_white = sum(chess.BB_RANKS[x] for x in range(r + 1, 8))
        ahead_black = sum(chess.BB_RANKS[x] for x in range(0, r))
        spans[chess.WHITE][sq] = files & ahead_white
        spans[chess.BLACK][sq] = files & ahead_black
    return spans


PASSED_SPAN = _front_spans()
PAWN_CACHE = {}                     # (white pawns, black pawns) -> (mg, eg) pawn-structure score
PAWN_CACHE_MAX = 60_000


def pawn_structure(white_pawns, black_pawns):
    """Pawn square bonuses plus doubled, isolated and passed pawns, White minus Black, packed
    as one int; also the passed pawns of each side. Cached by the two pawn bitboards."""
    key = (white_pawns, black_pawns)
    cached = PAWN_CACHE.get(key)
    if cached is not None:
        return cached
    mg = eg = 0
    passers = [0, 0]
    for colour, sign, own, enemy in ((chess.WHITE, 1, white_pawns, black_pawns),
                                     (chess.BLACK, -1, black_pawns, white_pawns)):
        for f in range(8):
            count = (own & FILE_MASKS[f]).bit_count()
            if count > 1:
                mg += sign * DOUBLED_PAWN[0] * (count - 1)
                eg += sign * DOUBLED_PAWN[1] * (count - 1)
            if count and not own & NEIGHBOUR_FILES[f]:
                mg += sign * ISOLATED_PAWN[0] * count
                eg += sign * ISOLATED_PAWN[1] * count
        bits = own
        while bits:
            low = bits & -bits
            sq = low.bit_length() - 1
            bits ^= low
            if not enemy & PASSED_SPAN[colour][sq]:
                passers[colour] |= low
                rank = chess.square_rank(sq) if colour == chess.WHITE else 7 - chess.square_rank(sq)
                mg += sign * PASSED_PAWN_MG[rank]
                eg += sign * PASSED_PAWN_EG[rank]
    # the pawns' material + square bonuses, packed (see PACK below)
    squares = 0
    for colour, bits in ((chess.WHITE, white_pawns), (chess.BLACK, black_pawns)):
        pst = PST_PACKED[colour][chess.PAWN]
        while bits:
            low = bits & -bits
            squares += pst[low.bit_length() - 1]
            bits ^= low
    if len(PAWN_CACHE) > PAWN_CACHE_MAX:
        PAWN_CACHE.clear()
    PAWN_CACHE[key] = (mg * PACK + eg + squares, passers[chess.WHITE], passers[chess.BLACK])
    return PAWN_CACHE[key]


# Attack lookups straight from python-chess's precomputed tables (same result as
# board.attacks_mask(square) once the piece type is known, without the method call).
KNIGHT_ATTACKS = chess.BB_KNIGHT_ATTACKS
PAWN_ATTACKS = chess.BB_PAWN_ATTACKS
DIAG_ATTACKS, DIAG_MASKS = chess.BB_DIAG_ATTACKS, chess.BB_DIAG_MASKS
RANK_ATTACKS, RANK_MASKS = chess.BB_RANK_ATTACKS, chess.BB_RANK_MASKS
FILE_ATTACKS, FILE_MASKS_SLIDE = chess.BB_FILE_ATTACKS, chess.BB_FILE_MASKS


# --- packed evaluation: each (mg, eg) pair is one int, mg * PACK + eg, so one addition does both.
PACK = 1 << 20


def _packed_tables():
    """PST_PACKED[colour][kind][square]: signed (White +, Black -) packed material + square bonus."""
    out = [[None] * 7 for _ in range(2)]
    for colour, sign in ((chess.WHITE, 1), (chess.BLACK, -1)):
        for kind in range(1, 7):
            out[colour][kind] = [sign * (TABLE_MG[colour][kind][sq] * PACK + TABLE_EG[colour][kind][sq])
                                 for sq in range(64)]
    return out


PST_PACKED = _packed_tables()
SQUARE_DISTANCE = [[chess.square_distance(a, b) for b in range(64)] for a in range(64)]
MOB_PACKED = [m and m[0] * PACK + m[1] for m in MOBILITY]
BISHOP_PAIR_PACKED = BISHOP_PAIR[0] * PACK + BISHOP_PAIR[1]
ROOK_OPEN_PACKED = ROOK_OPEN_FILE[0] * PACK + ROOK_OPEN_FILE[1]
ROOK_HALF_PACKED = ROOK_HALF_OPEN_FILE[0] * PACK + ROOK_HALF_OPEN_FILE[1]


def evaluate(board):
    occupied = board.occupied
    pawns, knights, bishops, rooks, queens, kings = (board.pawns, board.knights, board.bishops,
                                                     board.rooks, board.queens, board.kings)
    white, black = board.occupied_co[chess.WHITE], board.occupied_co[chess.BLACK]
    white_pawns, black_pawns = pawns & white, pawns & black
    phase = (knights | bishops).bit_count() + 2 * rooks.bit_count() + 4 * queens.bit_count()
    total = 0                                  # packed (mg, eg), White minus Black
    non_pawn = [0, 0]                          # non-pawn material per colour (for mop-up)
    for colour, sign, own, own_pawns in ((chess.WHITE, 1, white, white_pawns),
                                         (chess.BLACK, -1, black, black_pawns)):
        not_own = ~own
        table = PST_PACKED[colour]
        # king: square table only (pawns come from the pawn cache below)
        bits = kings & own
        pst = table[6]
        while bits:
            low = bits & -bits
            total += pst[low.bit_length() - 1]
            bits ^= low
        # knights
        bits = knights & own
        if bits:
            count = bits.bit_count()
            non_pawn[colour] += MATERIAL_EG[2] * count
            pst, reach = table[2], -MOBILITY[2][2] * count
            while bits:
                low = bits & -bits
                square = low.bit_length() - 1
                bits ^= low
                total += pst[square]
                reach += (KNIGHT_ATTACKS[square] & not_own).bit_count()
            total += sign * MOB_PACKED[2] * reach
        # bishops
        bits = bishops & own
        if bits:
            count = bits.bit_count()
            non_pawn[colour] += MATERIAL_EG[3] * count
            if count >= 2:
                total += sign * BISHOP_PAIR_PACKED
            pst, reach = table[3], -MOBILITY[3][2] * count
            while bits:
                low = bits & -bits
                square = low.bit_length() - 1
                bits ^= low
                total += pst[square]
                reach += (DIAG_ATTACKS[square][DIAG_MASKS[square] & occupied] & not_own).bit_count()
            total += sign * MOB_PACKED[3] * reach
        # rooks
        bits = rooks & own
        if bits:
            count = bits.bit_count()
            non_pawn[colour] += MATERIAL_EG[4] * count
            pst, reach = table[4], -MOBILITY[4][2] * count
            while bits:
                low = bits & -bits
                square = low.bit_length() - 1
                bits ^= low
                total += pst[square]
                reach += ((RANK_ATTACKS[square][RANK_MASKS[square] & occupied]
                           | FILE_ATTACKS[square][FILE_MASKS_SLIDE[square] & occupied]) & not_own).bit_count()
                file_mask = FILE_MASKS[square & 7]
                if not pawns & file_mask:
                    total += sign * ROOK_OPEN_PACKED
                elif not own_pawns & file_mask:
                    total += sign * ROOK_HALF_PACKED
            total += sign * MOB_PACKED[4] * reach
        # queens
        bits = queens & own
        if bits:
            count = bits.bit_count()
            non_pawn[colour] += MATERIAL_EG[5] * count
            pst, reach = table[5], -MOBILITY[5][2] * count
            while bits:
                low = bits & -bits
                square = low.bit_length() - 1
                bits ^= low
                total += pst[square]
                reach += ((DIAG_ATTACKS[square][DIAG_MASKS[square] & occupied]
                           | RANK_ATTACKS[square][RANK_MASKS[square] & occupied]
                           | FILE_ATTACKS[square][FILE_MASKS_SLIDE[square] & occupied]) & not_own).bit_count()
            total += sign * MOB_PACKED[5] * reach
    pawn_total, white_passers, black_passers = pawn_structure(white_pawns, black_pawns)
    total += pawn_total
    eg = 0                                     # extra endgame-only terms
    # Endgame king activity around passed pawns: our king should escort them, theirs should block.
    if (white_passers or black_passers) and kings:
        for colour, sign, passers_bb in ((chess.WHITE, 1, white_passers), (chess.BLACK, -1, black_passers)):
            own_king = kings & board.occupied_co[colour]
            enemy_king = kings & board.occupied_co[not colour]
            if not passers_bb or not own_king or not enemy_king:
                continue
            own_sq, enemy_sq = own_king.bit_length() - 1, enemy_king.bit_length() - 1
            step = 8 if colour == chess.WHITE else -8
            while passers_bb:
                low = passers_bb & -passers_bb
                sq = low.bit_length() - 1
                passers_bb ^= low
                front = sq + step                       # the square the pawn advances to
                if 0 <= front < 64:
                    rank = sq >> 3 if colour == chess.WHITE else 7 - (sq >> 3)
                    eg += sign * rank * (KING_PASSER_ENEMY * SQUARE_DISTANCE[enemy_sq][front]
                                         - KING_PASSER_OWN * SQUARE_DISTANCE[own_sq][front])
    phase = min(phase, PHASE_TOTAL)
    # mop-up: a big material lead with few pieces left -> drive the losing king to the edge
    if phase <= 8 and kings:
        lead = non_pawn[chess.WHITE] - non_pawn[chess.BLACK]
        if abs(lead) >= 400:
            winner = chess.WHITE if lead > 0 else chess.BLACK
            win_king = board.king(winner)
            lose_king = board.king(not winner)
            if win_king is not None and lose_king is not None and not pawns & board.occupied_co[not winner]:
                bonus = MOPUP_EDGE * _centre_distance(lose_king) + MOPUP_CLOSE * (7 - chess.square_distance(win_king, lose_king))
                eg += bonus if winner == chess.WHITE else -bonus
    # unpack: the low part is eg (signed), the rest is mg
    eg_part = ((total + PACK // 2) & (PACK - 1)) - PACK // 2
    mg = (total - eg_part) // PACK
    eg += eg_part
    blended = mg * phase + eg * (PHASE_TOTAL - phase)
    # divide rounding toward zero, so White and Black are treated exactly alike
    score = blended // PHASE_TOTAL if blended >= 0 else -(-blended // PHASE_TOTAL)
    score = (score if board.turn == chess.WHITE else -score) + TEMPO
    if ACTIVE_VARIANT is not None:
        return variant_eval(board, score)
    return score


# ----------------------------------------------------------------------------
# VARIANT PROFILES (finals readiness). Used only when the board is a rule variant.
# Each adjusts the standard evaluation toward that variant's goal. Unknown variants
# keep the standard evaluation, which is still legal and sensible.
# ----------------------------------------------------------------------------
ACTIVE_VARIANT = None           # set by get_move(): None for standard chess
LOSING_VARIANTS = ("antichess", "giveaway", "suicide")
CHECK_BONUS = (0, 0, 180, 420)  # three-check: by checks already given (index = 3 - remaining)
HILL_BONUS = 22                 # king of the hill: per step closer to the centre
POCKET_SHARE = 0.85             # crazyhouse: a piece in hand is worth most of its board value


def variant_eval(board, standard):
    """Side-to-move score under the active variant (standard = the normal evaluation)."""
    us, them = board.turn, not board.turn
    if ACTIVE_VARIANT in LOSING_VARIANTS:
        # giving pieces away is the goal: fewer own pieces = better
        mine, theirs = board.occupied_co[us].bit_count(), board.occupied_co[them].bit_count()
        return 90 * (theirs - mine) + TEMPO
    if ACTIVE_VARIANT == "3check":
        given_us = 3 - board.remaining_checks[us]
        given_them = 3 - board.remaining_checks[them]
        return standard + CHECK_BONUS[min(given_us, 3)] - CHECK_BONUS[min(given_them, 3)]
    if ACTIVE_VARIANT == "kingofthehill":
        bonus = 0
        for colour, sign in ((us, 1), (them, -1)):
            king = board.king(colour)
            if king is not None:
                bonus += sign * HILL_BONUS * (7 - _centre_distance(king))
        return standard + bonus
    if ACTIVE_VARIANT == "crazyhouse":
        pockets = board.pockets             # crazyhouse boards carry the captured pieces in hand
        if pockets:
            hand = 0
            for kind in (chess.PAWN, chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN):
                hand += MATERIAL_MG[kind] * (pockets[us].count(kind) - pockets[them].count(kind))
            return standard + int(POCKET_SHARE * hand)
    return standard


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
        self.paranoid = False       # True if the board class redefines outcome(): ask it at every node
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
        killer_to = {k.to_square for k in (first_killer, second_killer) if k is not None}
        history = self.history
        side = 4096 if board.turn else 0
        if self.strict_rules:
            is_capture = board.is_capture
        else:
            # standard board: a capture lands on an enemy piece, or is en passant
            them, ep = board.occupied_co[not board.turn], board.ep_square
            def is_capture(move):
                to = move.to_square
                return bool(BB_SQUARES[to] & them) or (to == ep and board.is_en_passant(move))
        piece_type_at = board.piece_type_at
        def key(move):
            if is_capture(move):
                victim = piece_type_at(move.to_square) or chess.PAWN   # en passant: pawn
                attacker = piece_type_at(move.from_square) or 0
                return -(10 * PIECE_VALUE[victim] - attacker) - 3_000_000
            if move.promotion:
                return -2_000_000 - PIECE_VALUE[move.promotion]
            if move.to_square in killer_to:
                if move == first_killer:
                    return -1_900_000
                if move == second_killer:
                    return -1_800_000
            return -history[side + move.from_square * 64 + move.to_square]
        moves.sort(key=key)
        return moves

    def quiet_gives_check(self, board, move):
        """Standard board only: does this quiet move (no capture, no promotion) give check?
        The same answer as push + is_check + pop, worked out from python-chess's own attack
        tables without playing the move (castling, which is rare, is simply played)."""
        us = board.turn
        enemy_king = board.kings & board.occupied_co[not us]
        if not enemy_king:
            return False
        from_square, to = move.from_square, move.to_square
        kind = board.piece_type_at(from_square)
        if kind == chess.KING and board.is_castling(move):
            board.push(move)
            check = board.is_check()
            board.pop()
            return check
        target = enemy_king.bit_length() - 1
        from_bb = BB_SQUARES[from_square]
        occupied = (board.occupied & ~from_bb) | BB_SQUARES[to]
        # discovered check: another of our pieces now sees the king through the vacated square
        if board.attackers_mask(us, target, occupied) & ~from_bb:
            return True
        # direct check by the moved piece from its new square
        if kind == chess.KNIGHT:
            return bool(KNIGHT_ATTACKS[to] & enemy_king)
        if kind == chess.PAWN:
            return bool(PAWN_ATTACKS[us][to] & enemy_king)
        if kind == chess.KING:
            return False
        attacks = 0
        if kind != chess.ROOK:
            attacks = DIAG_ATTACKS[to][DIAG_MASKS[to] & occupied]
        if kind != chess.BISHOP:
            attacks |= (RANK_ATTACKS[to][RANK_MASKS[to] & occupied]
                        | FILE_ATTACKS[to][FILE_MASKS_SLIDE[to] & occupied])
        return bool(attacks & enemy_king)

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
        if self.paranoid or board.is_variant_end():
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

        king = -1                       # our king's square (standard boards only)
        if self.strict_rules:
            in_check = board.is_check()
        else:
            # the same test as board.is_check(), with fewer calls: is our king attacked?
            king_mask = board.kings & board.occupied_co[board.turn]
            if king_mask:
                king = king_mask.bit_length() - 1
                in_check = bool(board.attackers_mask(not board.turn, king))
            else:
                in_check = False

        # Frontier pruning, only in null-window (non-PV) nodes, not in check, standard rules.
        futile = False
        if (beta - alpha == 1 and not in_check and depth <= RFP_MAX_DEPTH and not self.strict_rules
                and abs(beta) < MATE_BOUND):
            static = evaluate(board)
            # reverse futility: even after giving away a margin per ply we are above beta
            if static - RFP_MARGIN * depth >= beta:
                return static
            # futility: quiet moves cannot lift a hopeless static eval up to alpha
            futile = depth < len(FUTILITY_MARGIN) and static + FUTILITY_MARGIN[depth] <= alpha

        # Null-move pruning: let the opponent move twice. If a reduced search still says we
        # are >= beta, a real move would be even better: cut. Not in check, not with only
        # pawns left (zugzwang danger), standard rules only, null-window nodes only.
        if (beta - alpha == 1 and not in_check and depth >= NULL_MIN_DEPTH and not self.strict_rules
                and abs(beta) < MATE_BOUND
                and board.occupied_co[board.turn] & ~board.pawns & ~board.kings
                and evaluate(board) >= beta):
            self.keys.append(key)
            board.push(chess.Move.null())
            try:
                score = -self.negamax(board, depth - 1 - (2 if depth < 6 else 3), -beta, -beta + 1, ply + 1)
            finally:
                board.pop()
                self.keys.pop()
            if score >= beta:
                return beta if score > MATE_BOUND else score

        # Lazy legality (standard chess, not in check): generate the pseudo-legal moves and ask
        # python-chess's own legality test (_is_safe, exactly what board.legal_moves uses) only for
        # the moves we actually try. Most nodes cut off after a move or two, so most moves are
        # never tested. Under non-standard rules, or in check, we take board.legal_moves as is.
        lazy = king >= 0 and not in_check
        if lazy:
            blockers = board._slider_blockers(king)

        # Staged move generation: the hash move is tried BEFORE generating the full move list,
        # because it often causes a cutoff on its own (then the expensive generation is skipped).
        # Under non-standard rules we skip this shortcut and only trust the generated list.
        queue = []
        if hash_move is not None and not self.strict_rules and (
                (board.is_pseudo_legal(hash_move) and board._is_safe(king, blockers, hash_move)) if lazy
                else board.is_legal(hash_move)):
            queue.append(hash_move)
        else:
            hash_move = None
        checked = len(queue)            # queue entries already known to be legal
        generated = False

        alpha_start = alpha
        best, best_move = -INF, None
        self.keys.append(key)
        index = 0                       # legal moves handled so far
        position = 0                    # place in the queue
        while True:
            if position == len(queue):
                if generated:
                    break
                generated = True
                if lazy:
                    moves = list(board.generate_pseudo_legal_moves())
                else:
                    moves = list(board.legal_moves)
                    if not moves:
                        self.keys.pop()
                        return outcome_score(board, ply)
                if hash_move is not None:
                    hash_to = hash_move.to_square
                    moves = [m for m in moves if m.to_square != hash_to or m != hash_move]
                queue.extend(self.order_full(board, moves, ply))
                if position == len(queue):
                    break
            move = queue[position]
            position += 1
            if lazy and position > checked and not board._is_safe(king, blockers, move):
                continue                # illegal (would leave our king in check)
            if (futile and index > 0 and move.promotion is None and not board.is_capture(move)
                    and not self.quiet_gives_check(board, move)):
                index += 1
                continue            # pruned: a quiet, non-checking move in a hopeless position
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
            index += 1
            if score > best:
                best, best_move = score, move
                if score > alpha:
                    alpha = score
                    if alpha >= beta:
                        if move.promotion is None and not board.is_capture(move):
                            self.reward_quiet(board, move, depth, ply)
                        break
        self.keys.pop()
        if index == 0:              # no legal move at all (lazy mode): stalemate, as the board says
            return outcome_score(board, ply)
        if best == -INF:            # every move was pruned: report a fail-low
            best = alpha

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
        if self.paranoid or board.is_variant_end():
            if board.outcome() is not None:
                return outcome_score(board, ply)
        king = None                     # set below when legality is checked lazily
        if self.strict_rules:
            in_check = board.is_check()
        else:
            king_mask = board.kings & board.occupied_co[board.turn]
            in_check = bool(king_mask) and bool(board.attackers_mask(not board.turn, king_mask.bit_length() - 1))
        if in_check:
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
            king_mask = board.kings & board.occupied_co[board.turn]
            if not self.strict_rules and king_mask:
                # lazy legality, as in negamax: test a capture only if we are about to play it
                king, blockers = king_mask.bit_length() - 1, None
                moves = list(board.generate_pseudo_legal_captures())
                generate = board.generate_pseudo_legal_moves
            else:
                moves = list(board.generate_legal_captures())
                generate = board.generate_legal_moves
            pawns = board.pieces_mask(chess.PAWN, board.turn)
            if pawns & PROMOTION_RANKS:   # non-capturing promotions are tactical too
                moves += [m for m in generate(pawns, PROMOTION_SQUARES)
                          if m.promotion and not board.is_capture(m)]
            if not moves:
                return best
            if king is not None:
                return self.quiesce_captures(board, moves, best, alpha, beta, ply, king)
        stand = best
        for move in self.order_moves(board, moves):
            if stand > -INF and move.promotion is None and not self.strict_rules:
                victim = board.piece_type_at(move.to_square) or chess.PAWN
                if stand + MATERIAL_EG[victim] + DELTA_MARGIN <= alpha:
                    continue        # delta pruning: even winning this piece cannot reach alpha
                attacker = board.piece_type_at(move.from_square) or 0
                if (PIECE_VALUE[attacker] > PIECE_VALUE[victim]
                        and board.is_attacked_by(not board.turn, move.to_square)):
                    continue        # losing capture: a bigger piece takes a smaller, defended one
            if king is not None:
                if blockers is None:
                    blockers = board._slider_blockers(king)
                if not board._is_safe(king, blockers, move):
                    continue        # illegal (would leave our king in check)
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

    def quiesce_captures(self, board, moves, stand, alpha, beta, ply, king):
        """The capture loop of quiesce() for a standard board, not in check: the same moves in
        the same order with the same pruning, but each move's victim and attacker are looked up
        once (for ordering and pruning) and legality is tested only before playing a move."""
        them, ep_square = board.occupied_co[not board.turn], board.ep_square
        piece_type_at = board.piece_type_at
        scored = []
        for number, move in enumerate(moves):
            to = move.to_square
            if BB_SQUARES[to] & them or (to == ep_square and board.is_en_passant(move)):
                victim = piece_type_at(to) or chess.PAWN          # en passant: pawn
                attacker = piece_type_at(move.from_square) or 0
                order = -(10 * PIECE_VALUE[victim] - attacker)
            else:
                victim = attacker = 0
                order = 0 if move.promotion is None else -PIECE_VALUE[move.promotion]
            scored.append((order, number, move, victim, attacker))
        scored.sort()
        best, blockers = stand, None
        for _, _, move, victim, attacker in scored:
            if move.promotion is None:
                if stand + MATERIAL_EG[victim] + DELTA_MARGIN <= alpha:
                    continue        # delta pruning: even winning this piece cannot reach alpha
                if (PIECE_VALUE[attacker] > PIECE_VALUE[victim]
                        and board.is_attacked_by(not board.turn, move.to_square)):
                    continue        # losing capture: a bigger piece takes a smaller, defended one
            if blockers is None:
                blockers = board._slider_blockers(king)
            if not board._is_safe(king, blockers, move):
                continue            # illegal (would leave our king in check)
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

    def search_root(self, board, moves, depth, first, alpha=-INF, beta=INF):
        """One iteration at the root within (alpha, beta). Returns (best_move, score); raises OutOfTime."""
        window_low, window_high = alpha, beta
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
        bound = EXACT if window_low < best < window_high else (LOWER if best >= window_high else UPPER)
        self.table[root_key] = (depth, to_table_score(best, 0), bound, pack_move(best_move))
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
        # Game-end detection: is_variant_end() at every node, outcome() when no move is left.
        # Only if a rule variant redefines outcome() itself do we ask outcome() at every node.
        self.paranoid = type(board).outcome is not chess.Board.outcome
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
        last_score = 0
        for depth in range(1, MAX_DEPTH + 1):
            if depth > 1 and time.perf_counter() > soft_deadline:
                break
            self.partial_best = None
            try:
                if depth >= 3 and abs(last_score) < MATE_BOUND:
                    # aspiration window: expect a score near the last one; widen only if wrong
                    low, high = last_score - ASPIRATION, last_score + ASPIRATION
                    move, score = self.search_root(board, moves, depth, best_move, low, high)
                    if score <= low or score >= high:
                        move, score = self.search_root(board, moves, depth, move if score >= high else best_move)
                else:
                    move, score = self.search_root(board, moves, depth, best_move)
            except OutOfTime:
                # a move that beat the previous best (searched first) is trustworthy
                if self.partial_best is not None:
                    best_move = self.partial_best
                break
            finally:
                while len(board.move_stack) > start_len:   # undo anything left on the board
                    board.pop()
            best_move, depth_done, last_score = move, depth, score
            if abs(score) > MATE_BOUND:                   # forced mate found: stop early
                break
        return best_move, depth_done


ENGINE = Searcher()
_moves_played = 0


def get_move(board: chess.Board, time_limit: float) -> chess.Move:
    global _moves_played, ACTIVE_VARIANT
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
        ACTIVE_VARIANT = None if type(board) is chess.Board else board.uci_variant
        move, depth = ENGINE.think(board, legal, deadline, start + SOFT_FRACTION * budget)
        ENGINE.last_depth = depth
        if move in legal:
            choice = move
        if TELEMETRY:
            print(f"#T {depth} {ENGINE.nodes} {time.perf_counter() - start:.4f}")
    except BaseException:
        pass
    return choice
