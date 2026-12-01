"""Descriptive scores with explicit denominators; no automatic causal diagnoses."""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path


def summarize(records):
    groups = defaultdict(list)
    pairs = defaultdict(dict)
    for record in records:
        config = record.get("config", {})
        model = config.get("model", "unspecified")
        comparable = {k: config.get(k) for k in ("protocol", "model", "weights", "budgets", "cases_sha256",
                      "seed", "temperature", "compression_count", "live_plies", "communication_rounds",
                      "packages", "source_hashes")}
        comparable["split"] = record.get("split")
        comparable["sender"] = record.get("sender")
        cohort = sha256(json.dumps(comparable, sort_keys=True).encode()).hexdigest()[:16]
        key = (model, record["agent"], record["condition"], record["domain"], cohort)
        groups[key].append(record)
        paired_key = (model, record["agent"], record["case"], cohort)
        # Repeated runs need an explicit run/seed pairing; don't silently overwrite.
        pairs[paired_key].setdefault(record["condition"], []).append(record)
    output = []
    for key, items in sorted(groups.items()):
        graded = [r for r in items if "grade" in r]
        valid = [r for r in graded if r["grade"]["format_valid"]]
        content = [r for r in graded if "content_passed" in r["grade"]]
        output.append({"model": key[0], "agent": key[1], "condition": key[2], "domain": key[3],
                       "configuration_cohort": key[4],
                       "episodes": len(items), "successes": sum(bool(r.get("passed")) for r in items),
                       "status": dict(Counter(r["status"] for r in items)),
                       "format_valid": len(valid), "format_attempted": len(graded),
                       "correct_given_valid": sum(r["grade"]["passed"] for r in valid),
                       "content_diagnostic_correct": sum(r["grade"]["content_passed"] for r in content),
                       "content_diagnostic_coverage": len(content),
                       "protocol_failures": dict(Counter(r.get("error_code") for r in items if r["status"] == "protocol_failure")),
                       "length_exhausted_calls": sum(sum(call.get("length_exhausted", False)
                                                          for call in r["budget"]["records"]) for r in items),
                       "generation_calls": sum(r["budget"]["calls"] for r in items),
                       "charged_tokens": sum(r["budget"]["consumed_tokens"] for r in items),
                       "incomplete_usage_episodes": sum(not r["budget"]["usage_complete"] for r in items),
                       "planned_defense_branches": sum(r.get("execution_total_branches", 0) for r in items),
                       "executed_defense_branches": sum(r.get("execution_coverage", 0) for r in items),
                       "successful_defense_branches": sum(sum(b["grade"]["passed"] for b in r.get("branches", [])) for r in items)})
    paired = []
    for key, conditions in sorted(pairs.items()):
        if any(len(v) != 1 for v in conditions.values()):
            paired.append({"model": key[0], "agent": key[1], "case": key[2],
                           "configuration_cohort": key[3],
                           "pair_status": "ambiguous_repeats_not_paired"})
            continue
        results = {c: runs[0] for c, runs in conditions.items()}
        flags = []
        if results.get("gold", {}).get("grade", {}).get("passed"):
            for condition in ("full", "summary", "handoff"):
                if condition in results and results[condition].get("grade", {}).get("passed") is False:
                    flags.append(f"gold_pass_{condition}_probe_fail_requires_trace_review")
        if results.get("gold-memory", {}).get("grade", {}).get("passed"):
            if "summary" in results and results["summary"].get("grade", {}).get("passed") is False:
                flags.append("correct_memory_pass_self_memory_fail_representation_also_changed")
        paired.append({"model": key[0], "agent": key[1], "case": key[2], "pair_status": "unique",
                       "configuration_cohort": key[3],
                       "conditions_present": sorted(results), "diagnostic_flags": flags})
    return {"groups": output, "paired_diagnostics": paired,
            "interpretation": "Descriptive pilot counts. Conditions may differ in realized compute. No causal memory/coordination attribution from flags alone; inspect traces and matched interventions."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("Output exists")
    records = [json.loads(line) for p in args.inputs for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]
    report = summarize(records)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["groups"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
