"""Measure actual tokenizer lengths and budget headroom; optional one-call plumbing smoke.

This audit never evaluates a benchmark answer. The `gold` condition and canonical
memory sizes are separate diagnostic inputs. Only --smoke performs inference, on
one fixed non-chess JSON-copy prompt. No candidate receives corpus gold answers.
"""
from blindchess_paths import REPO, dataset
import argparse
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from pathlib import Path

from blindchess_pilot.local_runtime import local_endpoint
from blindchess_pilot.model import Endpoint
from .budget import AuditedBackend, BudgetConfig, BudgetError, LlamaInspector
from .core import RULES, msg, public_history, query_text, replay, state_text, strict_object


OUTPUT_PROFILES = (512, 1024, 2048, 4096)
NOTE_PROFILES = (512, 2048, 8192)


def implementation_hashes():
    root = Path(__file__).resolve().parent.parent
    names = ("blindchess_v2/core.py", "blindchess_v2/audit.py", "blindchess_v2/budget.py",
             "blindchess_pilot/model.py", "blindchess_pilot/local_runtime.py")
    return {name: sha256((root / name).read_bytes()).hexdigest() for name in names}


def initial_messages(case, condition):
    """Exactly the initial request made by the bare v2 adapter for this condition."""
    return [msg("system", RULES), *public_history(case, condition), msg("user", query_text(case))]


def canonical_memory(case, checkpoint):
    boards = replay(case, checkpoint)
    return "Verified diagnostic memory:\n" + "\n".join(
        f"Game {game}: {state_text(board)}" for game, board in sorted(boards.items()))


def distribution(values):
    if not values:
        return {"count": 0, "minimum": None, "median": None, "p95": None, "maximum": None}
    ordered = sorted(values)
    count = len(ordered)
    middle = count // 2
    median = ordered[middle] if count % 2 else (ordered[middle - 1] + ordered[middle]) / 2
    return {"count": count, "minimum": ordered[0], "median": median,
            "p95": ordered[math.ceil(.95 * count) - 1], "maximum": ordered[-1]}


def audit_cases(cases, count_tokens, context_tokens, progress=None):
    """No inference. Exact counts come from an injected server tokenizer only."""
    if type(context_tokens) is not int or context_tokens < 1:
        raise ValueError("A verified positive context capacity is required")
    rows = []
    memories = []
    for number, case in enumerate(cases, 1):
        for condition in ("full", "short", "gold"):
            messages = initial_messages(case, condition)
            count = count_tokens(messages)
            if type(count) is not int or count < 1:
                raise BudgetError("tokenization_failed", "Audit requires exact positive integer token counts")
            rows.append({
                "case": case["id"], "family_id": case["family_id"], "split": case.get("split"),
                "domain": case["domain"], "condition": condition,
                "exact_prompt_tokens": count,
                "message_content_utf8_bytes": sum(len(m["content"].encode("utf-8")) for m in messages),
                "context_tokens": context_tokens,
                "output_profiles": {
                    str(cap): {"reserved_total": count + cap,
                               "headroom": context_tokens - count - cap,
                               "fits": count + cap <= context_tokens}
                    for cap in OUTPUT_PROFILES
                },
            })
        for checkpoint in sorted(set(case.get("checkpoints", []))):
            note = canonical_memory(case, checkpoint)
            size = len(note.encode("utf-8"))
            memories.append({
                "case": case["id"], "checkpoint": checkpoint,
                "canonical_gold_note_utf8_bytes": size,
                "note_profiles": {str(cap): {"fits": size <= cap, "headroom_bytes": cap - size}
                                  for cap in NOTE_PROFILES},
            })
        if progress and (number % 10 == 0 or number == len(cases)):
            progress(number, len(cases))
    summaries = {}
    for condition in ("full", "short", "gold"):
        subset = [r for r in rows if r["condition"] == condition]
        summaries[condition] = {
            "prompt_tokens": distribution([r["exact_prompt_tokens"] for r in subset]),
            "output_profile_failures": {
                str(cap): [r["case"] for r in subset if not r["output_profiles"][str(cap)]["fits"]]
                for cap in OUTPUT_PROFILES
            },
        }
    return {
        "scope": "Initial bare-model requests only; every later framework call has a separate runtime preflight.",
        "token_count_method": "Actual server chat template and tokenizer; no character-to-token estimate.",
        "length_labels": "No 2K/8K/16K labels inferred from requested lengths; use exact_prompt_tokens.",
        "memory_scope": ("Exact canonical gold-memory text used by the harness; failure means this representation "
                         "does not fit, not an information-theoretic impossibility proof."),
        "case_count": len(cases), "request_count": len(rows),
        "family_count": len({c["family_id"] for c in cases}),
        "domain_counts": dict(Counter(c["domain"] for c in cases)),
        "summaries": summaries,
        "canonical_memory_bytes": distribution([m["canonical_gold_note_utf8_bytes"] for m in memories]),
        "memory_profile_failures": {
            str(cap): [{"case": m["case"], "checkpoint": m["checkpoint"]}
                       for m in memories if not m["note_profiles"][str(cap)]["fits"]]
            for cap in NOTE_PROFILES
        },
        "requests": rows, "memories": memories,
    }


def plumbing_smoke(endpoint, inspector, context_tokens):
    """One capped call, independent of all benchmark questions and answers."""
    config = BudgetConfig(context_tokens=context_tokens, output_tokens=32,
                          max_calls=1, total_tokens=context_tokens, note_bytes=512)
    ledger = AuditedBackend(endpoint, config, inspector.count_prompt_tokens)
    messages = [msg("system", "Return only the exact requested JSON object."),
                msg("user", 'Copy exactly: {"ok":true}')]
    result = {"kind": "plumbing_only_not_benchmark_evaluation", "generation_call_limit": 1,
              "max_output_tokens": 32, "expected": {"ok": True}}
    try:
        raw, usage, finish = ledger(messages)
        try:
            obj = strict_object(raw)
            copy_passed = set(obj) == {"ok"} and obj["ok"] is True
        except (ValueError, TypeError):
            copy_passed = False
        result.update(status="completed", actual_usage_verified=True,
                      json_copy_passed=copy_passed, response=raw, finish_reason=finish)
    except BudgetError as exc:
        result.update(status="failed", error_code=exc.code, error=str(exc), actual_usage_verified=False)
    result["budget"] = ledger.snapshot()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=dataset("v2", "cases.jsonl"))
    parser.add_argument("--local", action="store_true", required=True,
                        help="Use already-downloaded local weights; no remote model calls")
    parser.add_argument("--weights", default="Qwen3-4B-Instruct-2507-Q4_K_M.gguf")
    parser.add_argument("--gpu", action="store_true")
    parser.add_argument("--device")
    parser.add_argument("--context-per-slot", type=int, default=32768)
    parser.add_argument("--slots", type=int, default=1)
    parser.add_argument("--smoke", action="store_true", help="Make exactly one tiny non-chess JSON-copy generation")
    parser.add_argument("--previous-audits", nargs="*", type=Path, default=[],
                        help="Retained earlier reports; record their hashes as audit history")
    parser.add_argument("--revision-note", help="Explain rendering or corpus changes since retained earlier audits")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.slots < 1 or args.context_per_slot <= max(OUTPUT_PROFILES):
        parser.error("Slots must be positive and context capacity must exceed the largest output profile (4096).")
    if args.out.exists():
        parser.error("Output already exists; choose a new audit filename.")
    try:
        raw_cases = args.cases.read_bytes()
        cases = [json.loads(line) for line in raw_cases.decode("utf-8").splitlines() if line.strip()]
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if not cases:
        parser.error("Corpus is empty.")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "protocol": "blindchess-v2-budget-audit-1", "utc": datetime.now(timezone.utc).isoformat(),
        "cases_sha256": sha256(raw_cases).hexdigest(),
        "rules_sha256": sha256(RULES.encode()).hexdigest(),
        "implementation_sha256": implementation_hashes(),
        "weights": args.weights, "gpu": args.gpu,
        "requested_context_per_slot": args.context_per_slot, "requested_slots": args.slots,
        "benchmark_generation_calls": 0, "smoke_requested": args.smoke,
        "revision_note": args.revision_note,
        "previous_audits": [{"path": str(path), "sha256": sha256(path.read_bytes()).hexdigest()}
                            for path in args.previous_audits],
    }
    exit_code = 0
    try:
        with local_endpoint(args.weights, args.gpu, args.slots, args.device,
                            context_per_slot=args.context_per_slot) as (base, model):
            inspector = LlamaInspector(base)
            report["runtime"] = inspector.verify_context(args.context_per_slot, args.slots)
            report["model"] = model
            report["audit"] = audit_cases(cases, inspector.count_prompt_tokens, args.context_per_slot,
                                         progress=lambda n, total: print(f"Tokenized {n}/{total} cases", flush=True))
            if args.smoke:
                report["smoke"] = plumbing_smoke(Endpoint(base, model, max_tokens=32, json_mode=True),
                                                 inspector, args.context_per_slot)
                if report["smoke"]["status"] != "completed" or not report["smoke"].get("json_copy_passed"):
                    exit_code = 1
            report["status"] = "completed"
    except Exception as exc:
        report.update(status="failed", error=f"{type(exc).__name__}: {exc}",
                      error_code=getattr(exc, "code", None))
        exit_code = 1
    report["implementation_unchanged_during_audit"] = report["implementation_sha256"] == implementation_hashes()
    if not report["implementation_unchanged_during_audit"]:
        report.update(status="failed", error="An audited implementation file changed during this run.",
                      error_code="implementation_changed")
        exit_code = 1
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps({"status": report["status"], "out": str(args.out),
                      "runtime": report.get("runtime"),
                      "summaries": report.get("audit", {}).get("summaries"),
                      "smoke_status": report.get("smoke", {}).get("status"),
                      "error": report.get("error")}, ensure_ascii=False, indent=2), flush=True)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
