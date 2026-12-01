"""Build the pilot or run a specified paired intervention on a local model."""
from blindchess_paths import REPO, dataset
import argparse
import asyncio
from collections import Counter
from copy import deepcopy
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import random
import threading
import time

from blindchess_pilot.local_runtime import local_endpoint
from blindchess_v2 import adapters
from blindchess_v2.budget import AuditedBackend, BudgetConfig, BudgetError, LlamaInspector
from blindchess_v2.core import gold_answer, msg
from . import dialogue, ladder, plans
from .calibrate import WEIGHTS
from .contract import SchemaEndpoint, object_schema
from .session_agents import adapter_versions, make_agent
from .sessions import ProtocolError, SessionGroup


ROOT = Path(__file__).resolve().parent
DATA = dataset("v3")
BUDGET = BudgetConfig(context_tokens=16384, output_tokens=512, max_calls=192,
                      total_tokens=1048576, note_bytes=4096, note_retries=0)
PLAN_CONDITIONS = plans.CONDITIONS
SEED = 20261125


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")


def freeze(path, data):
    if path.exists():
        if path.read_bytes() != data:
            raise ValueError(f"Existing artifact differs: {path}. Build into a fresh directory.")
    else:
        path.write_bytes(data)


def build(directory):
    cases = ladder.build_cases() + plans.build_cases()
    if len(cases) != len({c["id"] for c in cases}):
        raise ValueError("Duplicate case ID")
    rows = []
    for case in cases:
        if case["domain"] == "planning":
            features = plans.audit_case(case)
        else:
            events = case["events"]
            features = {"games": len(case["initial_fens"]), "event_count": len(events),
                        "event_kinds": dict(Counter(e["kind"] for e in events)),
                        "target": case["target"], "pair_id": case["pair_id"], "world": case["world"],
                        "expected": gold_answer(case, ladder.boards_at(case)),
                        "checkpoint_note_bytes": [
                            len(dialogue.checkpoint_state(case, i).encode("utf-8")) for i in case["checkpoints"]]}
        rows.append({"id": case["id"], "level": case["level"], "domain": case["domain"], "features": features})
    corpus = b"".join(json_bytes(c) + b"\n" for c in cases)
    manifest = {"scope": "development_design_pilot", "cases": len(cases), "seed": SEED,
                "domains": dict(Counter(c["domain"] for c in cases)), "by_level": dict(Counter(c["level"] for c in cases)),
                "sha256": sha256(corpus).hexdigest(), "audit": rows}
    directory.mkdir(parents=True, exist_ok=True)
    freeze(directory / "cases.jsonl", corpus)
    freeze(directory / "manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8"))
    print(json.dumps({k: v for k, v in manifest.items() if k != "audit"}))


def model_callback(name, endpoint, ledger, calls, actor):
    def generate(messages, schema, role):
        calls.append({"actor": actor, "adapter": name, "role": role, "messages": messages, "schema": schema})
        with endpoint.use_schema(schema):
            return ledger(messages)

    def ask(messages, schema):
        if name == "bare":
            return generate(messages, schema, "submit")[0]
        if name == "reference":
            review = [dict(m) for m in messages]
            review[-1]["content"] += "\nBefore submitting, briefly check the relevant facts and choices. Write a working note."
            note = generate(review, None, "review")[0]
            return generate([*messages, msg("assistant", note), msg("user", "Now submit the requested JSON.")],
                            schema, "submit")[0]
        if name == "smolagents":
            wrapper = object_schema({"name": {"type": "string", "enum": ["final_answer"]},
                                     "arguments": object_schema({"answer": schema})})
            return adapters.decide(name, messages, lambda wire: generate(wire, wrapper, "toolcalling-player"), [])
        if name == "autogen":
            def team_ask(role, wire):
                return generate(wire, schema if role == "captain" else None, role)[0]
            return asyncio.run(adapters._team(messages, team_ask, "Submit the final answer for this request:\n"
                                              + messages[-1]["content"]))
        raise ValueError(name)
    return ask


def load_suite(directory):
    raw = (directory / "cases.jsonl").read_bytes()
    manifest = json.loads((directory / "manifest.json").read_bytes())
    if sha256(raw).hexdigest() != manifest["sha256"]:
        raise ValueError("Frozen corpus hash mismatch")
    return [json.loads(line) for line in raw.splitlines()], manifest


def persistent_group(episode_id, agent, receiver, endpoint, ledger, calls):
    """All sessions, including forked teams, share this episode's backend ledger."""
    dispatch_lock = threading.RLock()

    def factory(session_id, actor):
        name = agent if actor == "primary" else receiver

        def generate(messages, schema, role):
            # Keep the audit association atomic when collaborators use threads.
            with dispatch_lock:
                entry = {"session_id": session_id, "actor": actor, "adapter": name,
                         "role": role, "messages": deepcopy(messages), "schema": deepcopy(schema),
                         "ledger_attempt": len(ledger.records) + 1, "status": "running"}
                calls.append(entry)
                started = time.monotonic()
                try:
                    with endpoint.use_schema(schema):
                        raw, usage, finish = ledger(messages)
                    entry.update(status="completed", raw=raw, usage=usage, finish_reason=finish)
                    return raw
                except Exception as exc:
                    entry.update(status="error", error=getattr(exc, "code", type(exc).__name__),
                                 message=str(exc))
                    raise
                finally:
                    entry["seconds"] = round(time.monotonic() - started, 4)

        return make_agent(name, generate)

    return SessionGroup(factory, episode_id)


def execute_episode(case, mode, agent, receiver, endpoint, ledger, runtime="legacy"):
    """Run the normal task entry with a selectable, explicitly logged lifecycle."""
    if runtime not in ("legacy", "persistent"):
        raise ValueError(runtime)
    calls = []
    group = None
    result = {}
    try:
        if runtime == "persistent":
            group = persistent_group(case["id"] + ":" + mode, agent, receiver, endpoint, ledger, calls)
            primary, recipient = group.open("primary"), group.open("receiver")
        else:
            primary = model_callback(agent, endpoint, ledger, calls, "primary")
            recipient = model_callback(receiver, endpoint, ledger, calls, "receiver")
        engine = plans if case["domain"] == "planning" else dialogue
        result = engine.run_episode(case, primary, condition=mode, receiver=recipient)
        result.setdefault("status", "completed")
    except BudgetError as exc:
        result = {**getattr(exc, "partial_result", {}), "status": "budget_or_interface_error",
                  "error": exc.code, "passed": False}
    except ProtocolError as exc:
        result = {**getattr(exc, "partial_result", {}), "status": "agent_protocol_error",
                  "error": exc.code, "message": str(exc), "passed": False}
    except Exception as exc:
        result = {**getattr(exc, "partial_result", {}), "status": "agent_runtime_error",
                  "error": type(exc).__name__, "message": str(exc), "passed": False}
    finally:
        if group is not None:
            try:
                group.close()
            except Exception as exc:
                result.update(passed=False, cleanup_error=str(exc))
                if result.get("status", "completed") == "completed":
                    result["status"] = "agent_runtime_error"
    if result.get("protocol_error"):
        result["status"] = "note_budget" if result["protocol_error"] == "note_byte_budget" else "protocol_error"
    result.update(model_calls=calls, session_events=group.events if group is not None else [])
    return result


def schedule(cases, ids, levels, conditions):
    if ids and set(ids) - {c["id"] for c in cases}:
        raise ValueError("Unknown case ID")
    selected = [c for c in cases if (not ids or c["id"] in ids) and (not levels or c["level"] in levels)]
    jobs = [(c, mode) for c in selected for mode in conditions
            if mode in (PLAN_CONDITIONS if c["domain"] == "planning" else dialogue.CONDITIONS)]
    if not jobs or {mode for _, mode in jobs} != set(conditions):
        raise ValueError("No compatible cases for at least one requested condition")
    if len({(c["id"], mode) for c, mode in jobs}) != len(jobs):
        raise ValueError("Duplicate job")
    random.Random(SEED).shuffle(jobs)
    return jobs


def measure(args):
    cases, manifest = load_suite(args.data)
    jobs = schedule(cases, args.ids, args.levels, args.conditions)
    if args.dry_run:
        print(json.dumps({"jobs": [[c["id"], mode] for c, mode in jobs], "runtime": args.runtime,
                          "agent": args.agent, "receiver": args.receiver or args.agent,
                          "budget_per_episode": asdict(BUDGET)}, indent=2))
        return
    if args.out is None or args.out.exists():
        raise ValueError("A new --out path is required")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with local_endpoint(WEIGHTS[args.model], True, 1, "Vulkan1", context_per_slot=BUDGET.context_tokens) as (base, model):
        inspector = LlamaInspector(base)
        runtime = inspector.verify_context(BUDGET.context_tokens, 1)
        endpoint = SchemaEndpoint(base, model)
        cfg = {"agent": args.agent, "receiver": args.receiver or args.agent, "model": model, "runtime": runtime,
               "agent_runtime": args.runtime,
               "session_protocol_version": 1 if args.runtime == "persistent" else None,
               "adapter_versions": adapter_versions(),
               "source_hashes": {p.name: sha256(p.read_bytes()).hexdigest() for p in ROOT.glob("*.py")
                                 if not p.name.startswith("test_") and p.name != "report.py"},
               "cases_sha256": manifest["sha256"], "budget": asdict(BUDGET), "seed": SEED, "temperature": 0,
               "server_seed": 42, "device": "Vulkan1", "candidate_tools": []}
        with args.out.open("x", encoding="utf-8") as out:
            for case, mode in jobs:
                ledger = AuditedBackend(endpoint, BUDGET, inspector.count_prompt_tokens)
                result = execute_episode(case, mode, args.agent, args.receiver or args.agent,
                                         endpoint, ledger, args.runtime)
                result.update(case=case["id"], domain=case["domain"], level=case["level"], condition=mode,
                              config=cfg, budget=ledger.snapshot())
                out.write(json.dumps(result, ensure_ascii=False) + "\n")
                out.flush()
                print(case["id"], mode, result["status"], result["passed"], ledger.calls, flush=True)
                if ledger.failure:
                    raise RuntimeError(f"Stopped after recorded endpoint/accounting error: {ledger.failure}")
                if result["status"] == "agent_runtime_error" or result.get("cleanup_error"):
                    raise RuntimeError("Stopped after recorded agent runtime error")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    builder = commands.add_parser("build")
    builder.add_argument("--data", type=Path, default=DATA)
    runner = commands.add_parser("run")
    runner.add_argument("--data", type=Path, default=DATA)
    runner.add_argument("--ids", nargs="+")
    runner.add_argument("--levels", nargs="+", type=int, choices=range(1, 5))
    runner.add_argument("--conditions", nargs="+", required=True, choices=sorted(set(PLAN_CONDITIONS + dialogue.CONDITIONS)))
    runner.add_argument("--model", choices=WEIGHTS, default="q3")
    runner.add_argument("--agent", choices=adapters.NAMES, default="bare")
    runner.add_argument("--receiver", choices=adapters.NAMES)
    runner.add_argument("--runtime", choices=("legacy", "persistent"), default="legacy",
                        help="Persistent sessions keep agent-private state between event turns.")
    runner.add_argument("--out", type=Path)
    runner.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    build(args.data) if args.action == "build" else measure(args)


if __name__ == "__main__":
    main()
