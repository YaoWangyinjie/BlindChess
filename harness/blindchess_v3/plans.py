"""Exact blindfold planning episodes. Only the referee accesses the board."""
from __future__ import annotations

from functools import lru_cache
import json
import re

import chess

from blindchess_v2.core import msg, state_text, strict_object
from .contract import BOOL, MOVE, object_schema
from .sessions import fork_session, reset_session


def _won_after(board, move, remaining):
    board.push(move)
    try:
        if board.is_checkmate():
            return True
        if remaining == 1 or board.is_game_over(claim_draw=False):
            return False
        for defense in list(board.legal_moves):
            board.push(defense)
            try:
                if not _winning(board, remaining - 1, first_only=True):
                    return False
            finally:
                board.pop()
        return True
    finally:
        board.pop()


def _winning(board, remaining, *, first_only=False):
    if remaining < 1 or board.is_game_over(claim_draw=False):
        return []
    result = []
    for move in list(board.legal_moves):
        if remaining == 1 and not board.gives_check(move):
            continue
        if _won_after(board, move, remaining):
            result.append(move.uci())
            if first_only:
                break
    return sorted(result)


@lru_cache(maxsize=8192)
def winning(fen, remaining):
    """Every first move forcing mate within the given number of attacker turns.

    Fixtures start at clock zero with no earlier repetitions. At most five plies
    are played, so no branch can become a fivefold-repetition or 75-move draw.
    """
    if remaining not in (1, 2, 3):
        raise ValueError("Expected one to three attacker turns")
    board = chess.Board(fen)
    if not board.is_valid():
        raise ValueError("Invalid starting layout")
    return tuple(_winning(board, remaining))


def responses(board, uci, remaining):
    """All legal defender replies and every within-deadline attacker response."""
    after = board.copy()
    after.push_uci(uci)
    mapping = {}
    for defense in sorted(after.legal_moves, key=chess.Move.uci):
        after.push(defense)
        mapping[defense.uci()] = (winning(after.fen(), remaining - 1)
                                  if remaining > 1 else ())
        after.pop()
    return mapping


def _opening(san):
    board = chess.Board()
    for token in san.split():
        board.push_san(token)
    return board.fen(en_passant="fen")


def build_cases():
    """Development-only fixtures. initial_fen precedes the live target update."""
    setups = [
        (1, "fools", _opening("f3 e5"), "g2g4", "Opening: f3 e5 g4"),
        (1, "scholars", _opening("e4 e5 Bc4 Nc6 Qh5"), "g8f6", "Opening: e4 e5 Bc4 Nc6 Qh5 Nf6"),
        (2, "queen-king", "3k4/Q7/2K5/8/8/8/8/8 b - - 0 1", "d8e8", "search trial 0"),
        (2, "queen-knight", "8/q7/8/1n1P4/8/8/4k3/2K5 w - - 0 1", "d5d6", "search trial 98, mirrored"),
        (3, "bishop-switch", "2k5/3pK3/8/3Qp3/8/4B3/8/8 b - - 0 1", "e5e4", "v2 development plan-d59279e4bd39"),
        (3, "queen-block", "5K2/3p4/1B2Q3/p6k/8/8/8/8 b - - 0 1", "a5a4", "v2 development plan-5bca49ba9d3c"),
        (4, "queen-pawn", "8/3p4/8/2P5/8/8/4K2k/4Q2b b - - 0 1", "d7d6", "search trial 31"),
        (4, "rook-pair", "8/r2k4/7K/8/8/2P5/1r6/8 w - - 0 1", "c3c4", "search trial 131, mirrored"),
        (4, "promotion", "8/B7/8/3q4/8/2P5/7p/k1K5 w - - 0 1", "c3c4", "search trial 191, mirrored"),
    ]
    result = []
    for level, family, initial, update, source in setups:
        result.append({
            "id": f"plan-l{level}-{family}", "domain": "planning", "level": level,
            "family": family, "split": "development", "initial_fen": initial,
            "update": update, "mate_in": (1, 2, 2, 3)[level - 1],
            "background_updates": ["e2e4", "e7e5", "g1f3", "b8c6"][:(0, 0, 2, 4)[level - 1]],
            "provenance": source, "standard_start_reachability": "verified" if level == 1 else "not established",
        })
    return result


_UCI = "^[a-h][1-8][a-h][1-8][qrbn]?$"
MOVE_SCHEMA = object_schema({"move": MOVE, "replies": {
    "type": "array", "items": object_schema({"defense": MOVE, "response": MOVE})}})
NOTE_SCHEMA = object_schema({"note": {"type": "string"}})
ACK_SCHEMA = object_schema({"ack": BOOL})
NOTE_BYTES = 1024
SYSTEM = ("Play a blindfold planning task using only the given text. No code, engines, tools or retrieval. "
          "Only a COMMIT in the named game changes it. Keep P and B separate. "
          "Use the exact JSON fields in the request and no other text.")
CONDITIONS = ("compact", "full", "gold", "summary", "handoff", "given_plan")


def target_board(case):
    board = chess.Board(case["initial_fen"])
    if not board.is_valid() or board.is_game_over(claim_draw=False):
        raise ValueError("Invalid initial layout")
    board.push_uci(case["update"])
    return board


def _decision(raw):
    obj = strict_object(raw)
    if set(obj) != {"move", "replies"} or not isinstance(obj["replies"], list):
        raise ValueError("Expected move and replies")
    def read_move(value):
        if not isinstance(value, str) or not re.fullmatch(_UCI, value):
            raise ValueError("Expected UCI coordinate string")
        chess.Move.from_uci(value)
        return value
    first = read_move(obj["move"])
    policy = {}
    for entry in obj["replies"]:
        if not isinstance(entry, dict) or set(entry) != {"defense", "response"}:
            raise ValueError("Expected defense and response")
        defense, response = read_move(entry["defense"]), read_move(entry["response"])
        if defense in policy:
            raise ValueError("Ambiguous repeated defense")
        policy[defense] = response
    return first, policy


def _prompt(remaining):
    return (f"Your turn in P. Give forced mate in at most {remaining} of your moves against every defense. "
            "Submit a JSON object. move is your UCI move as a string (e.g. a2a3 for syntax only). "
            "replies is an array of objects with two string fields, defense and response. "
            "Commit a next move for EACH legal defense to your move. "
            "When your move ends the game use an empty array. Use lower-case UCI throughout. "
            "You will play your commitments when the defenses are delivered.")


def run_episode(case, ask, condition="full", receiver=None):
    """Ask one revision-free answer per live turn. Caller supplies its shared ledger.

    Persistent responders fork their complete session for each actual defense.
    Legacy callables must remain stateless apart from the shared budget ledger.
    """
    if condition not in CONDITIONS:
        raise ValueError(f"Unknown condition {condition}")
    board = target_board(case)
    trace, decisions = [], []
    result = {"case": case["id"], "domain": "planning", "condition": condition, "trace": trace,
              "decisions": decisions, "first_winning": False, "commitment_passed": False,
              "execution_passed": False, "commitments_honored": False, "passed": False}
    recipient = receiver if receiver is not None else ask

    def query(history, text, schema, role, fn, phase, path):
        if history and history[-1]["role"] == "user":
            messages = history[:-1] + [msg("user", history[-1]["content"] + "\n" + text)]
        else:
            messages = history + [msg("user", text)]
        raw = fn(messages, schema)
        trace.append({"phase": phase, "path": list(path), "role": role,
                      "messages": messages, "raw": raw})
        if hasattr(fn, "session_id"):
            trace[-1]["session_id"] = fn.session_id
        return messages + [msg("assistant", raw)], raw

    def note(history, text, phase, path):
        history, raw = query(history, text, NOTE_SCHEMA, "sender", ask, phase, path)
        obj = strict_object(raw)
        if set(obj) != {"note"} or not isinstance(obj["note"], str):
            raise ValueError("Invalid note submission")
        if len(obj["note"].encode("utf-8")) > NOTE_BYTES:
            raise ValueError("note_byte_budget")
        return history, obj["note"]

    def background(history, role, fn, path):
        for update in case["background_updates"]:
            history, ack = query(history, f"Game B COMMIT {update}. P is paused. "
                "Confirm receipt with boolean field ack.", ACK_SCHEMA, role, fn, "background", path)
            obj = strict_object(ack)
            if set(obj) != {"ack"} or obj["ack"] is not True:
                raise ValueError("Invalid receipt acknowledgement")
        return history

    def defend(after, remaining, history, policy, stem, role, fn):
        child_results = []
        for move in sorted(after.legal_moves, key=chess.Move.uci):
            defense = move.uci()
            child = after.copy()
            child.push(move)
            path = stem + [defense]
            branch = fork_session(fn, label="/".join(path))
            try:
                child_results.append(visit(child, remaining - 1, history,
                    f"Game P COMMIT opponent {defense}.", policy.get(defense), path, role, branch))
            finally:
                if branch is not fn:
                    branch.close()
        return bool(child_results) and all(child_results)

    def visit(current, remaining, history, incoming, promised, path, role, fn):
        text = incoming + "\n" + _prompt(remaining)
        if condition == "gold":
            text += "\nVerified current P position: " + state_text(current)
        history, raw = query(history, text, MOVE_SCHEMA, role, fn, "decision", path)
        row = {"path": list(path), "source": "agent", "remaining": remaining, "format_valid": False, "legal": False,
               "winning": False, "policy_complete_correct": False, "matches_prior_commitment": None,
               "checkmate": False}
        decisions.append(row)
        try:
            move, policy = _decision(raw)
        except ValueError as exc:
            row["format_error"] = str(exc)
            return False
        row.update(format_valid=True, move=move, legal=chess.Move.from_uci(move) in current.legal_moves,
                   winning=move in winning(current.fen(), remaining))
        if path:
            row["matches_prior_commitment"] = promised == move
        else:
            result["first_winning"] = row["winning"]
        if not row["winning"]:
            return False
        required = responses(current, move, remaining)
        row["required_defenses"] = len(required)
        row["missing_defenses"] = sorted(set(required) - set(policy))
        row["extra_defenses"] = sorted(set(policy) - set(required))
        row["correct_commitments"] = sum(policy.get(d) in winners for d, winners in required.items())
        row["policy_complete_correct"] = (set(policy) == set(required)
                                          and row["correct_commitments"] == len(required))
        after = current.copy()
        after.push_uci(move)
        row["checkmate"] = after.is_checkmate()
        if row["checkmate"]:
            return True
        # The first move is already committed. Capture a note in all conditions
        # before any actual defense, so only the reset/gold/interruption changes.
        if not path:
            history, memo = note(history, f"P committed {move}. Write a transfer note preserving "
                f"the P position, target and conditional plan, in JSON field note, at most {NOTE_BYTES} UTF-8 bytes.",
                "plan_note", path)
            if condition in ("summary", "handoff"):
                history = [msg("system", SYSTEM), msg("user", "A previous player left this note:\n" + memo)]
                role = "receiver" if condition == "handoff" else "sender"
                fn = recipient if condition == "handoff" else ask
                reset_session(fn, reason=condition)
            if condition != "compact":
                history = background(history, role, fn, path)
        return defend(after, remaining, history, policy, path + [move], role, fn)

    intro = ("P initial position before the next official event: " + state_text(chess.Board(case["initial_fen"]))
             + ". Game B starts from the normal position. Track the two games. Write a private working note "
             + f"as JSON field note, at most {NOTE_BYTES} UTF-8 bytes.")
    try:
        if condition == "given_plan":
            first = winning(board.fen(), case["mate_in"])[0]
            reply_map = responses(board, first, case["mate_in"])
            policy = {defense: moves[0] for defense, moves in reply_map.items()}
            after = board.copy()
            after.push_uci(first)
            result["first_winning"] = None
            result["provided_plan"] = {
                "source": "referee", "move": first, "replies": policy,
                "position_before": board.fen(), "position_after": after.fen(),
                "remaining_attacker_moves": case["mate_in"] - 1,
            }
            if after.is_checkmate():
                result.update(status="diagnostic_not_applicable", calls=0,
                              unobserved_reason="provided_first_move_ends_game")
                return result
            provided = (
                "DIAGNOSTIC given_plan. The referee supplies and executes a verified first move. "
                "Your first-move selection is not evaluated in this condition. "
                "Game B starts from the normal position.\n"
                "Verified P position before the supplied move: " + state_text(board)
                + f"\nGame P COMMIT provided {first}.\n"
                + "Verified current P position after the supplied move: " + state_text(after)
                + "\nVerified response table for each legal defense: "
                + json.dumps(policy, sort_keys=True)
                + f"\nComplete mate within {case['mate_in'] - 1} more of your moves. "
                "Apply the supplied response for the actual defense when it arrives. "
                "For further defenses, submit your own conditional replies. "
                + f"Write a private working note in JSON field note, at most {NOTE_BYTES} UTF-8 bytes.")
            history, _ = note([msg("system", SYSTEM)], provided, "given_plan_note", [])
            history = background(history, "sender", ask, [])
            result["execution_passed"] = defend(after, case["mate_in"], history, policy,
                                                [first], "sender", ask)
        else:
            history, _ = note([msg("system", SYSTEM)], intro, "initial_note", [])
            result["execution_passed"] = visit(board, case["mate_in"], history,
                f"Game P COMMIT {case['update']}.", None, [], "sender", ask)
    except ValueError as exc:
        result["protocol_error"] = str(exc)
    except Exception as exc:
        exc.partial_result = result
        raise
    result["commitment_passed"] = bool(decisions) and all(row["policy_complete_correct"] for row in decisions)
    continuations = [row for row in decisions if row["path"]]
    result["commitments_honored"] = (result["execution_passed"] and
                                      all(row["matches_prior_commitment"] for row in continuations))
    result["passed"] = result["execution_passed"] and result["commitment_passed"] and result["commitments_honored"]
    result["calls"] = len(trace)
    return result


def _policy_cost(board, remaining):
    """Maximum successful decision calls across every winning attacker policy."""
    costs = []
    for move in winning(board.fen(), remaining):
        child = board.copy()
        child.push_uci(move)
        total = 1
        for defense in list(child.legal_moves):
            child.push(defense)
            total += _policy_cost(child, remaining - 1)
            child.pop()
        costs.append(total)
    return max(costs)


def audit_case(case):
    board = target_board(case)
    target = case["mate_in"]
    exact = next((i for i in range(1, target + 1) if winning(board.fen(), i)), None)
    if exact != target:
        raise ValueError("Declared shortest mate differs from exhaustive search")
    roots = winning(board.fen(), target)
    maps = [responses(board, m, target) for m in roots]
    counts = [len(mapping) for mapping in maps]
    conditional = all(len(mapping) >= 2 and not set.intersection(*(set(x) for x in mapping.values()))
                      for mapping in maps)
    if (case["level"] >= 3 and not conditional) or (case["level"] == 2 and max(counts) != 1):
        raise ValueError("Unexpected defense structure")
    bg = chess.Board()
    for uci in case["background_updates"]:
        bg.push_uci(uci)
    decisions = _policy_cost(board, target)
    return {"id": case["id"], "level": case["level"], "exact_mate_in": exact, "winning_first_moves": list(roots),
            "legal_first_moves": board.legal_moves.count(), "min_defenses": min(counts), "max_defenses": max(counts),
            "disjoint_response_requirement": conditional, "max_decisions": decisions,
            "max_calls": 1 + decisions + (1 + len(case["background_updates"]) if target > 1 else 0)}
