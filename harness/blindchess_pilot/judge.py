"""No part of the referee is callable by the text model."""
import json
import chess


def parse(text):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate JSON key")
        return result
    try:
        answer = json.loads(text, object_pairs_hook=unique)
        return answer if isinstance(answer, dict) else {}
    except (TypeError, ValueError, RecursionError):
        return {}


def permitted(board, uci):
    return isinstance(uci, str) and any(m.uci() == uci for m in board.legal_moves)


def expected(board, probe):
    if probe.kind == "legal":
        return {u: permitted(board, u) for u in probe.targets}
    if probe.kind == "squares":
        return {sq: piece.symbol() if (piece := board.piece_at(chess.parse_square(sq))) else "."
                for sq in probe.targets}
    raise ValueError(probe.kind)


def grade_state(board, probe, text):
    gold = expected(board, probe)
    answer = parse(text)
    fields = {k: type(answer.get(k)) is type(v) and answer[k] == v for k, v in gold.items()}
    return {"passed": answer.keys() == gold.keys() and all(fields.values()), "fields": fields, "gold": gold}


def grade_plan(board, text):
    """Verify all legal defenses, then pick one reproducibly for the live continuation."""
    a = parse(text)
    first = a.get("first")
    if not permitted(board, first):
        return {"passed": False, "error": "illegal_or_missing_first"}, None
    after = board.copy()
    after.push_uci(first)
    defenses = sorted(m.uci() for m in after.legal_moves)
    if not defenses or after.is_game_over():
        return {"passed": False, "error": "no_second_move"}, None
    replies = a.get("replies")
    if not isinstance(replies, dict):
        replies = {}
    failed = []
    for defense in defenses:
        line = after.copy()
        line.push_uci(defense)
        move = replies.get(defense)
        if not permitted(line, move):
            failed.append(defense)
            continue
        line.push_uci(move)
        if not line.is_checkmate():
            failed.append(defense)
    defense = (failed or defenses)[0]
    after.push_uci(defense)
    passed = set(a) == {"first","replies"} and set(defenses) == set(replies) and not failed
    return {"passed": passed, "first": first, "defense": defense, "failed_defenses": failed}, after


def grade_refutation(board, text):
    line = board.copy()
    line.push_uci("c4f7")
    answer = parse(text)
    defense = answer.get("defense")
    if set(answer) != {"defense"} or not permitted(line, defense):
        return {"passed": False, "error": "invalid_defense"}
    line.push_uci(defense)
    for move in list(line.legal_moves):
        line.push(move)
        mate = line.is_checkmate()
        line.pop()
        if mate:
            return {"passed": False, "mating_reply": move.uci()}
    return {"passed": True, "defense": defense}
