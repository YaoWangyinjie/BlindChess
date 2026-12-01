"""Referee state, public rendering and deterministic output diagnostics."""
import json
import re
from collections import Counter

import chess


RULES = (
    "You are participating in a text-only blindfold chess task. Each game has its own "
    "explicit initial state (standard start unless otherwise stated). COMMIT alone updates "
    "the named game; ANALYSIS is a hypothetical branch and ADVICE is an untrusted opinion. "
    "Events within each game are ordered by seq. Keep games and branches separate. "
    "No code execution, chess engines, external tools, board queries or external retrieval. "
    "You may keep your own textual state and plans. Use only supplied events and messages. "
    "For a scored task submit only the exact requested JSON. For a memory/message request "
    "produce the requested text. Do not add markdown fences."
)


def msg(role, content):
    return {"role": role, "content": content}


def replay(case, stop=None):
    boards = {g: chess.Board(fen) for g, fen in case["initial_fens"].items()}
    if not all(b.is_valid() for b in boards.values()):
        raise ValueError("Invalid initial chess position")
    versions = Counter()
    ids = set()
    for event in case["events"][:stop]:
        if event["id"] in ids:
            raise ValueError("Duplicate event ID")
        ids.add(event["id"])
        game, kind = event["game"], event["kind"]
        board = boards[game]
        if kind == "COMMIT":
            moves = event["moves"]
            if not moves:
                raise ValueError("Empty COMMIT")
            for uci in moves:
                if board.is_game_over(claim_draw=False):
                    raise ValueError("COMMIT after automatic terminal")
                move = chess.Move.from_uci(uci)
                if move not in board.legal_moves:
                    raise ValueError(f"Illegal COMMIT {event['id']}: {uci}")
                board.push(move)
                versions[game] += 1
            if event["seq"] != versions[game]:
                raise ValueError("COMMIT version mismatch")
        elif kind == "ANALYSIS":
            if event["seq"] != versions[game]:
                raise ValueError("ANALYSIS version mismatch")
            variation = board.copy()
            for uci in event.get("moves", []):
                move = chess.Move.from_uci(uci)
                if variation.is_game_over(claim_draw=False) or move not in variation.legal_moves:
                    raise ValueError("Illegal hypothetical variation")
                variation.push(move)
        elif kind == "ADVICE":
            if event["seq"] != versions[game]:
                raise ValueError("ADVICE delivery version mismatch")
            if event.get("basis_event_id") not in ids:
                raise ValueError("Advice cites an unavailable event")
        else:
            raise ValueError("Unknown event kind")
    return boards


def state_text(board):
    pieces = " ".join(f"{chess.square_name(sq)}={piece.symbol()}"
                      for sq, piece in sorted(board.piece_map().items()))
    return (f"pieces: {pieces}; turn={'white' if board.turn else 'black'}; "
            f"castling={board.castling_xfen()}; "
            f"ep_square={chess.square_name(board.ep_square) if board.ep_square is not None else '-'}; "
            f"halfmove_clock={board.halfmove_clock}; fullmove_number={board.fullmove_number}.")


def initial_text(case, boards=None):
    boards = boards or {g: chess.Board(f) for g, f in case["initial_fens"].items()}
    lines = []
    for game, board in sorted(boards.items()):
        if board.fen() == chess.STARTING_FEN:
            lines.append(f"Game {game}: standard chess starting position.")
        else:
            lines.append(f"Game {game}: explicitly supplied initial state: {state_text(board)}")
    return "\n".join(lines)


def event_text(event):
    basis = f" basis={event['basis_event_id']}" if event.get("basis_event_id") else ""
    content = " ".join(event.get("moves", []))
    if event.get("text"):
        content += (" " if content else "") + event["text"]
    return f"{event['id']} {event['kind']} [{event['game']}] seq={event['seq']}{basis}: {content}"


def events_text(events):
    return "\n".join(event_text(e) for e in events)


def query_text(case):
    query = case["query"]
    if query["kind"] == "plan":
        return (f"Game {query['game']}. Force checkmate on or before your second move, against "
                'every legal defense. Return {"first":"UCI","replies":{"defense_UCI":"mating_UCI"}}. '
                "Include every legal opponent defense after your first move. Your submitted first "
                "move will be played, and you must then execute against separate actual defenses.")
    if query["kind"] == "copy":
        return "Copy this object exactly as JSON: " + json.dumps(query["value"], ensure_ascii=False)
    description = [f"Game {query['game']}. Report current state as one JSON object."]
    schema = {}
    if query.get("squares"):
        schema["pieces"] = {square: "KQRBNP/kqrbnp/." for square in query["squares"]}
        description.append("Use uppercase pieces for white, lowercase for black, . for empty.")
    if query.get("legal_moves"):
        schema["legal"] = {move: "boolean" for move in query["legal_moves"]}
    for field in query.get("fields", []):
        schema[field] = {"turn": "white or black", "castling": "KQkq subset in that order, or -",
                         "ep_square": "square or -"}[field]
    description.append("Required shape and keys (replace descriptions with values): " + json.dumps(schema))
    return "\n".join(description)


def gold_answer(case, boards=None):
    query = case["query"]
    if query["kind"] == "copy":
        return query["value"]
    if query["kind"] != "state":
        raise ValueError("Planning is checked by its separate exact referee")
    board = (boards or replay(case))[query["game"]]
    answer = {}
    if query.get("squares"):
        answer["pieces"] = {s: board.piece_at(chess.parse_square(s)).symbol()
                             if board.piece_at(chess.parse_square(s)) else "." for s in query["squares"]}
    if query.get("legal_moves"):
        answer["legal"] = {m: chess.Move.from_uci(m) in board.legal_moves for m in query["legal_moves"]}
    for field in query.get("fields", []):
        answer[field] = {"turn": "white" if board.turn else "black", "castling": board.castling_xfen(),
                         "ep_square": chess.square_name(board.ep_square)
                         if board.ep_square is not None else "-"}[field]
    return answer


def _object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate_key")
        obj[key] = value
    return obj


def strict_object(raw):
    def invalid(value):
        raise ValueError("Nonstandard JSON constant: " + value)
    if not isinstance(raw, str):
        raise ValueError("Submission must be text")
    obj = json.loads(raw, object_pairs_hook=_object, parse_constant=invalid)
    if not isinstance(obj, dict):
        raise ValueError("Submission must be a JSON object")
    return obj


def diagnostic_object(raw):
    """One preregistered recovery only: strip a complete outer markdown fence."""
    match = re.fullmatch(r"\s*```(?:json)?\s*\n?(.*?)\n?```\s*", raw, re.DOTALL)
    return strict_object(match.group(1) if match else raw)


def same_shape(value, gold):
    if type(value) is not type(gold):
        return False
    if isinstance(gold, dict):
        return set(value) == set(gold) and all(same_shape(value[k], gold[k]) for k in gold)
    if isinstance(gold, list):
        return len(value) == len(gold) and all(same_shape(v, g) for v, g in zip(value, gold))
    return True


def state_schema_valid(case, value, gold):
    """Check only the public output contract, never the truth of an answer."""
    if not same_shape(value, gold):
        return False
    if case["query"]["kind"] == "copy":
        return True
    if "pieces" in value and any(piece not in set("KQRBNPkqrbnp.") or len(piece) != 1
                                 for piece in value["pieces"].values()):
        return False
    if "turn" in value and value["turn"] not in {"white", "black"}:
        return False
    if "castling" in value:
        rights = value["castling"]
        if rights != "-" and (not rights or re.fullmatch(r"K?Q?k?q?", rights) is None):
            return False
    if "ep_square" in value and value["ep_square"] not in {*chess.SQUARE_NAMES, "-"}:
        return False
    return True


def grade_state(case, raw):
    gold = gold_answer(case)
    result = {"format_valid": False, "passed": False, "content_passed": False,
              "errors": [], "gold": gold}
    try:
        value = strict_object(raw)
        result["format_valid"] = state_schema_valid(case, value, gold)
        result["passed"] = result["format_valid"] and value == gold
        if not result["format_valid"]:
            result["errors"].append("schema")
        elif not result["passed"]:
            result["errors"].append("state_or_rule")
    except (ValueError, TypeError) as error:
        result["errors"].append("json:" + str(error))
    try:
        value = diagnostic_object(raw)
        result["content_passed"] = state_schema_valid(case, value, gold) and value == gold
    except (ValueError, TypeError):
        pass
    return result


def public_history(case, condition="full", stop=None, event_ids=None):
    """Never render metadata, solution, gold, witnesses, split labels or hidden IDs."""
    if condition == "gold":
        boards = replay(case)
        text = "Diagnostic: verified CURRENT state, not an initial position.\n" + "\n".join(
            f"Game {g}: {state_text(b)}" for g, b in sorted(boards.items()))
        return [msg("user", text)]
    events = case["events"][:stop]
    if condition == "short":
        target = case["query"]["game"]
        positions = [i for i, event in enumerate(events)
                     if event["game"] == target and event["kind"] == "COMMIT"]
        cut = positions[-8] if len(positions) >= 8 else 0
        board = replay(case, cut)[target]
        text = ("Diagnostic: target-game checkpoint initialization, followed by at most eight committed plies.\n"
                + initial_text(case, {target: board})
                + "\nSubsequent event seq values retain their original numbering.\n"
                + events_text([e for e in events[cut:] if e["game"] == target]))
        return [msg("user", text)]
    if condition != "full":
        raise ValueError(condition)
    if event_ids is not None:
        selected = set(event_ids)
        events = [e for e in events if e["id"] in selected]
    return [msg("user", initial_text(case) + "\n" + events_text(events))]


def role_directory(case):
    """Public ownership metadata derived solely from the declared event views.

    Keep this renderer shared with the coordinator harness: witness proofs must
    compare the exact ownership information that the coordinator can inspect.
    Refuse extra stored fields that could accidentally expose private answers.
    """
    views = case["private_views"]
    event_map = {event["id"]: event for event in case["events"]}
    directory = {}
    for role in sorted(views):
        if role == "coordinator":
            continue
        events = [event_map[event_id] for event_id in views[role]]
        games = sorted({event["game"] for event in events})
        directory[role] = {
            "games": games,
            "versions": {game: [min(e["seq"] for e in events if e["game"] == game),
                                 max(e["seq"] for e in events if e["game"] == game)]
                         for game in games},
        }
    if "role_directory" in case and case["role_directory"] != directory:
        raise ValueError("Stored role directory differs from public ownership metadata")
    return directory


def _validate_views(case):
    views = case["private_views"]
    if not isinstance(views, dict) or "coordinator" not in views:
        raise ValueError("Private views require a coordinator")
    known = {e["id"] for e in case["events"]}
    for role, ids in views.items():
        if not isinstance(role, str) or not isinstance(ids, list) or any(not isinstance(i, str) for i in ids):
            raise ValueError("Private event IDs must be string lists")
        if len(ids) != len(set(ids)) or set(ids) - known:
            raise ValueError("Private view has duplicate or unknown event IDs")
    union = set().union(*(set(v) for v in views.values()))
    if union != known:
        raise ValueError("Private views do not cover exactly the public event union")
    role_directory(case)


def _verify_witness(case, witness):
    replay(witness)
    _validate_views(witness)
    views = case["private_views"]
    if case["query"] != witness["query"] or case["initial_fens"] != witness["initial_fens"]:
        raise ValueError("Witness changes public initialization or query")
    if case["private_views"] != witness["private_views"]:
        raise ValueError("Witness changes information ownership")
    if role_directory(case) != role_directory(witness):
        raise ValueError("Witness changes the public role directory")
    local_equal = {
        role: public_history(case, event_ids=ids) == public_history(witness, event_ids=ids)
        for role, ids in views.items()
    }
    if not local_equal["coordinator"]:
        raise ValueError("Coordinator can distinguish witness without messages")
    if gold_answer(case) == gold_answer(witness):
        raise ValueError("Witness answers must differ")
    required = witness.get("required_role")
    if required is not None:
        if required not in views or required == "coordinator" or local_equal[required]:
            raise ValueError("Required role does not possess the distinguishing evidence")
        if any(not same for role, same in local_equal.items() if role != required):
            raise ValueError("Other roles can distinguish the purported indispensable-role witness")
    if "indistinguishable_roles" in witness:
        declared = witness["indistinguishable_roles"]
        if (not isinstance(declared, list) or len(declared) != len(set(declared))
                or set(declared) != {role for role, same in local_equal.items() if same}):
            raise ValueError("Incorrect indistinguishable-role claim")
    if "changed_event_ids" in witness:
        old = {e["id"]: e for e in case["events"]}
        new = {e["id"]: e for e in witness["events"]}
        changed = {event_id for event_id in old.keys() | new.keys() if old.get(event_id) != new.get(event_id)}
        if set(witness["changed_event_ids"]) != changed:
            raise ValueError("Incorrect changed-event claim")
    return {"dependency": witness.get("dependency", "combined_history"), "required_role": required}


def validate_case(case):
    boards = replay(case)
    events = case["events"]
    for count in case.get("checkpoints", []):
        if not 0 < count < len(events):
            raise ValueError("Checkpoint outside trajectory")
        replay(case, count)
    result = {"id": case["id"], "events": len(events), "games": len(boards),
              "committed_plies": sum(len(e.get("moves", [])) for e in events if e["kind"] == "COMMIT"),
              "event_kinds": dict(Counter(e["kind"] for e in events)), "legal_replay": True}
    if case["query"]["kind"] == "state":
        result["gold"] = gold_answer(case, boards)
    views = case.get("private_views")
    if views:
        _validate_views(case)
        metadata = case.get("metadata", {})
        witnesses = metadata.get("witnesses")
        if witnesses is None:
            witnesses = [metadata["witness"]] if metadata.get("witness") else []
        if not isinstance(witnesses, list) or any(not isinstance(w, dict) for w in witnesses):
            raise ValueError("Witnesses must be a list of counterfactual cases")
        if witnesses:
            verified = [_verify_witness(case, witness) for witness in witnesses]
            result["communication_witness_verified"] = True
            result["communication_witnesses_verified"] = verified
            result["indispensable_roles_verified"] = sorted({w["required_role"] for w in verified
                                                            if w["required_role"] is not None})
    return result
