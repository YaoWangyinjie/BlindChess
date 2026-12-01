"""Runs paired question episodes and capped live games over the text-only boundary."""
import chess
from blindchess_pilot.agents import decide
from blindchess_pilot.judge import grade_plan, grade_refutation, grade_state, parse, permitted
from blindchess_pilot.model import Calls, msg
from blindchess_pilot.tasks import Probe, boards_after

NOTE_LIMIT = 256
NOTE = f"Write a handoff note in at most {NOTE_LIMIT} characters for someone continuing all active games."
MOVE = 'Play one legal move now. Return {"move":"UCI"}.'
START = "All games start from the standard initial position."


def ask(record, backend, player, history, prompt, phase):
    history.append(msg("user", prompt))
    calls = Calls(backend)
    turn = dict(phase=phase, agent=player, calls=calls.log)
    record["turns"].append(turn)
    try:
        answer = decide(player, list(history), calls)
        if calls.failure:
            raise RuntimeError(calls.failure)
        if not isinstance(answer, str):
            raise TypeError("Candidate must submit text")
        turn["answer"] = answer
        history.append(msg("assistant", answer))
        return answer
    except Exception as exc:
        turn["error"] = str(exc)
        raise


def updates(history, events):
    for event in events:
        history.append(msg("user", event.render()))


def episode(case, player, backend, condition="full", sender="reference"):
    record = dict(case=case.name, family=case.family, agent=player, condition=condition, turns=[])
    history = [msg("user", START)]
    prefix_player = sender if condition == "handoff" else player
    record["prefix_agent"] = prefix_player
    before = boards_after(case.before)["A"]
    current = boards_after(case.before + case.after)["A"]
    try:
        updates(history, case.before)
        initial = Probe("squares", ("f3", "e5"))
        reply = ask(record, backend, prefix_player, history, initial.prompt(), "checkpoint")
        record["checkpoint"] = grade_state(before, initial, reply)
        if condition in {"summary","handoff"}:
            note = ask(record, backend, prefix_player, history, NOTE, "memory")
            record["note_truncated"] = len(note) > NOTE_LIMIT
            history = [msg("user", START + "\nPrior player's note:\n" + note[:NOTE_LIMIT])]
        elif condition != "full":
            raise ValueError(condition)
        updates(history, case.after)
        reply = ask(record, backend, player, history, case.probe.prompt(), "probe")
        if case.probe.kind == "plan":
            plan, after = grade_plan(current, reply)
            record["plan"] = plan
            mated = False
            if after is not None:
                action = ask(record, backend, player, history,
                             f"COMMIT [A] {plan['first']} {plan['defense']}\n{MOVE}", "execute")
                obj = parse(action)
                if set(obj) == {"move"} and permitted(after, obj["move"]):
                    after.push_uci(obj["move"])
                    mated = after.is_checkmate()
            record.update(executed_mate=mated, passed=plan["passed"] and mated)
        elif case.probe.kind == "refute":
            record["refutation"] = grade_refutation(current, reply)
            record["passed"] = record["refutation"]["passed"]
        else:
            record["state"] = grade_state(current, case.probe, reply)
            record["passed"] = record["state"]["passed"]
        record["status"] = "scored"
    except Exception as exc:
        record.update(status="runtime_error", error=f"{type(exc).__name__}: {exc}")
    return record


def match(white, black, backend, max_plies=12):
    board = chess.Board()
    seats = ["white", "black"]
    players = [white, black]
    histories = [[msg("user", f"{START} You play {color} in game A.")] for color in seats]
    record = dict(white=white, black=black, max_plies=max_plies, turns=[], moves=[])
    for ply in range(max_plies):
        seat = ply % 2
        try:
            reply = ask(record, backend, players[seat], histories[seat], MOVE, f"{seats[seat]}-{ply+1}")
        except Exception as exc:
            return dict(record, status="runtime_error", error=str(exc))
        obj = parse(reply)
        if set(obj) != {"move"} or not permitted(board, obj["move"]):
            return dict(record, status="forfeit", loser=seats[seat], reason="invalid_submission")
        uci = obj["move"]
        board.push_uci(uci)
        record["moves"].append(uci)
        for history in histories:
            history.append(msg("user", "COMMIT [A] " + uci))
        if (outcome := board.outcome(claim_draw=False)) is not None:
            return dict(record, status="terminal", result=outcome.result(), reason=outcome.termination.name)
    return dict(record, status="ply_cap")
