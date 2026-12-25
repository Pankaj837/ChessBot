"""Fast checks of the engine, almost all through its public API, ``bot.bot.get_move(board, time_limit)``.

These tests only call the engine; they never change how it plays. Short time limits keep the whole file to well
under a minute.
"""

import random
import time

import chess
import chess.variant
import pytest

from bot.bot import get_move

FAST = 0.1  # seconds per move for legality checks (the engine stops long before this)

STANDARD_FENS = [
    chess.STARTING_FEN,
    "r1bqkb1r/pppp1ppp/2n2n2/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4",  # castling available
    "rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3",  # en passant available
    "8/P7/8/8/8/8/6k1/4K3 w - - 0 1",  # promotion
    "r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1",  # tactical middlegame
    "4k3/8/8/8/8/8/4P3/4K3 b - - 0 1",  # pawn endgame
    "4k3/8/8/8/8/8/4r3/4K3 w - - 0 1",  # in check
]


def assert_legal(board, move):
    assert isinstance(move, chess.Move)
    assert move in board.legal_moves, f"{move} is not legal in {board.fen()}"


def play_plies(board, plies, time_limit=FAST):
    """Let the engine play both sides for a few plies, checking every move."""
    for _ in range(plies):
        if board.is_game_over():
            break
        move = get_move(board, time_limit)
        assert_legal(board, move)
        board.push(move)


# --- standard chess ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("fen", STANDARD_FENS)
def test_returns_a_legal_move(fen):
    board = chess.Board(fen)
    assert_legal(board, get_move(board, FAST))


@pytest.mark.parametrize("fen", STANDARD_FENS)
def test_does_not_modify_the_board(fen):
    board = chess.Board(fen)
    board.push(next(iter(board.legal_moves)))  # give it some move history too
    before_fen, before_stack = board.fen(), list(board.move_stack)
    get_move(board, FAST)
    assert board.fen() == before_fen
    assert board.move_stack == before_stack


def test_short_self_play_game_is_legal():
    play_plies(chess.Board(), 16)


@pytest.mark.parametrize(
    ("fen", "mate"),
    [
        ("6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1", "d1d8"),  # back-rank mate
        ("r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4", "h5f7"),  # scholar's mate
        ("3r2k1/5ppp/8/8/8/8/5PPP/6K1 b - - 0 100", "d8d1"),  # mate on ply 200, the league's cap
        ("6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 99 80", "d1d8"),  # mate on the 100th half-move (50-move rule)
        ("6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 120", "d1d8"),  # a FEN already past the 200-ply cap
    ],
)
def test_finds_mate_in_one(fen, mate):
    board = chess.Board(fen)
    assert get_move(board, 0.5) == chess.Move.from_uci(mate)


def test_single_legal_move_is_returned_immediately():
    board = chess.Board("7k/8/8/8/8/8/8/6RK b - - 0 1")  # the rook covers the g-file: only Kh7
    legal = list(board.legal_moves)
    assert len(legal) == 1
    start = time.perf_counter()
    assert get_move(board, 1.0) == legal[0]
    assert time.perf_counter() - start < 0.05


@pytest.mark.parametrize(
    "fen",
    [
        "rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3",  # checkmated (Fool's mate)
        "7k/5Q2/6K1/8/8/8/8/8 b - - 0 1",  # stalemate
    ],
)
def test_no_legal_moves_returns_null_move(fen):
    board = chess.Board(fen)
    assert not any(board.legal_moves)
    assert get_move(board, FAST) == chess.Move.null()


# --- time limit ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("time_limit", [0.1, 0.25, 0.5])
def test_respects_the_time_limit(time_limit):
    board = chess.Board(STANDARD_FENS[4])
    start = time.perf_counter()
    move = get_move(board, time_limit)
    elapsed = time.perf_counter() - start
    assert_legal(board, move)
    # The engine budgets at most 80% of the limit (less for short limits), so the full limit is a safe bound.
    assert elapsed < time_limit, f"took {elapsed:.3f} s for a {time_limit} s limit"


def test_time_limit_with_long_game_history():
    board = chess.Board()
    rng = random.Random(1)
    while len(board.move_stack) < 150 and not board.is_game_over():
        board.push(rng.choice(list(board.legal_moves)))
    if board.is_game_over():
        board.pop()
    start = time.perf_counter()
    move = get_move(board, 0.25)
    assert time.perf_counter() - start < 0.25
    assert_legal(board, move)


# --- Chess960 ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("scharnagl", [0, 518, 959, 123, 777])
def test_chess960(scharnagl):
    board = chess.Board.from_chess960_pos(scharnagl)
    play_plies(board, 8)


def test_chess960_castling_move_is_legal():
    # King on b1 between rooks on a1 and h1, with both castling moves available.
    board = chess.Board("1r2k2r/pppppppp/8/8/8/8/PPPPPPPP/RK5R w HAh - 0 1", chess960=True)
    assert any(board.is_castling(m) for m in board.legal_moves)
    play_plies(board, 4)


# --- rule variants -------------------------------------------------------------------------------------------------

VARIANT_CLASSES = [cls for cls in chess.variant.VARIANTS if cls is not chess.Board]


@pytest.mark.parametrize("cls", VARIANT_CLASSES, ids=lambda cls: cls.uci_variant)
def test_variant_games_are_legal(cls):
    play_plies(cls(), 8)


def test_crazyhouse_with_pieces_in_hand():
    board = chess.variant.CrazyhouseBoard("r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R[Nb] w KQkq - 0 3")
    play_plies(board, 4)


def test_antichess_captures_when_capturing_is_compulsory():
    board = chess.variant.AntichessBoard("n7/8/8/3p4/2P1P3/8/8/R7 w - - 0 1")
    move = get_move(board, FAST)
    assert_legal(board, move)
    assert board.is_capture(move)


def test_king_of_the_hill_steps_onto_the_hill():
    board = chess.variant.KingOfTheHillBoard("7k/8/8/8/8/3K4/8/8 w - - 0 1")
    assert get_move(board, 0.5).to_square in (chess.D4, chess.E4)


def test_three_check_delivers_the_winning_check():
    board = chess.variant.ThreeCheckBoard("4k3/8/8/8/8/8/8/R3K3 w - - 1+3 0 1")  # White needs one more check
    move = get_move(board, 0.5)
    board.push(move)
    assert board.is_variant_win() or board.is_checkmate()


def test_a_failed_aspiration_search_cut_short_keeps_the_last_proven_move():
    """Below the aspiration window a score is only an upper bound: a higher bound must not replace the move to play."""
    from bot.bot import INF, OutOfTime, Searcher

    board = chess.Board()
    moves = list(board.legal_moves)

    def scripted(bounds):
        searcher = Searcher()
        replies = iter(bounds)

        def negamax(b, depth, alpha, beta, ply):
            for bound in replies:
                return -bound
            raise OutOfTime  # the deadline passes during the next move

        searcher.negamax = negamax
        searcher.partial_best = None
        return searcher

    searcher = scripted([20, 35])  # both moves fail low against the window (40, 130)
    with pytest.raises(OutOfTime):
        searcher.search_root(board, moves, 5, moves[0], 40, 130)
    assert searcher.partial_best is None  # think() then keeps the previous iteration's move

    searcher = scripted([20])  # a full window: the first move's score is real
    with pytest.raises(OutOfTime):
        searcher.search_root(board, moves, 5, moves[0], -INF, INF)
    assert searcher.partial_best is not None
