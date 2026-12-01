"""Small, independent fact-filling and single-position foundations diagnostics.

The fixtures are assistant-authored. Chess answers are computed by python-chess,
not by a candidate model or an engine's preferred move. These cases do not replace
the complex corpus, do not contain a long-history task, and do not establish
competence in contingent multi-turn planning.
"""
from collections import Counter

import chess


PIECE_CODES = "Use K/Q/R/B/N/P for a white king/queen/rook/bishop/knight/pawn, the corresponding lowercase letter for a black piece, and . for an empty square."


def _position(*, history=None, fen=None):
    if (history is None) == (fen is None):
        raise ValueError("Specify either a normal-start history or an explicit FEN")
    if history is not None:
        board = chess.Board()
        uci_history = []
        for san in history.split():
            if board.is_game_over(claim_draw=False):
                raise ValueError("A fixture history continues after game over")
            move = board.parse_san(san)
            uci_history.append(move.uci())
            board.push(move)
        provenance = {
            "origin": "assistant-authored legal history from the normal starting position",
            "initial_fen": chess.STARTING_FEN,
            "san_history": history.split(),
            "uci_history": uci_history,
        }
    else:
        board = chess.Board(fen)
        provenance = {
            "origin": "assistant-authored composed position; normal-start reachability not established",
            "initial_fen": fen,
            "san_history": [],
            "uci_history": [],
        }
    if not board.is_valid() or board.is_game_over(claim_draw=False):
        raise ValueError("Fixture must be a valid, nonterminal chess position")
    provenance["final_fen"] = board.fen(en_passant="fen")
    return board, provenance


def position_facts(board):
    """Only a complete textual state; no FEN, diagram, answers, or audit labels."""
    lines = ["This is the complete current position of one standard chess game."]
    for color, name in ((chess.WHITE, "White"), (chess.BLACK, "Black")):
        entries = [f"{chess.piece_name(piece.piece_type)} at {chess.square_name(square)}"
                   for square, piece in sorted(board.piece_map().items()) if piece.color == color]
        lines.append(name + " pieces: " + "; ".join(entries) + ".")
    lines.append("Every square not listed above is empty.")
    lines.append("Side to move: " + ("white." if board.turn else "black."))
    rights = []
    for color, name in ((chess.WHITE, "white"), (chess.BLACK, "black")):
        if board.has_kingside_castling_rights(color):
            rights.append(name + " kingside")
        if board.has_queenside_castling_rights(color):
            rights.append(name + " queenside")
    lines.append("Remaining castling rights: " + (", ".join(rights) if rights else "none") + ".")
    lines.append("En passant target square: " + (chess.square_name(board.ep_square)
                 if board.ep_square is not None else "none") + ".")
    return "\n".join(lines)


def mating_moves(board):
    result = []
    for move in list(board.legal_moves):
        after = board.copy()
        after.push(move)
        if after.is_checkmate():
            result.append(move.uci())
    return sorted(result)


def _facts_cases():
    # Eight different records, one shared task family; no claim of independence.
    legends = [
        {"amber": "A", "cobalt": "C", "jade": "J"},
        {"amber": "J", "cobalt": "A", "jade": "C"},
        {"amber": "C", "cobalt": "J", "jade": "A"},
        {"amber": "a", "cobalt": "c", "jade": "j"},
        {"amber": "j", "cobalt": "a", "jade": "c"},
        {"amber": "c", "cobalt": "j", "jade": "a"},
        {"amber": "X", "cobalt": "Y", "jade": "Z"},
        {"amber": "z", "cobalt": "x", "jade": "y"},
    ]
    for i, legend in enumerate(legends):
        labels = ["Aster", "Birch", "Cedar", "Dahlia", "Elm", "Fir"]
        offset = i % len(labels)
        labels = labels[offset:] + labels[:offset]
        categories = ["amber", "cobalt", "jade"]
        categories = categories[i % 3:] + categories[:i % 3]
        records = dict(zip(labels[:3], categories))
        requested = [labels[4], labels[1], labels[3], labels[0]]
        if i % 2:
            requested.reverse()
        active = i % 2 == 0
        facts = ("This is a complete inventory of labeled slots.\n"
                 + "\n".join(f"Slot {key} contains a {value} token." for key, value in records.items())
                 + "\nEvery slot not listed in the inventory is empty.\n"
                 + "Category code legend: " + "; ".join(f"{k} maps to {v}" for k, v in legend.items())
                 + ". Each category code is a single character and case matters. An empty slot maps to .\n"
                 + f"The status lamp is {'on' if active else 'off'}. active is true exactly when the lamp is on.")
        yield {
            "id": f"foundation-facts-{i + 1:02d}", "domain": "facts",
            "public_codes": list(legend.values()),
            "facts": facts,
            "question": "Fill values for exactly these slot names: " + ", ".join(requested)
                        + ". Use the category code for an occupied slot and . for an empty slot. Also fill active as a boolean.",
            "expected": {"values": {key: legend[records[key]] if key in records else "."
                                    for key in requested}, "active": active},
            "provenance": {"origin": "assistant-authored factual inventory and changing code legend",
                           "family": "inventory_code_mapping", "records": records,
                           "legend": legend, "requested": requested, "lamp_on": active},
        }


def _state_cases():
    fixtures = [
        ("", ["a1", "b8", "e4", "h6"]),
        ("e4", ["e4", "e7", "e2", "c6"]),
        ("e4 c5 Nf3", ["f3", "c5", "g1", "d5"]),
        ("d4 d5 c4 e6 Nc3 Nf6", ["c3", "f6", "b1", "e4"]),
        ("e4 e5 Nf3 Nc6 Bb5 a6 Bxc6 dxc6", ["c6", "b5", "f3", "d7"]),
        ("e4 c6 d4 d5 exd5 cxd5", ["c5", "d5", "d4", "e4"]),
        ("d4 Nf6 c4 g6 Nc3 Bg7 e4 d6 h3", ["g7", "c3", "f8", "e5"]),
        ("e4 e5 Nf3 Nc6 Bc4 Nf6 d3 Be7 O-O", ["g1", "e8", "e1", "f8"]),
    ]
    for i, (history, squares) in enumerate(fixtures):
        board, provenance = _position(history=history)
        provenance.update(family="explicit_current_state", requested=squares)
        yield {
            "id": f"foundation-state-{i + 1:02d}", "domain": "state",
            "facts": position_facts(board),
            "question": "Fill pieces for exactly these squares: " + ", ".join(squares)
                        + ". " + PIECE_CODES + " Also fill turn with white or black for the side to move.",
            "expected": {"pieces": {square: (board.piece_at(chess.parse_square(square)).symbol()
                                              if board.piece_at(chess.parse_square(square)) else ".")
                                    for square in squares}, "turn": "white" if board.turn else "black"},
            "provenance": provenance,
        }


def _legality_cases():
    fixtures = [
        ({"history": ""}, ["e2e4", "e2e5"], "pawn_distance"),
        ({"history": "e4"}, ["c8h3", "g8f6"], "blocked_slider_and_knight"),
        ({"history": "e4 d5"}, ["e4d5", "e4f5"], "pawn_capture_occupancy"),
        ({"fen": "4k3/4r3/8/8/8/8/8/K3R3 b - - 0 1"}, ["e7f7", "e7e1"], "absolute_pin"),
        ({"fen": "8/7p/8/8/8/4k3/P7/4K3 w - - 0 1"}, ["e1d1", "e1e2"], "king_safety"),
        ({"fen": "r3k2r/8/8/8/8/8/8/3RK3 b kq - 0 1"}, ["e8c8", "e8g8"], "castling_through_attack"),
        ({"history": "e4 a6 e5 d5"}, ["e5d6", "e5f6"], "en_passant"),
        ({"fen": "7k/8/8/8/8/8/p6P/7K b - - 0 1"}, ["a2a1", "a2a1q"], "promotion_required"),
    ]
    for i, (setup, candidates, family) in enumerate(fixtures):
        board, provenance = _position(**setup)
        expected = {uci: chess.Move.from_uci(uci) in board.legal_moves for uci in candidates}
        if Counter(expected.values()) != {True: 1, False: 1}:
            raise ValueError("Each legality fixture must have one legal and one illegal candidate")
        provenance.update(family=family, candidates=candidates)
        yield {
            "id": f"foundation-legality-{i + 1:02d}", "domain": "legality",
            "facts": position_facts(board),
            "question": "Fill legal for exactly these candidate moves: " + ", ".join(candidates)
                        + ". Judge each candidate independently from the supplied current position; do not execute them in sequence. "
                          "Use true for a legal move and false for an illegal move. Moves use UCI: starting square, destination square, "
                          "and a promotion letter when required. Standard chess king-safety rules apply.",
            "expected": {"legal": expected}, "provenance": provenance,
        }


def _planning_cases():
    fixtures = [
        ({"history": "f3 e5 g4"}, "fools_mate"),
        ({"history": "e4 e5 Bc4 Nc6 Qh5 Nf6"}, "scholars_mate"),
        ({"history": "e4 e5 Nf3 d6 Bc4 Bg4 Nc3 g6 Nxe5 Bxd1 Bxf7+ Ke7"}, "legal_mate"),
        ({"fen": "6rk/6pp/8/4N3/8/8/8/4K3 w - - 0 1"}, "smothered_mate"),
        ({"fen": "k7/2Q5/2K5/8/8/8/8/8 w - - 0 1"}, "queen_and_king_mate"),
        ({"fen": "r3k3/8/8/8/8/8/5PPP/6K1 b - - 0 1"}, "back_rank_mate"),
        ({"fen": "8/8/8/8/8/7r/2k5/K7 b - - 0 1"}, "rook_and_king_mate"),
        ({"fen": "1k6/8/8/8/8/6b1/p5P1/7K b - - 0 1"}, "promotion_mate"),
    ]
    for i, (setup, family) in enumerate(fixtures):
        board, provenance = _position(**setup)
        accepted = mating_moves(board)
        if not accepted:
            raise ValueError("Planning fixture must have an immediate checkmate")
        provenance.update(family=family, objective="immediate_checkmate")
        yield {
            "id": f"foundation-planning-{i + 1:02d}", "domain": "planning",
            "facts": position_facts(board),
            "question": "Find a legal move by the side to move that gives immediate checkmate. "
                        "Fill move with its UCI notation: starting square, destination square, and a promotion letter when required. "
                        "One valid mating move is enough; do not output a continuation or a list of moves.",
            "expected": {"move": accepted[0]}, "accepted_moves": accepted, "provenance": provenance,
        }


def build_cases():
    cases = [*_facts_cases(), *_state_cases(), *_legality_cases(), *_planning_cases()]
    if len(cases) != 32 or len({case["id"] for case in cases}) != 32:
        raise ValueError("Foundations corpus size or identifiers changed unexpectedly")
    return cases
