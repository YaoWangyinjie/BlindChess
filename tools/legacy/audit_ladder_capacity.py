"""Tokenize the complete scripted bare stream on every level-four history."""
import argparse
from dataclasses import asdict
from hashlib import file_digest
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from blindchess_pilot.local_runtime import local_endpoint
from blindchess_v2.budget import LlamaInspector
from blindchess_v2.core import gold_answer
from blindchess_v3 import dialogue, ladder
from blindchess_v3.calibrate import WEIGHTS
from blindchess_v3.run import BUDGET, DATA, load_suite


def checksum(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def measure(case, inspector):
    counts = []
    events = case["events"]

    def scripted_answer(messages, schema):
        index = len(counts)
        counts.append(inspector.count_prompt_tokens(messages))
        query = (dialogue.probe_query(events[index], index + 1)
                 if index < len(events) else case["query"])
        state = ladder.boards_at(case, min(index + 1, len(events)))
        return json.dumps(gold_answer({"query": query}, state), separators=(",", ":"))

    result = dialogue.run_episode(case, scripted_answer, condition="stream")
    if not result["passed"] or result["first_observed_probe_error"] is not None:
        raise RuntimeError("Invalid scripted trajectory: " + case["id"])
    if len(counts) != len(events) + 1:
        raise RuntimeError("Unexpected stream size for " + case["id"])
    reserved = [n + BUDGET.output_tokens for n in counts]
    exceed = [i for i, n in enumerate(reserved, 1) if n > BUDGET.context_tokens]
    return {
        "case": case["id"], "domain": case["domain"], "event_count": len(events),
        "calls_required": len(counts), "prompt_tokens_by_call": counts,
        "final_prompt_tokens": counts[-1], "largest_request_with_output_reservation": max(reserved),
        "first_context_rejection_call": exceed[0] if exceed else None,
        "scheduled_input_tokens": sum(counts),
        "input_plus_all_output_caps_for_scripted_history": sum(reserved),
        "context_fits": not exceed, "calls_fit": len(counts) <= BUDGET.max_calls,
        "total_fits_even_reserving_each_full_output_on_scripted_history": sum(reserved) <= BUDGET.total_tokens,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "blindchess_v3/validation/capacity.json")
    parser.add_argument("--models", choices=tuple(WEIGHTS), nargs="+", default=list(WEIGHTS))
    args = parser.parse_args()
    if args.out.exists():
        raise FileExistsError(args.out)
    cases, manifest = load_suite(DATA)
    selected = [c for c in cases if c["level"] == 4 and c["domain"] in {"context", "dialogue"}]
    if len(selected) != 10:
        raise ValueError("Expected all ten level-four context/dialogue cases")
    report = {
        "scope": "bare stream; actual tokenization of compact scripted correct JSON; no inference",
        "candidate_generations": 0, "budgets": asdict(BUDGET), "corpus_sha256": manifest["sha256"],
        "template_source": "local llama.cpp /apply-template + /tokenize (CPU-only server)",
        "source_sha256": {p.name: checksum(p) for p in (
            Path(__file__), ROOT / "blindchess_v3/dialogue.py", ROOT / "blindchess_v3/contract.py",
            ROOT / "blindchess_v3/ladder.py", ROOT / "blindchess_v3/run.py")},
        "interpretation": "Verified only on these scripted assistant histories; different model answers, "
                          "notes and adapter subcalls can change every subsequent request.",
        "models": {},
    }
    for name in args.models:
        weights = WEIGHTS[name]
        with local_endpoint(weights, gpu=False, slots=1, context_per_slot=BUDGET.context_tokens) as (base, model):
            inspector = LlamaInspector(base)
            runtime = inspector.verify_context(BUDGET.context_tokens, 1)
            rows = []
            for case in selected:
                row = measure(case, inspector)
                print(f"{name} {case['id']} calls={row['calls_required']} "
                      f"max_reserved={row['largest_request_with_output_reservation']}", flush=True)
                rows.append(row)
            report["models"][name] = {
                "model": model, "runtime": runtime, "weights": weights,
                "weights_sha256": checksum(ROOT / "blindchess_pilot/.local-model" / weights), "cases": rows,
                "context_fit_cases": sum(row["context_fits"] for row in rows),
                "call_fit_cases": sum(row["calls_fit"] for row in rows),
                "total_fit_cases": sum(row["total_fits_even_reserving_each_full_output_on_scripted_history"]
                                       for row in rows),
            }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("x", encoding="utf-8") as out:
        json.dump(report, out, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
