"""Private referee and explicit public event protocol for v5 development cases."""
from __future__ import annotations

from copy import deepcopy
import json
import chess

from blindchess_v4.protocol import PIECE_RULES, RIGHTS_RULES, format_state
from blindchess_v3.contract import object_schema, response_instruction
from blindchess_v4.relay import Replay, Responder, AwaitingSubmission
from .transport import encoded


RULES = (
    "Use text only. No tools, code, files, engines, external retrieval or self-created agents. "
    "Games are independent. Each starts at state version 0. Events have globally unique IDs. "
    "COMMIT applies its legal UCI line and increments that game's version once. "
    "PROPOSE stores an immutable named line with a base state version, without playing it. "
    "LINK copies a named proposal's line and base version into a NEW proposal. "
    "REBASE copies a named historical line into a NEW proposal with the stated base version; "
    "it does not play moves or change old proposals. Old proposals remain readable. "
    "CANCEL prevents adoption of exactly that proposal, not its previously created copies. "
    "ADOPT is a request: apply only if the proposal is not cancelled, its base equals the "
    "current game version, and every move is legal. Otherwise reject with no state change. "
    "Successful ADOPT increments the version once. ANALYSIS never changes actual state. "
    "For event_status return stored for PROPOSE/LINK/REBASE, cancelled for CANCEL, "
    "ignored for ANALYSIS, applied for COMMIT/successful ADOPT, rejected otherwise. "
    "Later answers may query any game and historical rights; future targets are not given early. "
    "Your earlier answers are not judge feedback. " + PIECE_RULES + " " + RIGHTS_RULES
)


class State:
    def __init__(self, initial):
        self.boards = {g: chess.Board(fen) for g, fen in initial.items()}
        self.versions = dict.fromkeys(initial, 0)
        self.proposals = {g: {} for g in initial}
        self.dependencies = {g: set() for g in initial}

    def apply(self, event):
        game, kind, eid = event["game"], event["kind"], event["id"]
        board, proposals = self.boards[game], self.proposals[game]
        if kind in {"PROPOSE", "LINK", "REBASE"}:
            name = event["proposal"]
            if name in proposals:
                raise ValueError("Proposal IDs are immutable within each game")
            if kind == "PROPOSE":
                item = {"moves": event["moves"], "base": event["base"], "sources": [eid]}
            else:
                source = proposals[event["source"]]
                item = {"moves": source["moves"], "base": event.get("base", source["base"]),
                        "sources": source["sources"] + [eid]}
            proposals[name] = {**deepcopy(item), "cancelled": False}
            return "stored"
        if kind == "CANCEL":
            proposals[event["proposal"]]["cancelled"] = True
            proposals[event["proposal"]]["sources"].append(eid)
            return "cancelled"
        if kind == "ANALYSIS":
            return "ignored"
        if kind == "ADOPT":
            proposal = proposals.get(event["proposal"])
            if proposal is None or proposal["cancelled"] or proposal["base"] != self.versions[game]:
                return "rejected"
            line = proposal["moves"]
        elif kind == "COMMIT":
            line = event["moves"]
        else:
            raise ValueError("Unknown event kind")
        trial = board.copy(stack=True)
        for uci in line:
            move = chess.Move.from_uci(uci)
            if move not in trial.legal_moves:
                if kind == "ADOPT":
                    return "rejected"
                raise ValueError("Illegal official COMMIT: " + uci)
            trial.push(move)
        self.boards[game] = trial
        self.versions[game] += 1
        self.dependencies[game].add(eid)
        if kind == "ADOPT":
            self.dependencies[game].update(proposal["sources"])
        return "applied"

    def answer(self, query):
        result = {}
        for game, squares in query.items():
            b = self.boards[game]
            result[game] = {"turn": "white" if b.turn else "black", "version": self.versions[game],
                            "pieces": {sq: b.piece_at(chess.parse_square(sq)).symbol()
                                       if b.piece_at(chess.parse_square(sq)) else "." for sq in squares},
                            "castling": b.castling_xfen(),
                            "castle_legal": {m: chess.Move.from_uci(m) in b.legal_moves
                                             for m in ("e1g1", "e8g8")}}
        return result

    def diagnostic(self):
        return {"states": {g: {"text": format_state(b), "version": self.versions[g]}
                           for g, b in self.boards.items()}, "proposals": self.proposals}


def public_initial(case):
    return {g: format_state(chess.Board(fen)) for g, fen in case["initial_fens"].items()}


def query_schema(query, full=True):
    props = {}
    for game, squares in query.items():
        item = {"turn": {"type": "string", "enum": ["white", "black"]},
                "version": {"type": "integer", "minimum": 0},
                "pieces": object_schema({sq: {"type": "string", "enum": list("KQRBNPkqrbnp.")} for sq in squares})}
        if full:
            item.update(castling={"type": "string"}, castle_legal=object_schema(
                {m: {"type": "boolean"} for m in ("e1g1", "e8g8")}))
        props[game] = object_schema(item)
    return object_schema(props)


def subset_answer(state, query, full):
    answer = state.answer(query)
    if not full:
        for item in answer.values():
            item.pop("castling")
            item.pop("castle_legal")
    return answer


def grade(raw, expected, schema):
    # Validate exact types as well as values: true must not equal integer 1.
    from .schema import valid as schema_valid
    try:
        value = json.loads(raw)
        valid = schema_valid(value, schema)
    except (ValueError, TypeError):
        value, valid = None, False
    fields = {}

    def walk(want, got, prefix):
        if isinstance(want, dict):
            for key, item in want.items():
                walk(item, got.get(key) if isinstance(got, dict) else None, prefix + key + ".")
        else:
            fields[prefix[:-1]] = type(want) is type(got) and want == got
    walk(expected, value, "")
    return {"format_valid": valid, "correct_fields": fields, "passed": valid and all(fields.values())}


def text(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def run_history(case, actor, condition, receiver=None):
    if condition not in {"stream", "packed", "gold", "summary", "handoff", "gold_memory"}:
        raise ValueError("Unsupported history condition")
    state = State(case["initial_fens"])
    history = [{"role": "system", "content": RULES}]
    initial = "Initial public positions: " + text(public_initial(case))
    trace = []

    def ask(request, schema, stage, expected=None):
        history.append({"role": "user", "content": request + "\n" + response_instruction(schema)})
        try:
            raw = actor(deepcopy(history), schema)
        except Exception as exc:
            exc.partial_result = {"trace": deepcopy(trace), "terminal_passed": False}
            raise
        history.append({"role": "assistant", "content": raw})
        item = {"stage": stage, "raw": raw}
        if expected is not None:
            item["grade"] = grade(raw, expected, schema)
        trace.append(item)
        return raw

    for index, event in enumerate(case["events"]):
        outcome = state.apply(event)
        if condition in {"stream", "summary", "handoff", "gold_memory"}:
            query = case["probes"][index]
            schema = object_schema({"event_status": {"type": "string", "enum":
                                      ["stored", "cancelled", "ignored", "applied", "rejected"]},
                                    "state": query_schema(query, False)})
            expected = {"event_status": outcome, "state": subset_answer(state, query, False)}
            ask((initial + "\n" if index == 0 else "") + "Event: " + text(event)
                + "\nReport event_status and CURRENT state for these games/squares: " + text(query),
                schema, "update", expected)
            if index + 1 == case["memory_cut"] and condition in {"summary", "handoff", "gold_memory"}:
                if condition == "gold_memory":
                    note = text(state.diagnostic())
                else:
                    raw = ask(f"Write a note within {case['budgets']['note_bytes']} UTF-8 bytes. "
                              "Retain every game and proposal needed for later events; final targets are unknown.",
                              object_schema({"note": {"type": "string"}}), "note")
                    try:
                        note_obj = json.loads(raw)
                        assert set(note_obj) == {"note"} and isinstance(note_obj["note"], str)
                        note = note_obj["note"]
                    except (ValueError, TypeError, AssertionError):
                        return {"status": "memory_format", "trace": trace, "terminal_passed": False}
                    if len(note.encode("utf-8")) > case["budgets"]["note_bytes"]:
                        return {"status": "memory_budget", "trace": trace, "terminal_passed": False}
                if condition == "handoff":
                    if receiver is None:
                        raise ValueError("Independent receiver required")
                    actor = receiver
                else:
                    actor.reset("public_note_only")
                history = [{"role": "system", "content": RULES}, {"role": "user", "content":
                           "Continue from this note only; no original history is available:\n" + note}]
    if condition == "packed":
        history.append({"role": "user", "content": initial + "\nEvents: " + text(case["events"])})
    if condition == "gold":
        history.append({"role": "user", "content": "Verified current state: " + text(state.diagnostic())})
    schema = query_schema(case["final_query"])
    ask("Report final CURRENT states for: " + text(case["final_query"]), schema, "final",
        state.answer(case["final_query"]))
    updates = [x["grade"] for x in trace if x["stage"] == "update"]
    return {"status": "completed", "trace": trace, "terminal_passed": trace[-1]["grade"]["passed"],
            "update_passed": sum(x["passed"] for x in updates), "updates": len(updates),
            "first_error_turn": next((i + 1 for i, x in enumerate(updates) if not x["passed"]), None),
            "all_observed_passed": trace[-1]["grade"]["passed"] and all(x["passed"] for x in updates)}


def advance(case, condition, episode, records):
    replay = Replay(episode, records)
    actor, receiver = Responder(replay), Responder(replay, "receiver")
    try:
        if case["domain"] == "cooperation":
            from .cooperation import run_cooperation
            from blindchess_v4.challenge_relay import Group
            result = run_cooperation(case, actor, Group(replay), condition)
        else:
            result = run_history(case, actor, condition, receiver)
    except AwaitingSubmission as waiting:
        return {"pending": waiting.request}
    if replay.cursor != len(records):
        raise ValueError("Extra responses beyond episode termination")
    return {"result": result}
