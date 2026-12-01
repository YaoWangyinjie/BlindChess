"""Run the raw model first, then candidate harnesses on the same public episodes."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime, timezone
from importlib.metadata import version, PackageNotFoundError
import json
import os
from pathlib import Path
import sys

from blindchess_pilot.agents import NAMES
from blindchess_pilot.harness import episode, match
from blindchess_pilot.local_runtime import context_allocation, local_endpoint
from blindchess_pilot.model import Endpoint
from blindchess_pilot.tasks import cases


def versions():
    installed = {}
    for package in ("chess","smolagents","autogen-agentchat"):
        try:
            installed[package] = version(package)
        except PackageNotFoundError:
            continue
    return installed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["eval", "match"])
    parser.add_argument("--agents", nargs="+", choices=NAMES, default=["bare"])
    parser.add_argument("--conditions", nargs="+", choices=["full","summary","handoff"], default=["full"])
    parser.add_argument("--sender", choices=NAMES, default="reference")
    parser.add_argument("--cases", nargs="+", choices=[c.name for c in cases()])
    parser.add_argument("--white", choices=NAMES, default="reference")
    parser.add_argument("--black", choices=NAMES, default="reference")
    parser.add_argument("--plies", type=int, default=12)
    parser.add_argument("--local", action="store_true")
    parser.add_argument("--weights", help="GGUF filename under .local-model")
    parser.add_argument("--gpu", action="store_true", help="Use the local Vulkan server build")
    parser.add_argument("--device", help="Device name printed by llama-server --list-devices")
    parser.add_argument("--jobs", type=int, default=1, help="Independent episodes to run concurrently")
    parser.add_argument("--context-per-slot", type=int,
                        help="Local runtime context for EACH concurrent slot; omitted preserves v1 defaults")
    parser.add_argument("--cross-sender", action="store_true",
                        help="Handoff from AutoGen to reference, or from reference to either external system")
    parser.add_argument("--json-calibration", action="store_true",
                        help="Bare/full only. Request a JSON object without imposing a chess schema.")
    parser.add_argument("--base-url", default=os.getenv("BLINDCHESS_BASE_URL"))
    parser.add_argument("--model", default=os.getenv("BLINDCHESS_MODEL"))
    parser.add_argument("--max-tokens", default=160, type=int)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if not args.local and not (args.base_url and args.model):
        parser.error("Choose --local or configure both --base-url and --model.")
    if args.max_tokens < 1 or args.plies < 1 or args.jobs < 1:
        parser.error("Token and ply limits must be positive.")
    if args.context_per_slot is not None and (not args.local or args.context_per_slot < 1):
        parser.error("--context-per-slot requires --local and a positive value.")
    if args.json_calibration and (args.mode != "eval" or args.agents != ["bare"] or args.conditions != ["full"]):
        parser.error("JSON calibration applies only to bare-model, full-history question runs.")
    if args.out.exists():
        parser.error("Output already exists. Choose a new run filename.")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    endpoint = local_endpoint(args.weights, args.gpu, args.jobs, args.device,
                              args.context_per_slot) if args.local else nullcontext((args.base_url,args.model))
    errors = 0
    with endpoint as (base, model), args.out.open("x", encoding="utf-8") as out:
        backend = Endpoint(base, model, args.max_tokens, args.json_calibration)
        config = dict(protocol="blindchess-text-pilot-v1", model=model, max_tokens=args.max_tokens,
                      calls_per_decision=3, temperature=0, local=args.local,
                      requested_context_per_slot=(context_allocation(args.jobs, args.context_per_slot)[1]
                                                  if args.local else None),
                      packages=versions(), json_calibration=args.json_calibration, jobs=args.jobs,
                      gpu=args.gpu, device=args.device, weights=args.weights,
                      utc=datetime.now(timezone.utc).isoformat())
        selected = [c for c in cases() if args.cases is None or c.name in args.cases]
        def evaluate(args_for_episode):
            c, agent, condition = args_for_episode
            sender = ("autogen" if agent == "reference" else "reference") if args.cross_sender else args.sender
            return episode(c, agent, backend, condition, sender)

        with ThreadPoolExecutor(args.jobs) as pool:
            records = (pool.map(evaluate, ((c, a, cond) for a in args.agents for cond in args.conditions for c in selected))
                       if args.mode == "eval" else [match(args.white, args.black, backend, args.plies)])
            for record in records:
                record["config"] = config
                out.write(json.dumps(record, ensure_ascii=False)+"\n")
                out.flush()
                errors += record["status"] == "runtime_error"
                print(record.get("agent", "match"),record.get("case",""),record.get("condition",""),
                      record["status"],record.get("passed",""),record.get("error",""), flush=True)
    return int(errors > 0)


if __name__ == "__main__":
    sys.exit(main())
