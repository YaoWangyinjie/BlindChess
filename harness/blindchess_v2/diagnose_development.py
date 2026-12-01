"""Bounded, explicitly post-hoc diagnostics; original benchmark scores stay frozen."""
from blindchess_paths import REPO, dataset
import argparse
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path

from blindchess_pilot.local_runtime import local_endpoint
from blindchess_pilot.model import Endpoint
from .budget import AuditedBackend, BudgetConfig, LlamaInspector
from .harness import Episode
from .run import load_cases


class ClarifiedEpisode(Episode):
    def ask(self, history, request, phase, agent=None):
        if phase == "submit":
            q = self.case["query"]
            reminder = ("\nOutput syntax reminder only (no additional chess facts): "
                        "Use exactly the requested top-level keys, no extra fields. "
                        "pieces must have exactly these square keys: " + ", ".join(q.get("squares", []))
                        + ". Each piece value must be exactly ONE character from "
                        "'.','K','Q','R','B','N','P','k','q','r','b','n','p'. "
                        "Do not list unrequested occupied squares. legal must use exactly the "
                        "listed move keys and JSON true/false values. turn must be white or black. "
                        "castling must use ordered KQkq subset or -. ep_square must be a square or -. "
                        "Do not copy placeholder descriptions from the schema. Output the JSON object only.")
            request += reminder
        return super().ask(history, request, phase, agent)


def select(records):
    state = sorted((r for r in records if r["condition"] == "gold" and r["domain"] != "planning"
                    and r.get("grade", {}).get("format_valid") is False), key=lambda r: r["case"])[:2]
    planning = sorted((r for r in records if r["condition"] == "gold" and r["domain"] == "planning"
                       and any(c.get("length_exhausted") for c in r["budget"]["records"])),
                      key=lambda r: r["case"])[:2]
    return [(r, "format_clarification", 2048) for r in state] + [(r, "output_4096", 4096) for r in planning]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--weights", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--device", default="Vulkan1")
    args = parser.parse_args()
    if args.out.exists():
        parser.error("Output exists")
    records = load_cases(args.run)
    if len(records) != 60 or len({(r["case"], r["condition"]) for r in records}) != 60:
        parser.error("Main 20x3 run must be complete before post-hoc diagnostics")
    cases = {c["id"]: c for c in load_cases(dataset("v2") / "cases.jsonl")}
    jobs = select(records)
    if not jobs:
        print("No eligible post-hoc diagnostics")
        args.out.write_text("", encoding="utf-8")
        return
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with local_endpoint(args.weights, True, 1, args.device, context_per_slot=32768) as (base, model), args.out.open("x", encoding="utf-8") as output:
        inspector = LlamaInspector(base)
        runtime = inspector.verify_context(32768, 1)
        backend = Endpoint(base, model, timeout=600)
        for original, intervention, cap in jobs:
            config = BudgetConfig(context_tokens=32768, output_tokens=cap, max_calls=64,
                                  total_tokens=1048576, note_bytes=8192)
            ledger = AuditedBackend(backend, config, inspector.count_prompt_tokens)
            episode_class = ClarifiedEpisode if intervention == "format_clarification" else Episode
            result = episode_class(cases[original["case"]], "bare", ledger, condition="gold", live_plies=0).run()
            result["diagnostic"] = {"post_hoc": True, "intervention": intervention,
                                    "selection": "First two sorted eligible gold cases per intervention, per model",
                                    "original_file": str(args.run), "original_sha256": sha256(args.run.read_bytes()).hexdigest(),
                                    "original_passed": original["passed"], "original_grade": original.get("grade"),
                                    "do_not_merge_into_main_score": True}
            result["config"] = {"model": model, "runtime": runtime, "budgets": asdict(config), "temperature": 0,
                                "request_timeout_seconds": 600}
            output.write(json.dumps(result, ensure_ascii=False) + "\n")
            output.flush()
            print(original["case"], intervention, result["status"], result["passed"], flush=True)


if __name__ == "__main__":
    main()
