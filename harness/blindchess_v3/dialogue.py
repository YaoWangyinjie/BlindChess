"""Online state updates. Only explicit diagnostic conditions expose referee state."""
from itertools import combinations
import re

from blindchess_v2.core import gold_answer, initial_text, msg, state_schema_valid, state_text, strict_object
from .contract import BOOL, PIECE, TURN, object_schema, response_instruction
from .ladder import boards_at, pending_proposals, public_event
from .sessions import reset_session


CONDITIONS = ("gold", "short", "packed", "stream", "retain_note", "summary", "handoff", "gold_memory")
MEMORY = {"retain_note", "summary", "handoff", "gold_memory"}
RULES = ("You maintain standard chess games from text alone. Use no code, chess engine or other tools. "
         "Only COMMIT changes a game. ANALYSIS proposes a hypothetical line. ADVICE can be wrong. "
         "A reference adopts the latest named proposal for the specified game. A new proposal of "
         "the same name replaces the old one. A commit invalidates old proposals for that game. "
         "Piece codes: K Q R B N P = white king, queen, rook, bishop, knight, pawn. "
         "Lowercase codes denote black pieces. An empty square is a period. "
         "Right codes K,Q,k,q are white kingside, white queenside, black kingside, black queenside. "
         "Use '-' for absent rights or absent en passant target.")
RIGHTS = {"type": "string", "enum": ["-"] + ["".join(x) for n in range(1, 5) for x in combinations("KQkq", n)]}
EP = {"type": "string", "pattern": "^(-|[a-h][1-8])$"}
FIELDS = {"turn": TURN, "castling": RIGHTS, "ep_square": EP}
NOTE = object_schema({"note": {"type": "string"}})


def query_schema(query):
    public = {}
    if query.get("squares"):
        public["pieces"] = object_schema(dict.fromkeys(query["squares"], PIECE))
    if query.get("legal_moves"):
        public["legal"] = object_schema(dict.fromkeys(query["legal_moves"], BOOL))
    public.update((field, FIELDS[field]) for field in query["fields"])
    return object_schema(public)


def query_request(query):
    text = f"Report the CURRENT position of game {query['game']}."
    if query.get("legal_moves"):
        text += " Judge each named move independently from the current position."
    return text + "\n" + response_instruction(query_schema(query))


def score(query, raw, boards):
    gold = gold_answer({"query": query}, boards)
    try:
        result = strict_object(raw)
        valid = state_schema_valid({"query": query}, result, gold)
    except (ValueError, TypeError):
        result, valid = {}, False
    correct = {}
    for field, value in gold.items():
        if isinstance(value, dict):
            group = result.get(field, {})
            for k, v in value.items():
                got = group.get(k) if isinstance(group, dict) else None
                correct[field + "." + k] = type(got) is type(v) and got == v
        else:
            correct[field] = result.get(field) == value
    return {"format_valid": valid, "passed": valid and all(correct.values()),
            "correct_fields": correct, "expected": gold}


def checkpoint_state(case, cut):
    """Checkpoint includes pending proposals known at cut, even when never used."""
    states = "\n".join(f"Game {game}: {state_text(board)}" for game, board in boards_at(case, cut).items())
    return states + "\n" + pending_proposals(case, cut)


def probe_query(event, index):
    # Select the square from the *public* turn, never the resolved private line.
    public = public_event(event)
    squares = re.findall(r"(?<![a-z0-9])[a-h][1-8]([a-h][1-8])[qrbn]?(?![a-z0-9])", public)
    square = squares[-1] if squares else ("e1", "e8", "h1", "h8")[index % 4]
    return {"kind": "state", "game": event["game"], "squares": [square], "fields": ["turn"]}


def run_episode(case, ask, condition="stream", receiver=None, note_bytes=4096):
    if condition not in CONDITIONS:
        raise ValueError(condition)
    query = case["query"]
    events = case["events"]
    history = [msg("system", RULES)]
    initial = initial_text(case)
    trace = []
    ledger_role = "sender"
    responder = ask

    def reply(stage, request, schema, turn):
        history.append(msg("user", request))
        try:
            raw = responder(history.copy(), schema)
        except Exception as exc:
            exc.partial_result = {"trace": trace.copy(), "passed": False}
            raise
        trace.append({"stage": stage, "turn": turn, "role": ledger_role, "raw": raw})
        if hasattr(responder, "session_id"):
            trace[-1]["session_id"] = responder.session_id
        history.append(msg("assistant", raw))
        return raw

    if condition == "gold":
        initial = "Verified current positions:\n" + checkpoint_state(case, len(events))
    elif condition == "short":
        cut = max(0, len(events) - 2)
        initial = ("Verified checkpoint:\n" + checkpoint_state(case, cut)
                   + "\nSubsequent events:\n" + "\n".join(public_event(e) for e in events[cut:]))
    elif condition == "packed":
        initial += "\nEvents in order:\n" + "\n".join(public_event(e) for e in events)
    else:
        # One genuine assistant answer per event; no grader feedback enters the chat.
        cut = case["checkpoints"][0] if condition in MEMORY else None
        for index, event in enumerate(events, 1):
            probe = probe_query(event, index)
            request = (initial + "\n" if index == 1 else "") + public_event(event) + "\n" + query_request(probe)
            raw = reply("update", request, query_schema(probe), index)
            trace[-1]["grade"] = score(probe, raw, boards_at(case, index))
            if index == cut:
                note_request = (f"Write a handover note within {note_bytes} UTF-8 bytes. The eventual target game "
                                "and question have not been announced. Save the positions and any still pending "
                                "proposals you may need.\n" + response_instruction(NOTE))
                note_raw = reply("note", note_request, NOTE, index)
                try:
                    obj = strict_object(note_raw)
                    note = obj["note"] if set(obj) == {"note"} else None
                except (ValueError, KeyError):
                    note = None
                if not isinstance(note, str) and condition != "gold_memory":
                    return {"status": "note_format", "passed": False, "trace": trace}
                note_size = len(note.encode("utf-8")) if isinstance(note, str) else None
                trace[-1]["bytes"] = note_size
                if condition != "gold_memory" and note_size > note_bytes:
                    return {"status": "note_budget", "passed": False, "trace": trace}
                if condition != "retain_note":
                    memory = checkpoint_state(case, index) if condition == "gold_memory" else note
                    if len(memory.encode("utf-8")) > note_bytes:
                        return {"status": "standard_note_exceeds_budget", "passed": False, "trace": trace}
                    history = [msg("system", RULES + "\nCheckpoint note:\n" + memory)]
                    if condition == "handoff":
                        ledger_role, responder = "receiver", receiver if receiver is not None else ask
                    reset_session(responder, reason=condition)
        initial = ""
    final = reply("final", (initial + "\n" if initial else "") + query_request(query),
                  query_schema(query), len(events))
    terminal = score(query, final, boards_at(case))
    observed = [row["turn"] for row in trace if row["stage"] == "update" and not row["grade"]["passed"]]
    return {"status": "completed", "passed": terminal["passed"], "terminal": terminal,
            "first_observed_probe_error": observed[0] if observed else None, "trace": trace}
