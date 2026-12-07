"""
ChessBot - our entry for the Chessbot League 2026 (Quant Club, IIT Bombay).

Version: v3+variants  (v3 + variant evaluation profiles for the finals)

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

# Frontier pruning (shallow depths: where our search spends most of its time)
RFP_MAX_DEPTH = 3           # reverse futility: static eval far above beta -> cut
RFP_MARGIN = 90             # ... per ply of remaining depth
FUTILITY_MARGIN = (0, 140, 280)   # by depth: quiet moves that cannot lift eval to alpha are skipped
DELTA_MARGIN = 150          # quiescence: a capture must be able to reach alpha with this slack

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



# Texel-tuned values (our own self-play games; see tools/texel.py). Each table is
# material + square bonus for a WHITE piece, a1 first, h8 last; Black uses the mirror.
# Texel-tuned SHAPES (reg 2e-7), shifted so each table keeps the original material average
TUNED_TEMPO = 10
TUNED_MG = (
    (  # pawn
          87,   91,   91,   91,   91,   91,   91,   87,
          79,   88,   83,   79,   78,   83,   91,   83,
          94,   79,   99,   89,   95,   97,   77,   86,
          92,  107,  102,  105,  101,   98,   98,   99,
         105,  113,  100,  114,  111,  100,  109,  102,
         117,  121,  119,  119,  119,  121,  119,  119,
         138,  141,  141,  141,  141,  141,  141,  137,
          87,   91,   91,   91,   91,   91,   91,   87,
    ),
    (  # knight
         274,  287,  291,  304,  305,  292,  284,  275,
         284,  292,  297,  311,  312,  297,  293,  284,
         294,  303,  309,  324,  316,  312,  306,  292,
         303,  315,  319,  332,  326,  320,  311,  302,
         303,  313,  316,  336,  334,  324,  307,  298,
         292,  303,  312,  321,  320,  312,  303,  293,
         284,  293,  303,  311,  311,  302,  294,  284,
         275,  284,  292,  302,  302,  293,  283,  275,
    ),
    (  # bishop
         301,  305,  314,  321,  319,  320,  303,  298,
         316,  316,  327,  335,  327,  325,  322,  318,
         322,  324,  330,  328,  328,  330,  323,  320,
         324,  325,  333,  339,  342,  333,  330,  325,
         326,  327,  331,  332,  339,  333,  326,  324,
         320,  323,  327,  331,  331,  327,  323,  318,
         313,  319,  323,  327,  328,  322,  319,  316,
         311,  315,  319,  323,  323,  319,  315,  311,
    ),
    (  # rook
         468,  469,  472,  474,  479,  472,  474,  470,
         467,  471,  473,  476,  473,  473,  470,  471,
         467,  471,  475,  473,  475,  473,  468,  470,
         469,  468,  473,  473,  471,  473,  470,  468,
         470,  470,  473,  474,  473,  474,  471,  471,
         470,  470,  474,  475,  474,  475,  469,  469,
         489,  488,  494,  492,  492,  493,  489,  488,
         470,  470,  474,  474,  474,  474,  470,  470,
    ),
    (  # queen
         936,  939,  937,  944,  942,  944,  940,  935,
         943,  950,  948,  949,  952,  950,  941,  941,
         947,  950,  956,  954,  952,  948,  947,  947,
         947,  952,  951,  953,  954,  953,  951,  948,
         947,  950,  954,  953,  953,  952,  949,  947,
         948,  947,  950,  953,  952,  951,  949,  948,
         945,  946,  949,  950,  950,  948,  946,  944,
         943,  944,  946,  948,  948,  946,  944,  942,
    ),
    (  # king
          10,   17,   -1,   -4,   -5,   -3,   14,   11,
         -10,  -10,  -22,  -28,  -27,  -23,   -9,  -13,
         -32,  -33,  -44,  -51,  -50,  -44,  -31,  -32,
         -54,  -54,  -66,  -72,  -72,  -66,  -54,  -54,
         -54,  -54,  -66,  -72,  -72,  -66,  -54,  -54,
         -54,  -54,  -66,  -72,  -72,  -66,  -54,  -54,
         -54,  -54,  -66,  -72,  -72,  -66,  -54,  -54,
         -54,  -54,  -66,  -72,  -72,  -66,  -54,  -54,
    ),
)
TUNED_EG = (
    (  # pawn
         121,  121,  121,  121,  121,  121,  121,  121,
         126,  118,  123,  117,  119,  118,  124,  116,
         125,  127,  125,  129,  122,  129,  118,  131,
         132,  140,  131,  128,  130,  137,  133,  140,
         146,  152,  150,  144,  144,  143,  147,  147,
         170,  173,  171,  170,  171,  172,  171,  174,
         204,  207,  205,  206,  205,  205,  207,  204,
         121,  121,  121,  121,  121,  121,  121,  121,
    ),
    (  # knight
         258,  266,  272,  279,  281,  273,  266,  258,
         266,  273,  279,  289,  287,  279,  273,  266,
         273,  280,  288,  294,  292,  287,  281,  273,
         281,  288,  294,  302,  299,  294,  287,  280,
         279,  288,  293,  304,  304,  296,  286,  279,
         272,  280,  288,  293,  294,  287,  280,  274,
         266,  273,  280,  288,  287,  280,  273,  266,
         259,  266,  273,  280,  280,  273,  266,  259,
    ),
    (  # bishop
         291,  300,  304,  307,  307,  306,  297,  293,
         301,  304,  309,  314,  313,  310,  306,  302,
         306,  309,  315,  318,  320,  311,  310,  305,
         309,  313,  319,  322,  323,  318,  314,  309,
         310,  313,  316,  320,  323,  317,  313,  309,
         305,  309,  313,  317,  318,  314,  309,  305,
         300,  305,  309,  314,  313,  309,  305,  301,
         297,  301,  305,  309,  309,  305,  301,  297,
    ),
    (  # rook
         515,  520,  522,  519,  523,  522,  522,  518,
         519,  519,  521,  520,  519,  520,  520,  520,
         520,  521,  520,  520,  520,  520,  519,  519,
         520,  519,  520,  519,  519,  519,  520,  520,
         520,  520,  520,  519,  520,  520,  520,  520,
         519,  521,  521,  521,  520,  520,  520,  520,
         531,  528,  530,  529,  529,  530,  529,  530,
         520,  520,  521,  520,  520,  521,  520,  521,
    ),
    (  # queen
         925,  929,  933,  938,  937,  935,  930,  926,
         930,  934,  937,  942,  942,  939,  934,  929,
         934,  938,  943,  947,  946,  942,  938,  934,
         938,  942,  947,  950,  951,  947,  942,  938,
         938,  942,  947,  950,  949,  946,  942,  938,
         934,  938,  942,  946,  946,  942,  938,  934,
         930,  934,  938,  942,  942,  938,  934,  930,
         926,  930,  934,  938,  938,  934,  930,  926,
    ),
    (  # king
         -34,  -23,  -16,   -6,   -4,  -15,  -21,  -31,
         -24,  -15,   -6,    3,    6,   -6,  -13,  -26,
         -14,   -7,    2,   11,   10,    3,   -5,  -15,
          -5,    3,   11,   19,   22,   11,    2,   -6,
          -6,    3,   11,   22,   20,   12,    2,   -6,
         -15,   -6,    3,   12,   12,    3,   -6,  -15,
         -24,  -15,   -6,    3,    3,   -6,  -15,  -24,
         -33,  -24,  -15,   -6,   -6,  -15,  -24,  -33,
    ),
)


def _tables_from_tuned():
    mg = [[[0] * 64 for _ in range(7)] for _ in range(2)]
    eg = [[[0] * 64 for _ in range(7)] for _ in range(2)]
    for kind in range(1, 7):
        for square in range(64):
            mirrored = chess.square_mirror(square)
            mg[chess.WHITE][kind][square] = mg[chess.BLACK][kind][mirrored] = TUNED_MG[kind - 1][square]
            eg[chess.WHITE][kind][square] = eg[chess.BLACK][kind][mirrored] = TUNED_EG[kind - 1][square]
    return mg, eg


TABLE_MG, TABLE_EG = _tables_from_tuned()

# --- extra evaluation terms (mg, eg) ------------------------------------------
BISHOP_PAIR = (28, 48)
DOUBLED_PAWN = (-8, -18)            # per extra pawn on a file
ISOLATED_PAWN = (-10, -12)          # no friendly pawn on a neighbouring file
PASSED_PAWN_MG = (0, 2, 6, 12, 24, 42, 70, 0)       # by rank, from the pawn's own side
PASSED_PAWN_EG = (0, 8, 14, 26, 46, 78, 120, 0)
ROOK_OPEN_FILE = (22, 10)
ROOK_HALF_OPEN_FILE = (10, 6)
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
    """Doubled, isolated and passed pawns for both sides (White minus Black). Cached."""
    key = (white_pawns, black_pawns)
    cached = PAWN_CACHE.get(key)
    if cached is not None:
        return cached
    mg = eg = 0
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
                rank = chess.square_rank(sq) if colour == chess.WHITE else 7 - chess.square_rank(sq)
                mg += sign * PASSED_PAWN_MG[rank]
                eg += sign * PASSED_PAWN_EG[rank]
    if len(PAWN_CACHE) > PAWN_CACHE_MAX:
        PAWN_CACHE.clear()
    PAWN_CACHE[key] = (mg, eg)
    return mg, eg


def evaluate(board):
    pawns = board.pawns
    kings = board.kings
    white_pawns = pawns & board.occupied_co[chess.WHITE]
    black_pawns = pawns & board.occupied_co[chess.BLACK]
    mg = eg = phase = 0
    non_pawn = [0, 0]                         # non-pawn material per colour (for mop-up)
    for colour, sign in ((chess.WHITE, 1), (chess.BLACK, -1)):
        own = board.occupied_co[colour]
        own_pawns = white_pawns if colour == chess.WHITE else black_pawns
        table_mg, table_eg = TABLE_MG[colour], TABLE_EG[colour]
        for kind in (1, 2, 3, 4, 5, 6):
            bits = board.pieces_mask(kind, colour) & own
            if not bits:
                continue
            count = bits.bit_count()
            phase += PHASE_WEIGHT[kind] * count
            if kind != chess.PAWN and kind != chess.KING:
                non_pawn[colour] += MATERIAL_EG[kind] * count
            if kind == chess.BISHOP and count >= 2:
                mg += sign * BISHOP_PAIR[0]
                eg += sign * BISHOP_PAIR[1]
            square_mg, square_eg = table_mg[kind], table_eg[kind]
            while bits:
                low = bits & -bits
                square = low.bit_length() - 1
                bits ^= low
                mg += sign * square_mg[square]
                eg += sign * square_eg[square]
                if kind == chess.ROOK:
                    file_mask = FILE_MASKS[square & 7]
                    if not pawns & file_mask:
                        mg += sign * ROOK_OPEN_FILE[0]
                        eg += sign * ROOK_OPEN_FILE[1]
                    elif not own_pawns & file_mask:
                        mg += sign * ROOK_HALF_OPEN_FILE[0]
                        eg += sign * ROOK_HALF_OPEN_FILE[1]
    pawn_mg, pawn_eg = pawn_structure(white_pawns, black_pawns)
    mg += pawn_mg
    eg += pawn_eg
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

        # Frontier pruning, only in null-window (non-PV) nodes, not in check, standard rules.
        in_check = board.is_check()
        futile = False
        if (beta - alpha == 1 and not in_check and depth <= RFP_MAX_DEPTH and not self.strict_rules
                and abs(beta) < MATE_BOUND):
            static = evaluate(board)
            # reverse futility: even after giving away a margin per ply we are above beta
            if static - RFP_MARGIN * depth >= beta:
                return static
            # futility: quiet moves cannot lift a hopeless static eval up to alpha
            futile = depth < len(FUTILITY_MARGIN) and static + FUTILITY_MARGIN[depth] <= alpha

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
            if futile and index > 0 and move.promotion is None and not board.is_capture(move):
                board.push(move)
                if not board.is_check():
                    board.pop()
                    index += 1
                    continue        # pruned: a quiet, non-checking move in a hopeless position
            else:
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
        stand = best
        for move in self.order_moves(board, moves):
            if stand > -INF and move.promotion is None and not self.strict_rules:
                victim = board.piece_type_at(move.to_square) or chess.PAWN
                if stand + MATERIAL_EG[victim] + DELTA_MARGIN <= alpha:
                    continue        # delta pruning: even winning this piece cannot reach alpha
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
