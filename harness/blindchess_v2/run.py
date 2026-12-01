"""Measured local runs: every generation is checked against runtime tokenization."""
from blindchess_paths import REPO, dataset
import argparse
from contextlib import nullcontext
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
from importlib.metadata import version
import json
from pathlib import Path
import random
import sys

from blindchess_pilot.local_runtime import local_endpoint
from blindchess_pilot.model import Endpoint
from . import PROTOCOL
from .adapters import NAMES
from .budget import AuditedBackend, BudgetConfig, LlamaInspector
from .harness import CONDITIONS, Episode

ROOT = Path(__file__).resolve().parent


def load_cases(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=dataset("v2") / "cases.jsonl")
    parser.add_argument("--ids", nargs="+")
    parser.add_argument("--split", choices=["development", "holdout", "all"], default="development")
    parser.add_argument("--domains", nargs="+", choices=["context", "planning", "cooperation", "calibration"])
    parser.add_argument("--subtypes", nargs="+")
    parser.add_argument("--agents", nargs="+", choices=NAMES, default=["bare"])
    parser.add_argument("--conditions", nargs="+", choices=CONDITIONS, default=["gold", "short", "full"])
    parser.add_argument("--sender", choices=NAMES, default="reference")
    parser.add_argument("--profile", default="complex")
    for field in ("context_tokens", "output_tokens", "max_calls", "total_tokens", "note_bytes", "note_retries"):
        parser.add_argument("--" + field.replace("_", "-"), type=int)
    parser.add_argument("--compressions", type=int, choices=[1, 3, 5], default=1)
    parser.add_argument("--live-plies", type=int, default=4)
    parser.add_argument("--communication-rounds", type=int, default=6)
    parser.add_argument("--seed", type=int, default=20261124)
    parser.add_argument("--local", action="store_true")
    parser.add_argument("--weights", default="Qwen3-4B-Instruct-2507-Q4_K_M.gguf")
    parser.add_argument("--gpu", action="store_true")
    parser.add_argument("--device")
    parser.add_argument("--base-url")
    parser.add_argument("--model")
    parser.add_argument("--request-timeout", type=int, default=120,
                        help="Transport timeout in seconds; does not change token budgets")
    parser.add_argument("--dry-run", action="store_true", help="List scheduled work; no token preflight or inference")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    profiles = json.loads((REPO / "configs/profiles_v2.json").read_text(encoding="utf-8"))
    if args.profile not in profiles:
        parser.error("Unknown profile: " + args.profile)
    values = dict(profiles[args.profile])
    values.update({key: getattr(args, key) for key in values if getattr(args, key) is not None})
    config = BudgetConfig(**values)
    if args.request_timeout <= 0:
        parser.error("request-timeout must be positive")
    if args.live_plies < 0 or args.communication_rounds < 1:
        parser.error("live-plies must be nonnegative; communication-rounds must be positive")
    cases = load_cases(args.cases)
    if args.ids and set(args.ids) - {c["id"] for c in cases}:
        parser.error("Unknown task IDs: " + ", ".join(sorted(set(args.ids) - {c["id"] for c in cases})))
    cases = [c for c in cases if (not args.ids or c["id"] in args.ids)
             and (args.split == "all" or c["split"] == args.split)
             and (not args.domains or c["domain"] in args.domains)
             and (not args.subtypes or c["subtype"] in args.subtypes)]
    if not cases:
        parser.error("No selected tasks")
    schedule = []
    for case in cases:
        for agent in args.agents:
            for condition in args.conditions:
                if condition in {"cooperate", "team-full", "no-communication"} and not case.get("private_views"):
                    continue
                if condition.startswith("plan-") and case["query"]["kind"] != "plan":
                    continue
                if case["query"]["kind"] == "copy" and condition != "full":
                    continue
                if condition in {"summary", "handoff", "gold-memory"} and len(case["checkpoints"]) < args.compressions:
                    parser.error(f"{case['id']} has {len(case['checkpoints'])} checkpoints, fewer than --compressions {args.compressions}; select compatible --subtypes/--ids")
                schedule.append((case, agent, condition))
    random.Random(args.seed).shuffle(schedule)
    if not schedule:
        parser.error("No compatible task/condition combinations")
    plan = {"protocol": PROTOCOL, "episodes": len(schedule), "budgets": asdict(config),
            "split": args.split, "scope": "schedule_only_no_token_preflight",
            "cases_sha256": sha256(args.cases.read_bytes()).hexdigest(),
            "schedule": [{"case": c["id"], "agent": a, "condition": cond} for c, a, cond in schedule]}
    if args.dry_run:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 0
    if not args.out:
        parser.error("Measured runs require --out")
    if args.out.exists():
        parser.error("Output exists; choose a new run path")
    if not args.local and not (args.base_url and args.model):
        parser.error("Use --local or an existing loopback llama.cpp --base-url and --model")
    endpoint_context = (local_endpoint(args.weights, args.gpu, 1, args.device, context_per_slot=config.context_tokens)
                        if args.local else nullcontext((args.base_url, args.model)))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    errors = 0
    with endpoint_context as (base, model), args.out.open("x", encoding="utf-8") as output:
        inspector = LlamaInspector(base)
        runtime = inspector.verify_context(config.context_tokens, expected_slots=1 if args.local else None)
        backend = Endpoint(base, model, max_tokens=config.output_tokens, timeout=args.request_timeout)
        configuration = {**{k: v for k, v in plan.items() if k != "schedule"}, "scope": "measured_generation",
                         "runtime": runtime, "model": model, "weights": args.weights if args.local else None,
                         "seed": args.seed, "temperature": 0, "compression_count": args.compressions,
                         "live_plies": args.live_plies, "communication_rounds": args.communication_rounds,
                         "request_timeout_seconds": args.request_timeout,
                         "packages": {p: version(p) for p in ("chess", "smolagents", "autogen-agentchat")},
                         "source_hashes": {p.name: sha256(p.read_bytes()).hexdigest() for p in ROOT.glob("*.py")},
                         "utc": datetime.now(timezone.utc).isoformat()}
        for case, agent, condition in schedule:
            ledger = AuditedBackend(backend, config, inspector.count_prompt_tokens)
            result = Episode(case, agent, ledger, condition, args.sender, args.compressions,
                             args.live_plies, args.communication_rounds).run()
            result["config"] = configuration
            output.write(json.dumps(result, ensure_ascii=False) + "\n")
            output.flush()
            errors += result["status"] == "runtime_error"
            print(case["id"], agent, condition, result["status"], result["passed"],
                  result.get("error_code", ""), flush=True)
    return int(errors > 0)


if __name__ == "__main__":
    sys.exit(main())
