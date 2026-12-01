"""Run version-4 environments through audited persistent native agent sessions."""
from __future__ import annotations
from blindchess_paths import REPO, dataset

import argparse
import ast
from dataclasses import asdict, replace
from hashlib import sha256
import json
from pathlib import Path
import random

from blindchess_v2.budget import AuditedBackend, BudgetError, LlamaInspector
from blindchess_v2 import foundations
from blindchess_v3.calibrate import request as foundation_request
from blindchess_v3.contract import SchemaEndpoint
from blindchess_v3.run import DATA, SEED, load_suite, persistent_group
from blindchess_v3.session_agents import adapter_versions
from blindchess_v3.sessions import ProtocolError
from . import dialogue, plans, orchestration, curriculum
from .protocol import BUDGET, VERSION, PIECE_RULES
from . import runtime as model_runtime


SYSTEMS = ("bare", "reference", "smolagents", "autogen")
WORKSPACE = Path(__file__).resolve().parents[1]


def source_hashes(root_module="blindchess_v4.run"):
    """Hash the local static import closure, including shared v3/v2 code.

    External SDK versions are recorded separately. Resolving imports from source
    avoids accidentally hashing unrelated test or relay modules in sys.modules.
    """
    pending, visited, files = [root_module], set(), set()

    def local_path(module):
        if not module.startswith(("blindchess_paths", "blindchess_v4", "blindchess_v3", "blindchess_v2", "blindchess_pilot")):
            return None
        path = WORKSPACE.joinpath(*module.split("."))
        return path.with_suffix(".py") if path.with_suffix(".py").is_file() else (
            path / "__init__.py" if (path / "__init__.py").is_file() else None)

    while pending:
        module = pending.pop()
        if module in visited:
            continue
        visited.add(module)
        path = local_path(module)
        if path is None:
            continue
        files.add(path)
        parts = module.split(".")
        for n in range(1, len(parts)):
            pending.append(".".join(parts[:n]))
        package = parts if path.name == "__init__.py" else parts[:-1]
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if isinstance(node, ast.Import):
                pending.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = ".".join(package[:len(package) - node.level + 1]) if node.level else ""
                target = ".".join(filter(None, (base, node.module)))
                if target:
                    pending.append(target)
                    pending.extend(target + "." + alias.name for alias in node.names if alias.name != "*")
    return {p.relative_to(WORKSPACE).as_posix(): sha256(p.read_bytes()).hexdigest() for p in sorted(files)}


def execute_episode(case, mode, agent, receiver, endpoint, ledger):
    """Use v4 task engines and v3 persistent SDK sessions with one shared ledger."""
    if agent not in SYSTEMS or receiver not in SYSTEMS:
        raise ValueError("Unknown agent adapter")
    calls, group, result = [], None, {}
    try:
        group = persistent_group(case["id"] + ":v4:" + mode, agent, receiver, endpoint, ledger, calls)
        primary, recipient = group.open("primary"), group.open("receiver")
        if case.get("suite") == "orchestration":
            result = orchestration.run_episode(case, primary, group, mode)
        elif case.get("suite") == "foundations":
            messages, schema = foundation_request(case)
            if case["domain"] != "facts":
                messages[0]["content"] += " " + PIECE_RULES
            raw = primary(messages, schema)
            grade = foundations.grade(case, raw, "explicit_json")
            result = {"raw": raw, "grade": grade, "passed": grade["passed"]}
        else:
            engine = plans if case["domain"] == "planning" else dialogue
            result = engine.run_episode(case, primary, condition=mode, receiver=recipient)
        result.setdefault("status", "completed")
    except BudgetError as exc:
        result = {**getattr(exc, "partial_result", {}), "status": "budget_or_interface_error",
                  "error": exc.code, "message": str(exc), "passed": False}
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
    result.update(model_calls=calls, session_events=group.events if group is not None else [])
    return result


def schedule(cases, ids, conditions):
    if ids and set(ids) - {c["id"] for c in cases}:
        raise ValueError("Unknown case ID")
    selected = [c for c in cases if not ids or c["id"] in ids]
    jobs = [(case, mode) for case in selected for mode in conditions
            if mode in (orchestration.CONDITIONS if case.get("suite") == "orchestration" else
                        plans.CONDITIONS if case["domain"] == "planning" else dialogue.CONDITIONS)]
    if not jobs or {mode for _, mode in jobs} != set(conditions):
        raise ValueError("No compatible cases for at least one condition")
    if len({(case["id"], mode) for case, mode in jobs}) != len(jobs):
        raise ValueError("Duplicate job")
    random.Random(SEED).shuffle(jobs)
    return jobs


def effective_budget(args):
    names = ("max_calls", "context_tokens", "output_tokens", "total_tokens")
    return replace(BUDGET, **{name: getattr(args, name, getattr(BUDGET, name)) for name in names})


def budget_preflight(jobs, agent, receiver, budget):
    """Reject fixed state schedules that cannot complete even without retries.

    Planning can exit after a wrong root, so its full-tree bound is an estimate,
    never a guaranteed minimum. These checks are private scheduling metadata.
    """
    minimum = {"bare": 1, "reference": 4, "smolagents": 1, "autogen": 2}
    maximum = {"bare": 1, "reference": 4, "smolagents": 3, "autogen": 2}
    checks, errors, warnings = [], [], []
    for case, mode in jobs:
        item = {"case": case["id"], "condition": mode, "max_calls": budget.max_calls}
        if case.get("suite") == "orchestration":
            # Adaptive routing has a bounded number of exchanges, each with its own native agent calls.
            bound = (6 * maximum[agent] + 4 * maximum[receiver]) if mode == "autonomous" else (
                maximum[agent] + (len(case["private_views"]) - 1) * maximum[receiver] if mode == "fixed" else maximum[agent])
            item.update(minimum_completion_calls=None, conservative_maximum_calls=bound,
                        configuration_adequate=None)
            if bound > budget.max_calls:
                warnings.append({"case": case["id"], "condition": mode, "code": "routing_upper_bound_exceeds_budget"})
        elif case["domain"] == "planning" and case.get("suite") != "foundations":
            bound = plans.audit_case(case)["max_calls"] * max(maximum[agent], maximum[receiver])
            item.update(minimum_completion_calls=None, conservative_maximum_calls=bound,
                        estimate_source="v3_full_tree_upper_bound", configuration_adequate=None)
            if bound > budget.max_calls:
                warnings.append({"case": case["id"], "condition": mode,
                                 "code": "planning_upper_bound_exceeds_budget",
                                 "message": "The full planning tree may exceed the call budget; the task can also end early."})
        else:
            requests = 1 if mode in ("gold", "short", "packed") else len(case["events"]) + 1
            if mode in dialogue.MEMORY:
                requests += 1
            sender_requests = requests
            receiver_requests = 0
            if mode == "handoff":
                sender_requests = case["checkpoints"][0] + 1
                receiver_requests = requests - sender_requests
            needed = sender_requests * minimum[agent] + receiver_requests * minimum[receiver]
            item.update(environment_requests=requests, sender_requests=sender_requests,
                        receiver_requests=receiver_requests, minimum_completion_calls=needed,
                        configuration_adequate=needed <= budget.max_calls)
            if needed > budget.max_calls:
                errors.append({"case": case["id"], "condition": mode,
                               "code": "configuration_budget_inadequate",
                               "minimum_completion_calls": needed, "max_calls": budget.max_calls,
                               "message": "Fixed state schedule cannot complete within this call budget, even without retries."})
        checks.append(item)
    return {"valid": not errors, "checks": checks, "errors": errors, "warnings": warnings,
            "note": "Minimum counts describe complete state episodes. Wrong answers and protocol failures may terminate earlier; they do not make an undersized configuration adequate."}


def manifest_for(args, corpus, jobs):
    budget = effective_budget(args)
    receiver = args.receiver or args.agent
    return {"protocol_version": VERSION, "scope": "v4_local_agent_development",
            "suite": getattr(args, "suite", "ladder"),
            "agent_runtime": "persistent", "agent": args.agent, "receiver": receiver,
            "model_key": args.model, "model_source": model_runtime.specification(args), "budget": asdict(budget),
            "budget_preflight": budget_preflight(jobs, args.agent, receiver, budget),
            "adapter_versions": adapter_versions(), "reference_workflow_version": 2,
            "source_hashes": source_hashes(), "cases_sha256": corpus["sha256"],
            "seed": SEED, "temperature": 0, "device": getattr(args, "device", "Vulkan1"),
            "candidate_tools": [], "jobs": [{"case": case["id"], "condition": mode} for case, mode in jobs]}


def measure(args):
    if getattr(args, "suite", "ladder") == "expanded150":
        cases, corpus = curriculum.load()
    elif getattr(args, "suite", "ladder") == "orchestration":
        path = dataset("v2", "cases.jsonl")
        source = path.read_bytes()
        frozen = json.loads(path.with_name("manifest.json").read_text(encoding="utf-8"))
        if sha256(source).hexdigest() != frozen["cases_sha256"]:
            raise ValueError("Frozen cooperation corpus hash mismatch")
        loaded = [json.loads(line) for line in source.decode("utf-8").splitlines()]
        cases = [{**case, "suite": "orchestration"} for case in loaded
                 if case["split"] == "development" and case["subtype"] == "evidence_routing"]
        corpus = {"sha256": sha256(source).hexdigest()}
    elif getattr(args, "suite", "ladder") == "foundations":
        if args.conditions != ["gold"]:
            raise ValueError("Foundation calibration supports --conditions gold")
        loaded, metadata = foundations.load_cases()
        cases = [{**case, "suite": "foundations"} for case in loaded]
        corpus = {"sha256": metadata["cases_sha256"]}
    else:
        cases, corpus = load_suite(DATA)
    for field, selection in (("level", getattr(args, "levels", None)), ("domain", getattr(args, "domains", None))):
        if selection:
            cases = [case for case in cases if case.get(field) in selection]
    jobs = schedule(cases, args.ids, args.conditions)
    manifest = manifest_for(args, corpus, jobs)
    budget = effective_budget(args)
    if args.dry_run:
        print(json.dumps(manifest, indent=2, ensure_ascii=False))
        if not manifest["budget_preflight"]["valid"]:
            raise ValueError("configuration budget inadequate; inspect budget_preflight and explicitly increase --max-calls (for L4 reference, consider 512)")
        return
    if not manifest["budget_preflight"]["valid"]:
        raise ValueError("configuration budget inadequate: " + json.dumps(manifest["budget_preflight"]["errors"]) +
                         "; explicitly increase --max-calls (for L4 reference, consider 512)")
    if args.out is None:
        raise ValueError("A new --out path is required")
    manifest_path = args.out.with_suffix(args.out.suffix + ".manifest.json")
    if args.out.exists() or manifest_path.exists():
        raise ValueError("Output or manifest already exists; choose a new --out path")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    manifest_raw = json.dumps(manifest, ensure_ascii=False, indent=2)
    with manifest_path.open("x", encoding="utf-8") as file:
        file.write(manifest_raw)
    manifest_sha = sha256(manifest_path.read_bytes()).hexdigest()
    with args.out.open("x", encoding="utf-8") as out:
        with model_runtime.connect(manifest["model_source"], budget, manifest["device"]) as (base, model):
            inspector = LlamaInspector(base)
            runtime = inspector.verify_context(budget.context_tokens, 1)
            endpoint = SchemaEndpoint(base, model, max_tokens=budget.output_tokens)
            for case, mode in jobs:
                if source_hashes() != manifest["source_hashes"]:
                    raise RuntimeError("Source changed after the run manifest was frozen")
                ledger = AuditedBackend(endpoint, budget, inspector.count_prompt_tokens)
                result = execute_episode(case, mode, args.agent, args.receiver or args.agent, endpoint, ledger)
                result.update(case=case["id"], domain=case["domain"], level=case.get("level", "calibration"), condition=mode,
                              config={**manifest, "model": model, "runtime": runtime, "manifest_sha256": manifest_sha},
                              budget=ledger.snapshot())
                out.write(json.dumps(result, ensure_ascii=False) + "\n")
                out.flush()
                print(case["id"], mode, result["status"], result["passed"], ledger.calls, flush=True)
                if ledger.failure:
                    raise RuntimeError("Recorded endpoint/accounting failure; inspect before further inference")
                if result["status"] == "agent_runtime_error" or result.get("cleanup_error"):
                    raise RuntimeError("Recorded agent runtime failure")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    model_runtime.add_arguments(parser)
    parser.add_argument("--suite", choices=("ladder", "foundations", "orchestration", "expanded150"), default="ladder")
    parser.add_argument("--agent", choices=SYSTEMS, default="bare")
    parser.add_argument("--receiver", choices=SYSTEMS)
    parser.add_argument("--ids", nargs="+")
    parser.add_argument("--levels", nargs="+", type=int, choices=(1, 2, 3, 4))
    parser.add_argument("--domains", nargs="+", choices=("context", "dialogue", "planning", "cooperation"))
    parser.add_argument("--conditions", nargs="+", required=True,
                        choices=sorted(set(plans.CONDITIONS + dialogue.CONDITIONS + orchestration.CONDITIONS)))
    parser.add_argument("--out", type=Path)
    parser.add_argument("--max-calls", type=int, default=BUDGET.max_calls,
                        help="Explicit per-episode call cap; L4 reference may require --max-calls 512.")
    parser.add_argument("--context-tokens", type=int, default=BUDGET.context_tokens)
    parser.add_argument("--output-tokens", type=int, default=BUDGET.output_tokens)
    parser.add_argument("--total-tokens", type=int, default=BUDGET.total_tokens)
    parser.add_argument("--dry-run", action="store_true")
    measure(parser.parse_args())


if __name__ == "__main__":
    main()
