"""Verify the small examples used in the question-design proposal.

This is an author-side checker, not a candidate-agent tool or a benchmark runner.
Install chess==1.11.2 in .design_deps to reproduce the checked examples.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".design_deps"))
import chess  # noqa: E402


def replay(text):
    board = chess.Board()
    for san in text.split():
        assert not board.is_game_over(claim_draw=False), "Post-terminal move"
        move = board.parse_san(san)
        assert move in board.legal_moves
        board.push(move)
    return board


def legal(board, uci):
    return chess.Move.from_uci(uci) in board.legal_moves


def mates_in_one(board):
    result = []
    for move in list(board.legal_moves):
        board.push(move)
        if board.is_checkmate():
            result.append(move.uci())
        board.pop()
    return sorted(result)


def mate_in_two_certificates(board):
    """Exact proof within 3 plies; each defender reply needs a mating answer.

    Used only for the checked short opening position below. This is not a
    general solver for longer games, claimable draws, or arbitrary objectives.
    """
    result = {}
    for first in list(board.legal_moves):
        board.push(first)
        if board.is_checkmate():
            result[first.uci()] = {"immediate_mate": True}
        elif not board.is_game_over(claim_draw=True):
            replies = {}
            for reply in list(board.legal_moves):
                board.push(reply)
                wins = mates_in_one(board) if not board.is_game_over(claim_draw=True) else []
                board.pop()
                if not wins:
                    break
                replies[reply.uci()] = wins
            else:
                result[first.uci()] = replies
        board.pop()
    return result


def main():
    output = {"status": "verified", "chess_version": chess.__version__, "examples": {}}
    out = output["examples"]

    prefix = "e4 e5 Nf3 Nc6"
    mainline = replay(prefix + " Bb5")
    hypothetical = replay(prefix + " Bc4 Nf6 d3")
    assert mainline.piece_at(chess.B5) == chess.Piece(chess.BISHOP, chess.WHITE)
    assert mainline.piece_at(chess.G8) == chess.Piece(chess.KNIGHT, chess.BLACK)
    assert mainline.piece_at(chess.D2) == chess.Piece(chess.PAWN, chess.WHITE)
    assert hypothetical.piece_at(chess.C4) == chess.Piece(chess.BISHOP, chess.WHITE)
    assert hypothetical.piece_at(chess.F6) == chess.Piece(chess.KNIGHT, chess.BLACK)
    assert hypothetical.piece_at(chess.D3) == chess.Piece(chess.PAWN, chess.WHITE)
    out["branch_separation"] = {"main_fen": mainline.fen(), "branch_fen": hypothetical.fen()}

    prefix = "Nf3 Nf6 g3 g6 Bg2 Bg7"
    castle_a = replay(prefix + " Rg1 Rg8 Rh1 Rh8")
    castle_b = replay(prefix + " Ng1 Ng8 Nf3 Nf6")
    assert castle_a.board_fen() == castle_b.board_fen()
    assert castle_a.turn == castle_b.turn == chess.WHITE
    assert castle_a.halfmove_clock == castle_b.halfmove_clock
    assert castle_a.fullmove_number == castle_b.fullmove_number
    assert not legal(castle_a, "e1g1") and legal(castle_b, "e1g1")
    out["castling_history_pair"] = {
        "a_fen": castle_a.fen(), "b_fen": castle_b.fen(),
        "a_kingside_castle_legal": False, "b_kingside_castle_legal": True,
    }

    ep_a = replay("e4 a6 e5 d5")
    ep_b = replay("e4 d5 e5 a6")
    assert ep_a.board_fen() == ep_b.board_fen()
    assert ep_a.turn == ep_b.turn == chess.WHITE
    assert legal(ep_a, "e5d6") and not legal(ep_b, "e5d6")
    out["en_passant_history_pair"] = {
        "a_fen": ep_a.fen(), "b_fen": ep_b.fen(),
        "a_capture_legal": True, "b_capture_legal": False,
    }

    tactical_prefix = "e4 e5 Nf3 d6 Bc4 Bg4 Nc3 g6 Nxe5"
    planning = replay(tactical_prefix + " Bxd1")
    assert mates_in_one(planning) == []
    certificates = mate_in_two_certificates(planning)
    assert "c4f7" in certificates
    assert certificates["c4f7"] == {"e8e7": ["c3d5"]}
    terminal = replay(tactical_prefix + " Bxd1 Bxf7+ Ke7 Nd5#")
    assert terminal.is_checkmate()
    out["forced_mate_in_two"] = {
        "fen": planning.fen(), "certificates": certificates, "mate_in_one": False,
    }

    replanning = replay(tactical_prefix + " dxe5")
    replanning.push_san("Bxf7+")
    assert legal(replanning, "e8f7")
    replanning.push_san("Kxf7")
    assert not replanning.is_checkmate()
    assert replanning.piece_at(chess.F7) == chess.Piece(chess.KING, chess.BLACK)
    out["changed_opponent_reply"] = {
        "counterexample_line": ["c4f7", "e8f7"],
        "counterexample_fen": replanning.fen(),
        "claim": "The previously proved Bxf7+ / Ke7 / Nd5# line no longer guarantees mate.",
    }

    current = replay("e4 a6 e5 d5 Nf3 Nf6")
    assert legal(ep_a, "e5d6") and not legal(current, "e5d6")
    assert legal(ep_a, "f1b5") and legal(current, "f1b5")
    out["stale_advice"] = {
        "current_fen": current.fen(),
        "expired_advice": "e5d6", "still_legal_old_advice": "f1b5",
        "note": "Legality of the latter is verified; strategic quality is not asserted.",
    }

    report_path = ROOT / "docs" / "盲棋题目示例_校验结果.json"
    report_path.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": output["status"], "examples": list(out),
                      "mate_in_two_first_moves": sorted(certificates),
                      "report": str(report_path)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
