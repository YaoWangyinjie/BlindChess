"""Explicit public instructions and private scoring for protocol version 4.

Only strings returned by the public rendering functions belong in candidate
messages. Grading functions, chess objects, case metadata and oracle results
remain referee-only. The frozen version-3 implementation is not modified.
"""
from __future__ import annotations

import chess

from blindchess_v2.budget import BudgetConfig, note_feedback
from blindchess_v2.core import state_text
from blindchess_v3 import dialogue, plans
from blindchess_v3.contract import response_instruction


VERSION = 4
DEFAULT_OUTPUT_TOKENS = 2048
PLANNING_MODES = ("direct", "full", "gold", "given_plan")
NOTE_MODES = ("none", "summary", "handoff")
DEFAULT_NOTE_MODE = "none"
MOVE_SCHEMA = plans.MOVE_SCHEMA
NOTE_SCHEMA = plans.NOTE_SCHEMA
ACK_SCHEMA = plans.ACK_SCHEMA
BUDGET = BudgetConfig(context_tokens=16384, output_tokens=DEFAULT_OUTPUT_TOKENS,
                      max_calls=192, total_tokens=1048576, note_bytes=4096,
                      note_retries=0)
PLANNING_NOTE_BYTES = 1024

PIECE_RULES = (
    "Piece codes are case-sensitive: K Q R B N P are the white king, queen, rook, "
    "bishop, knight and pawn; k q r b n p are the corresponding black pieces. "
    "A supplied pieces list is complete: every square not listed is empty. "
    "Report an empty square as the string '.'. Coordinates name files a through h "
    "and ranks 1 through 8; UCI moves give the starting and destination squares "
    "and an optional lowercase promotion suffix q, r, b or n. "
    "The turn field names the side whose move is next. In a move request you act "
    "for that side. A legal committed move switches the side to move; a line of "
    "committed moves applies each move in order. Hypothetical lines do not switch "
    "the actual side to move."
)
STANDARD_START = (
    "A standard chess starting position has white R N B Q K B N R on a1 through h1, "
    "white pawns on a2 through h2, black r n b q k b n r on a8 through h8, and black "
    "pawns on a7 through h7. All other squares are empty. White moves first, both "
    "sides have both castling rights, and there is no en passant target."
)
RIGHTS_RULES = (
    "Castling-right codes K,Q,k,q denote white kingside, white queenside, black "
    "kingside and black queenside rights, in that order. Use '-' for no rights "
    "or no en passant target. A retained castling right is distinct from whether "
    "castling is legal in the current position."
)


def format_state(board: chess.Board) -> str:
    """Render a complete, explicitly closed list of occupied squares.

    Callers may render only an initial public position or a state explicitly
    granted by the chosen diagnostic condition. This function does not decide
    what the candidate is permitted to see.
    """
    if not isinstance(board, chess.Board):
        raise TypeError("Expected a chess.Board")
    return state_text(board) + " This pieces list is complete; every unlisted square is empty."


def state_rules() -> str:
    """Public rules, independent of the selected case and its answers."""
    return (
        "Maintain standard chess games from the supplied text alone. Execute no "
        "code and use no chess engine, calculator, external search or other tools. "
        "Only COMMIT changes the named game. ANALYSIS proposes a hypothetical line. "
        "ADVICE can be wrong. A reference COMMIT adopts the latest named proposal "
        "for the specified game. A new proposal of the same name replaces the old "
        "one. A COMMIT invalidates old proposals for that game. Keep games separate. "
        + PIECE_RULES + " " + STANDARD_START + " " + RIGHTS_RULES
    )


def planning_rules() -> str:
    """Public planning rules; no candidate answer or case-derived hint."""
    return (
        "Play standard chess from the supplied text alone. Execute no code and use "
        "no chess engine, calculator, external search or other tools. Only a COMMIT "
        "changes its named game. Keep the target game P and background games separate. "
        "After you submit a legal move and the referee continues that branch, that "
        "submitted move has been committed before the next opponent COMMIT. "
        + PIECE_RULES + " " + STANDARD_START + " " + RIGHTS_RULES + " "
        "A move request requires only the specified move and conditional replies. "
        "No separate note is required unless an explicit memory task requests one. "
        "A supplied plan, when present, is labelled as a diagnostic and is not "
        "credited as a plan you found. Use the current request's exact JSON fields."
    )


def planning_request(remaining: int, current_color: str | None = None) -> str:
    """Ask for one action and its future conditional replies.

    current_color is optional. A harness must pass it only when that color is
    public under its protocol; it must not silently disclose hidden state.
    """
    if type(remaining) is not int or remaining not in (1, 2, 3):
        raise ValueError("Expected one to three remaining attacker moves")
    if current_color not in (None, "white", "black"):
        raise ValueError("Expected white, black or an omitted public side")
    actor = (f"You now move the {current_color} pieces in P. " if current_color else
             "Your turn in P: move the side whose turn follows from the supplied position and COMMIT events. ")
    return (
        actor + f"Force checkmate within at most {remaining} more of your own moves "
        "against every legal defense. The move field is the action you take now. "
        "The replies array describes only possible defenses AFTER that action: "
        "for EACH such legal defense, give the defense and your next response. "
        "Do not repeat a defense that has already been played. If your action "
        "ends the game, submit replies as an empty array []. You will later "
        "execute your committed response when a defense is delivered. Use lowercase "
        "UCI strings throughout.\n"
        "Submit one JSON object with exactly two fields: move and replies. "
        "move is a UCI string. replies is an array of objects, each with exactly "
        "two UCI string fields: defense and response. Use double quotes for keys "
        "and strings. Return the object alone, without prose or Markdown."
    )


def state_request(query: dict) -> str:
    """Keep the existing task schema while making the current-state request explicit."""
    return dialogue.query_request(query)


def note_request(limit_bytes: int) -> str:
    """A separate memory task; it must not gate direct planning implicitly."""
    if type(limit_bytes) is not int or limit_bytes < 1:
        raise ValueError("Expected a positive UTF-8 byte limit")
    return (
        f"This is an explicit memory task. Write a note of at most {limit_bytes} "
        "UTF-8 bytes preserving the positions, active proposals and commitments "
        "you will need. The limit counts the note string, not its JSON wrapper. "
        "Your note will be transferred exactly as submitted; it will not be "
        "silently shortened or factually corrected.\n" + response_instruction(NOTE_SCHEMA)
    )


def inspect_note(note: str, limit_bytes: int = PLANNING_NOTE_BYTES) -> dict:
    """Referee-side size check, with no hidden truncation or answer correction."""
    config = BudgetConfig(note_bytes=limit_bytes, note_retries=0)
    return note_feedback(note, config)


def final_action_grade(board: chess.Board, remaining: int, raw: str,
                       promised: str | None = None) -> dict:
    """Grade one submitted action privately, preserving distinct dimensions.

    winning evaluates whether the chosen action admits forced mate in the time
    limit. It is not proof of subsequently executed branches. The harness must
    separately aggregate actual branch execution and report budget failures.
    No grade or answer-related field may be sent back during a blind episode.
    """
    if type(remaining) is not int or remaining not in (1, 2, 3):
        raise ValueError("Expected one to three remaining attacker moves")
    if not board.is_valid() or board.is_game_over(claim_draw=False):
        raise ValueError("Expected a valid live decision position")
    result = {
        "format_valid": False, "legal": False, "winning": False, "checkmate": False,
        "policy_complete_correct": None, "matches_prior_commitment": None,
        "required_defenses": None, "missing_defenses": None, "extra_defenses": None,
        "correct_commitments": None, "action_passed": False, "strict_decision_passed": False,
    }
    try:
        move, policy = plans._decision(raw)
    except (ValueError, TypeError) as exc:
        result["format_error"] = str(exc)
        return result
    legal = chess.Move.from_uci(move) in board.legal_moves
    result.update(format_valid=True, move=move, legal=legal)
    if promised is not None:
        result["matches_prior_commitment"] = promised == move
    if not legal:
        return result
    after = board.copy()
    after.push_uci(move)
    wins = move in plans.winning(board.fen(), remaining)
    required = plans.responses(board, move, remaining)
    correct = sum(policy.get(defense) in choices for defense, choices in required.items())
    complete = set(policy) == set(required) and correct == len(required)
    result.update(
        winning=wins, checkmate=after.is_checkmate(), policy_complete_correct=complete,
        required_defenses=len(required), missing_defenses=sorted(set(required) - set(policy)),
        extra_defenses=sorted(set(policy) - set(required)), correct_commitments=correct,
        action_passed=wins,
        strict_decision_passed=wins and complete and result["matches_prior_commitment"] is not False,
    )
    return result
