"""Freeze and run the exact representative-agent development matrix."""
import argparse
from collections import defaultdict
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import random

from blindchess_pilot.local_runtime import local_endpoint
from blindchess_v2.budget import AuditedBackend, LlamaInspector
from . import plans
from .calibrate import WEIGHTS
from .contract import SchemaEndpoint
from .run import BUDGET, DATA, ROOT, SEED, execute_episode, freeze, load_suite
from .session_agents import adapter_versions


SYSTEMS = ("bare", "reference", "smolagents", "autogen")
INTERNAL_CALLS = {"bare": 1, "reference": 4, "smolagents": 3, "autogen": 2}
DEFAULT_OUT = ROOT / "validation" / "agent_representative"


def source_hashes():
    sources = [p for p in ROOT.glob("*.py")
               if not p.name.startswith("test_") and p.name not in ("report.py", "representative_report.py")]
    sources += [ROOT.parent / "blindchess_v2" / name for name in ("budget.py", "core.py", "adapters.py")]
    sources += [ROOT.parent / "blindchess_pilot" / name for name in ("local_runtime.py", "model.py")]
    return {str(p.relative_to(ROOT.parent)).replace("\\", "/"): sha256(p.read_bytes()).hexdigest()
            for p in sorted(sources)}


def make_jobs(cases):
    lookup = {c["id"]: c for c in cases}
    jobs = []

    def add(cid, condition, agent, scenario, receiver=None):
        case = lookup[cid]
        recipient = receiver or agent
        if case["domain"] == "planning":
            # given_plan adds supplied material, while avoiding a generated root.
            # Retain an extra two requests as a conservative public scheduling cap.
            requests = plans.audit_case(case)["max_calls"] + (2 if condition == "given_plan" else 0)
        else:
            requests = 1 if condition == "gold" else len(case["events"]) + 1
            if condition in ("retain_note", "summary", "gold_memory", "handoff"):
                requests += 1
        calls = requests * INTERNAL_CALLS[agent]
        if condition == "handoff":
            before = case["checkpoints"][0] + 1
            calls = before * INTERNAL_CALLS[agent] + (requests - before) * INTERNAL_CALLS[recipient]
        jobs.append({"job_id": f"{scenario}:{cid}:{condition}:{agent}:{recipient}",
                     "case": cid, "condition": condition, "agent": agent, "receiver": recipient,
                     "scenario": scenario, "max_environment_calls": requests, "max_model_calls": calls})

    for world in (0, 1):
        for agent in SYSTEMS:
            for condition in ("gold", "stream"):
                add(f"rook_return-L1-w{world}", condition, agent, "continuous_state")
        for agent in SYSTEMS[1:]:
            for condition in ("retain_note", "summary", "gold_memory"):
                add(f"adopt_king_line-L2-w{world}", condition, agent, "memory")
        for receiver in ("smolagents", "autogen"):
            add(f"adopt_king_line-L2-w{world}", "handoff", "reference", "cross_handoff", receiver)
    for agent in SYSTEMS:
        for condition in ("full", "gold", "given_plan"):
            add("plan-l3-queen-block", condition, agent, "branch_planning")

    blocks = defaultdict(list)
    for job in jobs:
        case = lookup[job["case"]]
        key = (case.get("pair_id") or case["id"], job["condition"], job["agent"], job["receiver"])
        blocks[key].append(job)
    rng = random.Random(SEED)
    ordered = list(blocks.values())
    rng.shuffle(ordered)
    for block in ordered:
        rng.shuffle(block)
    return [job for block in ordered for job in block]


def manifest_for(directory, model):
    cases, corpus = load_suite(DATA)
    jobs = make_jobs(cases)
    if len(jobs) != 50 or len({j["job_id"] for j in jobs}) != 50:
        raise ValueError("Representative matrix must contain exactly 50 unique jobs")
    if max(j["max_model_calls"] for j in jobs) > BUDGET.max_calls:
        raise ValueError("Per-episode call budget cannot accommodate a scheduled job")
    protocol = directory / "protocol.md"
    return {"version": 1, "scope": "representative_agent_development", "model": model,
            "weights": WEIGHTS[model], "budget": asdict(BUDGET), "seed": SEED,
            "temperature": 0, "server_seed": 42, "device": "Vulkan1",
            "cases_sha256": corpus["sha256"], "source_hashes": source_hashes(),
            "adapter_versions": adapter_versions(), "reference_workflow_version": 2,
            "protocol_sha256": sha256(protocol.read_bytes()).hexdigest(),
            "max_model_calls": sum(j["max_model_calls"] for j in jobs), "jobs": jobs}


def run(directory, manifest):
    expected = manifest_for(directory, manifest["model"])
    if manifest != expected:
        raise ValueError("Source, protocol, environment or scheduling differs from the frozen manifest")
    cases, _ = load_suite(DATA)
    lookup = {c["id"]: c for c in cases}
    digest = sha256((directory / "manifest.json").read_bytes()).hexdigest()
    output = directory / "results.jsonl"
    completed = {}
    if output.exists():
        for line in output.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            key = row["job_id"]
            if key in completed or row["config"].get("manifest_sha256") != digest:
                raise ValueError("Duplicate or incompatible saved job")
            completed[key] = row
    scheduled = {j["job_id"] for j in manifest["jobs"]}
    if set(completed) - scheduled:
        raise ValueError("Results contain an unscheduled job")
    pending = [j for j in manifest["jobs"] if j["job_id"] not in completed]
    if not pending:
        print("All 50 scheduled episodes are already recorded.")
        return
    with local_endpoint(manifest["weights"], True, 1, manifest["device"], BUDGET.context_tokens) as (base, model):
        inspector = LlamaInspector(base)
        runtime = inspector.verify_context(BUDGET.context_tokens, 1)
        endpoint = SchemaEndpoint(base, model)
        with output.open("a", encoding="utf-8") as out:
            for job in pending:
                case = lookup[job["case"]]
                ledger = AuditedBackend(endpoint, BUDGET, inspector.count_prompt_tokens)
                result = execute_episode(case, job["condition"], job["agent"], job["receiver"],
                                         endpoint, ledger, "persistent")
                config = {"agent": job["agent"], "receiver": job["receiver"], "model": model,
                          "agent_runtime": "persistent", "session_protocol_version": 1,
                          "reference_workflow_version": 2, "runtime": runtime,
                          "source_hashes": manifest["source_hashes"], "cases_sha256": manifest["cases_sha256"],
                          "adapter_versions": manifest["adapter_versions"], "budget": manifest["budget"],
                          "seed": SEED, "temperature": 0, "server_seed": 42,
                          "device": manifest["device"], "candidate_tools": [], "manifest_sha256": digest}
                result.update(job_id=job["job_id"], scenario=job["scenario"], case=case["id"],
                              condition=job["condition"], domain=case["domain"], level=case["level"],
                              config=config, budget=ledger.snapshot())
                out.write(json.dumps(result, ensure_ascii=False) + "\n")
                out.flush()
                print(job["job_id"], result["status"], result["passed"], ledger.calls,
                      ledger.consumed_tokens, flush=True)
                if ledger.failure or result["status"] == "agent_runtime_error" or result.get("cleanup_error"):
                    raise RuntimeError("Recorded infrastructure failure; inspect it before resuming")
                if ledger.calls > job["max_model_calls"]:
                    raise RuntimeError("Recorded calls exceed the frozen scheduling bound")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("freeze", "run"))
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--model", choices=WEIGHTS, default="q3")
    args = parser.parse_args()
    if args.action == "freeze":
        manifest = manifest_for(args.out, args.model)
        freeze(args.out / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
        print(json.dumps({"episodes": len(manifest["jobs"]), "max_model_calls": manifest["max_model_calls"],
                          "model": manifest["model"]}))
    else:
        run(args.out, json.loads((args.out / "manifest.json").read_bytes()))


if __name__ == "__main__":
    main()
