"""Summarize audited v4 runs with explicit denominators and complete-world scores."""
from blindchess_paths import REPO, dataset
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from blindchess_v2 import foundations
from blindchess_v3.run import DATA, load_suite
from . import curriculum


def load_run(path):
    manifest_path = path.with_suffix(path.suffix + ".manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    if manifest.get("protocol_version") != 4:
        raise ValueError("This reporter requires a v4 run manifest")
    fingerprint = sha256(manifest_path.read_bytes()).hexdigest()
    suite = manifest.get("suite", "ladder")
    if suite == "expanded150":
        cases, corpus = curriculum.load()
        corpus_hash = corpus["sha256"]
    elif suite == "foundations":
        cases, corpus = foundations.load_cases()
        corpus_hash = corpus["cases_sha256"]
    elif suite == "orchestration":
        source = dataset("v2", "cases.jsonl")
        raw = source.read_bytes()
        corpus_hash = sha256(raw).hexdigest()
        cases = [json.loads(line) for line in raw.decode("utf-8").splitlines()]
    elif suite == "ladder":
        cases, corpus = load_suite(DATA)
        corpus_hash = corpus["sha256"]
    else:
        raise ValueError("Unsupported suite: " + str(suite))
    if corpus_hash != manifest["cases_sha256"]:
        raise ValueError("Run corpus fingerprint differs from the loaded corpus")
    lookup = {case["id"]: case for case in cases}
    jobs = [(job["case"], job["condition"]) for job in manifest["jobs"]]
    if len(jobs) != len(set(jobs)) or any(cid not in lookup for cid, _ in jobs):
        raise ValueError("Invalid manifest job list")
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines()]
    observed = set()
    for row in rows:
        key = (row["case"], row["condition"])
        if key not in jobs or key in observed:
            raise ValueError("Unexpected or duplicate result")
        config = row["config"]
        if config.get("manifest_sha256") != fingerprint or any(config.get(k) != v for k, v in manifest.items()):
            raise ValueError("Result configuration differs from its frozen manifest")
        if type(row.get("passed")) is not bool or not isinstance(row.get("status"), str):
            raise ValueError("Missing typed outcome")
        observed.add(key)
    return manifest, lookup, rows, [list(job) for job in jobs if job not in observed]


def failure_labels(row):
    """Report observable failure types; state-versus-memory causality needs paired interventions."""
    labels = []
    code, status = row.get("error"), row.get("status")
    if code in {"call_budget", "token_budget", "context_budget", "communication_budget"} or status == "note_budget":
        labels.append("resource_limit")
    elif status == "budget_or_interface_error":
        labels.append("interface_or_accounting")
    elif status in {"agent_protocol_error", "protocol_error", "note_format"}:
        labels.append("agent_protocol")
    elif status == "agent_runtime_error":
        labels.append("agent_runtime")
    elif status == "standard_note_exceeds_budget":
        labels.append("referee_memory_configuration")
    grade = row.get("terminal", row.get("grade", {}))
    if grade.get("format_valid") is False:
        labels.append("output_format")
    elif grade.get("passed") is False:
        labels.append("state_or_rule_unattributed")
    if any(not d["format_valid"] for d in row.get("decisions", [])):
        labels.append("output_format")
    if row.get("decisions"):
        if any(d.get("winning") is False for d in row["decisions"]):
            labels.append("planning_action")
        if any(d.get("policy_complete_correct") is False for d in row["decisions"]):
            labels.append("conditional_plan")
        if any(d.get("matches_prior_commitment") is False for d in row["decisions"]):
            labels.append("plan_deviation")
    if first_error(row) is not None:
        labels.append("intermediate_state_error")
    return sorted(set(labels))


def first_error(row):
    # Interrupted episodes may retain probes without the final summary field.
    observed = [t["turn"] for t in row.get("trace", [])
                if t.get("stage") == "update" and t.get("grade", {}).get("passed") is False]
    return observed[0] if observed else row.get("first_observed_probe_error")


def rate(values):
    observed = [value for value in values if type(value) is bool]
    return {"correct": sum(observed), "observed": len(observed)}


def summarize(rows, cases):
    by_condition = defaultdict(list)
    for row in rows:
        by_condition[row["condition"], cases[row["case"]]["domain"]].append(row)
    groups = []
    for (condition, domain), subset in sorted(by_condition.items()):
        eligible = [r for r in subset if r["status"] != "diagnostic_not_applicable"]
        final_grades = [r.get("terminal", r.get("grade", {})) for r in eligible]
        decisions = [d for r in eligible for d in r.get("decisions", [])]
        roots = [d for d in decisions if d.get("path") == []]
        continuations = [d for d in decisions if d.get("path")]
        fields = [v for r in eligible for v in r.get("terminal", {}).get("correct_fields", {}).values()]
        probes = [t["grade"]["passed"] for r in eligible for t in r.get("trace", []) if t.get("stage") == "update"]
        families = defaultdict(list)
        for row in eligible:
            case = cases[row["case"]]
            families[case.get("source_group", case.get("family", case.get("family_id", case["id"])))].append(row["passed"])
        pairs = defaultdict(list)
        for case in cases.values():
            provenance = case.get("provenance", {})
            comparison = provenance.get("comparison") if isinstance(provenance, dict) else None
            if comparison in {"counterfactual", "joint_information_worlds"} and case["domain"] == domain:
                pairs[case["pair_id"]].append(case["id"])
        results = {row["case"]: row["passed"] for row in eligible}
        complete = [members for members in pairs.values() if all(cid in results for cid in members)]
        partially_seen = [members for members in pairs.values() if any(cid in results for cid in members)
                          and not all(cid in results for cid in members)]
        groups.append({"condition": condition, "domain": domain, "returned": len(subset),
                       "not_applicable": len(subset) - len(eligible),
                       "strict": rate([r["passed"] for r in eligible]),
                       "statuses": dict(Counter(r["status"] for r in subset)),
                       "failure_labels": dict(Counter(label for r in eligible for label in failure_labels(r))),
                       "final_format": rate(g.get("format_valid") for g in final_grades),
                       "state_fields": rate(fields), "state_probes": rate(probes),
                       "foundation_fields": rate(field["correct"] for g in final_grades for field in g.get("fields", {}).values()),
                       "planning_format": rate(d.get("format_valid") for d in decisions),
                       "planning_legal": rate(d.get("legal") for d in decisions),
                       "planning_winning": rate(d.get("winning") for d in decisions),
                       "first_move_winning": rate(d.get("winning") for d in roots),
                       "continuation_format": rate(d.get("format_valid") for d in continuations),
                       "continuation_legal": rate(d.get("legal") for d in continuations),
                       "continuation_winning": rate(d.get("winning") for d in continuations),
                       "conditional_plan": rate(d.get("policy_complete_correct") for d in decisions),
                       "prior_commitment": rate(d.get("matches_prior_commitment") for d in decisions),
                       "execution": rate(r.get("execution_passed") for r in eligible if r.get("decisions")),
                       "joint_worlds": {"complete_groups": len(complete), "all_passed": sum(all(results[cid] for cid in g) for g in complete),
                                        "incomplete_groups": len(partially_seen)},
                       "source_groups": {name: rate(values) for name, values in sorted(families.items())},
                       "communication_exchanges": sum(len(r.get("communication", [])) for r in eligible),
                       "communication_bytes": sum(r.get("message_bytes", 0) for r in eligible),
                       "required_source_coverage": [{"case": r["case"], "value": r["required_source_coverage"]}
                                                    for r in eligible if r.get("required_source_coverage") is not None],
                       "first_observed_errors": [{"case": r["case"], "turn": first_error(r)}
                                                 for r in eligible if first_error(r) is not None],
                       "model_calls": sum(r["budget"]["calls"] for r in subset),
                       "recorded_tokens": sum(r["budget"]["consumed_tokens"] for r in subset),
                       "accounting_incomplete": sum(not r["budget"]["usage_complete"] for r in subset)})
    return groups


def build_report(paths):
    runs = []
    for path in paths:
        manifest, cases, rows, missing = load_run(path)
        runs.append({"input": str(path.resolve()), "raw_sha256": sha256(path.read_bytes()).hexdigest(),
                     "agent": manifest["agent"], "receiver": manifest["receiver"],
                     "model_source": manifest["model_source"], "suite": manifest.get("suite", "ladder"),
                     "budget": manifest["budget"], "expected_jobs": len(manifest["jobs"]),
                     "returned_jobs": len(rows), "missing_jobs": missing, "complete": not missing,
                     "groups": summarize(rows, cases)})
    return {"scope": "audited_v4_descriptive_report", "runs": runs,
            "report_source_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
            "limitations": ["Failure categories describe observations. Memory and chess-skill attribution requires matched interventions.",
                            "Runs are reported separately; repeated trials and related variants are not independent samples.",
                            "Stage metrics use observed opportunities. End-to-end scores retain resource and protocol failures.",
                            "Recorded referee grades are summarized without replaying raw answers. Routing coverage records contact, not evidence quality.",
                            "Strict scores use returned eligible jobs. Missing scheduled jobs are listed and prevent complete-run claims.",
                            "Confidence intervals and reference candidate-to-final rescoring are pending."]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", nargs="+", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    report = build_report(args.inputs)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
    for run in report["runs"]:
        print(run["agent"], run["returned_jobs"], "/", run["expected_jobs"], "jobs")
        for group in run["groups"]:
            print(group["domain"], group["condition"], group["strict"]["correct"], "/", group["strict"]["observed"])


if __name__ == "__main__":
    main()
