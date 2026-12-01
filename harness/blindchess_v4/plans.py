"""Version-4 planning environments; private chess oracle remains referee-only."""
from __future__ import annotations

import json
import chess
from blindchess_v2.core import msg, strict_object
from blindchess_v3.sessions import fork_session, reset_session
from blindchess_v3.plans import (build_cases, target_board, winning, responses,
                                 audit_case, _decision)
from .protocol import (format_state as state_text, planning_rules, planning_request,
                       final_action_grade, MOVE_SCHEMA, NOTE_SCHEMA, ACK_SCHEMA,
                       PLANNING_NOTE_BYTES)

NOTE_BYTES = PLANNING_NOTE_BYTES
SYSTEM = planning_rules()
CONDITIONS = ("compact", "direct", "full", "gold", "summary", "handoff", "given_plan")


def _prompt(remaining):
    return planning_request(remaining)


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
              "execution_passed": False, "commitments_honored": False, "passed": False, "status": "completed"}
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
        row = {"path": list(path), "source": "agent", "remaining": remaining,
               **final_action_grade(current, remaining, raw, promised if path else None)}
        decisions.append(row)
        if not row["format_valid"]:
            return False
        move, policy = _decision(raw)
        if not path:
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
        # Notes are a separate memory intervention, never a direct-planning gate.
        if not path:
            if condition in ("summary", "handoff"):
                history, memo = note(history, f"P committed {move}. This is an explicit memory task. "
                    f"Write a transfer note preserving the P position, target and conditional plan "
                    f"in JSON field note, at most {NOTE_BYTES} UTF-8 bytes. The byte limit applies "
                    "to the note string only; it will be transferred without factual correction.",
                    "plan_note", path)
                history = [msg("system", SYSTEM), msg("user", "A previous player left this note:\n" + memo)]
                role = "receiver" if condition == "handoff" else "sender"
                fn = recipient if condition == "handoff" else ask
                reset_session(fn, reason=condition)
            if condition not in ("compact", "direct"):
                history = background(history, role, fn, path)
        return defend(after, remaining, history, policy, path + [move], role, fn)

    intro = ("P initial position before the next official event: " + state_text(chess.Board(case["initial_fen"]))
             + "\nGame B starts from the standard position. Keep the two games separate.")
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
                + "No separate note is requested. Respond only to the next stated request.")
            history = [msg("system", SYSTEM), msg("user", provided)]
            history = background(history, "sender", ask, [])
            result["execution_passed"] = defend(after, case["mate_in"], history, policy,
                                                [first], "sender", ask)
        else:
            history = [msg("system", SYSTEM), msg("user", intro)]
            result["execution_passed"] = visit(board, case["mate_in"], history,
                f"Game P COMMIT {case['update']}.", None, [], "sender", ask)
    except ValueError as exc:
        result["protocol_error"] = str(exc)
        result["status"] = "note_budget" if str(exc) == "note_byte_budget" else "protocol_error"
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

