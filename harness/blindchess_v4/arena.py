"""Persistent self-play and cross-play using only public committed moves."""
from __future__ import annotations

import argparse
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import random
import re

import chess

from blindchess_v2.budget import AuditedBackend, BudgetError, LlamaInspector
from blindchess_v2.core import msg, strict_object
from blindchess_v3.contract import MOVE, SchemaEndpoint, object_schema, response_instruction
from blindchess_v3.run import persistent_group
from blindchess_v3.session_agents import adapter_versions
from blindchess_v3.sessions import ProtocolError
from . import runtime
from .protocol import BUDGET, PIECE_RULES, STANDARD_START
from .run import SYSTEMS, effective_budget, source_hashes


SCHEMA = object_schema({"move": MOVE})
RULES = ("Play standard chess using only this conversation. Execute no code and use no tools, "
         "chess engines or external search. Only COMMIT changes the position. "
         "Submit one legal move when asked. An invalid submission ends the game as a forfeit. "
         "Automatic game endings apply. Draw claims and resignation are unavailable. "
         + PIECE_RULES + " " + STANDARD_START)
PROTOCOL = "blindchess-persistent-arena-v1"


def opening_board(moves):
    if not isinstance(moves, list) or any(not isinstance(m, str) for m in moves):
        raise ValueError("An opening must be a list of UCI moves")
    board = chess.Board()
    for uci in moves:
        if board.is_game_over(claim_draw=False):
            raise ValueError("Opening continues after a terminal position")
        move = chess.Move.from_uci(uci)
        if move not in board.legal_moves:
            raise ValueError("Illegal opening move: " + uci)
        board.push(move)
    return board


def schedule(openings, agents, seed=20261129):
    if not openings or not agents or len(agents) != len(set(agents)):
        raise ValueError("Nonempty openings and unique agents are required")
    if set(agents) - set(SYSTEMS) or len({o["id"] for o in openings}) != len(openings):
        raise ValueError("Unknown agent or duplicate opening ID")
    positions = set()
    for opening in openings:
        board = opening_board(opening["moves"])
        if not isinstance(opening["id"], str) or not opening["id"]:
            raise ValueError("Opening IDs must be nonempty strings")
        if board.is_game_over(claim_draw=False):
            raise ValueError("Scheduled openings must be nonterminal")
        # Position repetitions remain related even when reached by transposition.
        key = " ".join(board.fen().split()[:4])
        if key in positions:
            raise ValueError("Opening positions must be distinct within a schedule")
        positions.add(key)
    jobs = [{"id": f"game-{index:05d}", "opening": opening["id"],
             "moves": opening["moves"], "white": white, "black": black,
             "kind": "self_play" if white == black else "cross_play"}
            for index, (opening, white, black) in enumerate(
                ((o, w, b) for o in openings for w in agents for b in agents), 1)]
    random.Random(seed).shuffle(jobs)
    return jobs


def play(job, endpoint, count_prompt_tokens, budget=BUDGET, max_plies=120):
    """Referee-only chess state. Each seat owns its sessions and whole-game budget."""
    if type(max_plies) is not int or max_plies < 1:
        raise ValueError("max_plies must be a positive integer")
    if job["white"] not in SYSTEMS or job["black"] not in SYSTEMS:
        raise ValueError("Unknown adapter")
    board = opening_board(job["moves"])
    result = {"job": job, "protocol": PROTOCOL, "status": "running", "result": None,
              "max_plies": max_plies, "trace": [], "moves": [], "players": {}}
    groups, players, ledgers, calls, histories = {}, {}, {}, {}, {}
    seat = None
    try:
        for color in ("white", "black"):
            calls[color] = []
            ledgers[color] = AuditedBackend(endpoint, budget, count_prompt_tokens)
            groups[color] = persistent_group(job["id"] + ":" + color, job[color], job[color],
                                             endpoint, ledgers[color], calls[color])
            players[color] = groups[color].open("primary")
            histories[color] = [msg("system", RULES), msg("user", "You play " + color + ".\n" +
                                "\n".join("COMMIT " + m for m in job["moves"]))]
        while len(result["moves"]) < max_plies:
            outcome = board.outcome(claim_draw=False)
            if outcome is not None:
                result.update(status="terminal", result=outcome.result(), reason=outcome.termination.name)
                break
            seat = "white" if board.turn else "black"
            histories[seat].append(msg("user", "Your move.\n" + response_instruction(SCHEMA)))
            raw = players[seat](histories[seat], SCHEMA)
            histories[seat].append(msg("assistant", raw))
            event = {"ply": len(result["moves"]) + 1, "seat": seat, "raw": raw,
                     "format_valid": False, "legal": False}
            result["trace"].append(event)
            try:
                answer = strict_object(raw)
                valid = (set(answer) == {"move"} and isinstance(answer["move"], str)
                         and re.fullmatch(MOVE["pattern"], answer["move"]) is not None)
            except (ValueError, TypeError):
                valid = False
            event["format_valid"] = valid
            if valid:
                move = chess.Move.from_uci(answer["move"])
                event["legal"] = move in board.legal_moves
            if not event["legal"]:
                result.update(status="forfeit", loser=seat, result="0-1" if seat == "white" else "1-0",
                              reason="illegal_move" if valid else "output_format")
                break
            board.push(move)
            result["moves"].append(move.uci())
            for history in histories.values():
                history.append(msg("user", "COMMIT " + move.uci()))
        else:
            outcome = board.outcome(claim_draw=False)
            if outcome is not None:
                result.update(status="terminal", result=outcome.result(), reason=outcome.termination.name)
            else:
                result.update(status="ply_cap", reason="max_plies")
    except BudgetError as exc:
        status = "resource_limit" if exc.code in {"call_budget", "token_budget", "context_budget"} else "infrastructure_error"
        result.update(status=status, error=exc.code, message=str(exc), interrupted_seat=seat)
    except ProtocolError as exc:
        result.update(status="agent_protocol_error", error=exc.code, message=str(exc), interrupted_seat=seat)
    except Exception as exc:
        result.update(status="infrastructure_error", error=type(exc).__name__, message=str(exc), interrupted_seat=seat)
    finally:
        for color, group in groups.items():
            try:
                group.close()
            except Exception as exc:
                result.setdefault("cleanup_errors", {})[color] = str(exc)
                result.update(status="infrastructure_error", result=None)
            result["players"][color] = {"model_calls": calls[color], "session_events": group.events,
                                        "budget": ledgers[color].snapshot()}
    result["completed_plies"] = len(result["moves"])
    return result


def measure(args):
    budget = effective_budget(args)
    if type(args.max_plies) is not int or args.max_plies < 1:
        raise ValueError("max_plies must be positive")
    openings = json.loads(args.openings.read_text(encoding="utf-8")) if args.openings else [{"id": "standard", "moves": []}]
    jobs = schedule(openings, args.agents, args.seed)
    minimum = {"bare": 1, "reference": 4, "smolagents": 1, "autogen": 2}
    required = ((args.max_plies + 1) // 2) * max(minimum[a] for a in args.agents)
    if required > budget.max_calls:
        raise ValueError(f"Configured game horizon needs at least {required} calls per seat; increase --max-calls")
    manifest = {"protocol": PROTOCOL, "model_source": runtime.specification(args),
                "sources": source_hashes(__name__ if __name__ != "__main__" else "blindchess_v4.arena"),
                "adapter_versions": adapter_versions(), "budget_per_seat": asdict(budget),
                "candidate_tools": [], "max_plies": args.max_plies, "seed": args.seed,
                "temperature": 0, "device": args.device, "jobs": jobs}
    if args.dry_run:
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
        return
    if args.out is None:
        raise ValueError("Specify a new --out file")
    manifest_path = args.out.with_suffix(args.out.suffix + ".manifest.json")
    if args.out.exists() or manifest_path.exists():
        raise FileExistsError("Output or manifest exists")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with manifest_path.open("x", encoding="utf-8") as file:
        json.dump(manifest, file, ensure_ascii=False, indent=2)
    fingerprint = sha256(manifest_path.read_bytes()).hexdigest()
    with args.out.open("x", encoding="utf-8") as file:
        with runtime.connect(manifest["model_source"], budget, args.device) as (base, model):
            inspector = LlamaInspector(base)
            properties = inspector.verify_context(budget.context_tokens, 1)
            endpoint = SchemaEndpoint(base, model, max_tokens=budget.output_tokens)
            for job in jobs:
                if source_hashes("blindchess_v4.arena") != manifest["sources"]:
                    raise RuntimeError("Source changed after manifest freeze")
                result = play(job, endpoint, inspector.count_prompt_tokens, budget, args.max_plies)
                result.update(manifest_sha256=fingerprint, model=model, runtime=properties)
                file.write(json.dumps(result, ensure_ascii=False) + "\n")
                file.flush()
                print(job["id"], result["status"], result["completed_plies"], flush=True)
                if result["status"] in {"infrastructure_error", "agent_protocol_error"}:
                    raise RuntimeError("Recorded runtime error; inspect before continuing")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    runtime.add_arguments(parser)
    parser.add_argument("--agents", nargs="+", choices=SYSTEMS, default=["reference", "smolagents", "autogen"])
    parser.add_argument("--openings", type=Path, help="JSON list of objects containing id and moves.")
    parser.add_argument("--max-plies", type=int, default=120)
    parser.add_argument("--max-calls", type=int, default=512)
    parser.add_argument("--seed", type=int, default=20261129)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    measure(parser.parse_args())


if __name__ == "__main__":
    main()
