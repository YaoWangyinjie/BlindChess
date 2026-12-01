"""Freeze or measure the two-pair post-hoc single-field entry diagnostic."""
from blindchess_paths import REPO, dataset
import argparse
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import random

import chess

from blindchess_pilot.local_runtime import local_endpoint
from blindchess_v2.budget import AuditedBackend, BudgetError, LlamaInspector
from blindchess_v2.core import msg, strict_object
from blindchess_v2.foundations_cases import position_facts
from blindchess_v3.calibrate import WEIGHTS
from blindchess_v3.contract import BOOL, SchemaEndpoint, object_schema, response_instruction
from blindchess_v3.ladder import boards_at, public_event
from blindchess_v3.run import BUDGET, SEED, freeze, model_callback

ROOT = Path(__file__).resolve().parent
SCHEMA = object_schema({"answer": BOOL})
CONTRACT = "\n" + response_instruction(SCHEMA)
SYSTEM = ("Use only the conversation. Standard chess. COMMIT plays a move. ANALYSIS only proposes a line. "
          "A named COMMIT plays that game's current named proposal. Use no code, external tools, or chess engine.")
PROBE = "Is it Black's turn now?" + CONTRACT


def generate_cases():
    rows = []
    for world in (0, 1):
        pawn = ("e2e4", "d2d4")[world]
        knight = ("b1a3", "b1c3")[world]
        for family, fen, square, events in (
            ("pawn", "7k/7p/8/8/8/8/3PP3/K7 w - - 0 1", "e4",
             [{"kind": "COMMIT", "moves": [pawn]}, {"kind": "COMMIT", "moves": ["h7h6"]}]),
            ("proposal", "7k/7p/8/8/8/8/P7/1N5K w - - 0 1", "c3",
             [{"kind": "ANALYSIS", "proposal_id": "Pear", "moves": [knight]},
              {"kind": "COMMIT", "public_ref": "Pear", "moves": [knight]}]),
        ):
            case = {"id": f"entry-{family}-{world}", "family": family, "world": world,
                    "initial_fens": {"A": fen}, "events": [dict(e, game="A") for e in events], "square": square}
            # Full replay validates both proposals and their actual adoption.
            boards_at(case)
            rows.append(case)
    return rows


def truth(case):
    return boards_at(case)["A"].piece_at(chess.parse_square(case["square"])) is not None


def grade(raw, expected):
    try:
        value = strict_object(raw)
        valid = set(value) == {"answer"} and type(value["answer"]) is bool
    except (ValueError, TypeError):
        value, valid = {}, False
    return {"expected": expected, "format_valid": valid, "passed": valid and value["answer"] == expected}


def play(case, mode, ask):
    history = [msg("system", SYSTEM)]
    trace = []
    def step(text, expected, label):
        history.append(msg("user", text))
        raw = ask(history.copy(), SCHEMA)
        history.append(msg("assistant", raw))
        trace.append({"stage": label, "raw": raw, **grade(raw, expected)})

    ending = f"Is square {case['square']} currently occupied by any chess piece?" + CONTRACT
    if mode == "online":
        start = position_facts(boards_at(case, 0)["A"])
        for index, event in enumerate(case["events"], 1):
            text = (start + "\n" if index == 1 else "") + public_event(event) + "\n" + PROBE
            step(text, boards_at(case, index)["A"].turn == chess.BLACK, "update")
        step(ending, truth(case), "final")
    else:
        step(position_facts(boards_at(case)["A"]) + "\n" + ending, truth(case), "final")
    return trace


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2).encode("utf-8")


def frozen(action):
    cases = generate_cases()
    for fam in ("pawn", "proposal"):
        a, b = (c for c in cases if c["family"] == fam)
        assert a["square"] == b["square"] and a["initial_fens"] == b["initial_fens"] and truth(a) != truth(b)
        assert public_event(a["events"][-1]) == public_event(b["events"][-1])
    schedule = [(case["id"], mode) for case in cases for mode in ("gold", "online")]
    random.Random(SEED).shuffle(schedule)
    # The frozen lookup includes the evaluator-only keys; the wire is rendered separately.
    source = [Path(__file__), REPO / "guides/history/blindchess_v3/entry/protocol.md", ROOT.parent / "contract.py", ROOT.parent / "ladder.py",
              ROOT.parent / "run.py", ROOT.parents[1] / "blindchess_v2/foundations_cases.py"]
    manifest = {"cases": cases, "schedule": schedule,
                "frozen_sources": {str(p.relative_to(ROOT.parents[1])): sha256(p.read_bytes()).hexdigest() for p in source}}
    manifest_path = ROOT / "manifest.json"
    if action == "freeze":
        freeze(manifest_path, encode(manifest))
    if manifest_path.read_bytes() != encode(manifest):
        raise ValueError("Entry source, protocol or corpus differs from the frozen diagnostic")
    return {c["id"]: c for c in cases}, schedule, sha256(manifest_path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["freeze", "run"])
    parser.add_argument("--out", type=Path, default=ROOT / "q3.jsonl")
    args = parser.parse_args()
    cases, schedule, digest = frozen(args.action)
    if args.action == "freeze":
        print(digest)
        return
    if args.out.exists():
        raise FileExistsError(args.out)
    weights = WEIGHTS["q3"]
    with local_endpoint(weights, True, 1, "Vulkan1", BUDGET.context_tokens) as (base, model):
        inspector = LlamaInspector(base)
        runtime = inspector.verify_context(BUDGET.context_tokens, 1)
        endpoint = SchemaEndpoint(base, model)
        config = {"model": model, "weights": weights, "runtime": runtime, "budgets": asdict(BUDGET),
                  "manifest_sha256": digest, "temperature": 0, "server_seed": 42, "candidate_tools": []}
        with args.out.open("x", encoding="utf-8") as out:
            for cid, mode in schedule:
                ledger = AuditedBackend(endpoint, BUDGET, inspector.count_prompt_tokens)
                calls = []
                ask = model_callback("bare", endpoint, ledger, calls, "candidate")
                try:
                    trace = play(cases[cid], mode, ask)
                    result = {"status": "completed", "trace": trace, "passed": trace[-1]["passed"]}
                except BudgetError as exc:
                    result = {"status": "runtime_or_budget_error", "error": exc.code, "passed": False}
                result.update(case=cid, condition=mode, config=config, calls=calls, budget=ledger.snapshot())
                out.write(json.dumps(result) + "\n")
                out.flush()
                print(cid, mode, result["status"], result["passed"], flush=True)
                if result["status"] != "completed":
                    raise RuntimeError("Recorded entry runtime/budget failure")


if __name__ == "__main__":
    main()
