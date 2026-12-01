"""Summarize a completed external study after deterministic replay and disclosure checks."""
import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re

from blindchess_v4 import challenge_relay as relay


def count(values):
    observed = [x for x in values if type(x) is bool]
    return {"correct": sum(observed), "observed": len(observed)}


def partial_observations(case, condition, episode, records):
    """Regrade received responses only; request the next turn but never answer it."""
    replay = relay.Replay(episode, records)
    actor = relay.Responder(replay)
    receiver = relay.Responder(replay, "receiver")
    engine = relay.plans if case["domain"] == "planning" else relay.dialogue
    try:
        engine.run_episode(case, actor, condition=condition, receiver=receiver)
    except relay.AwaitingSubmission as waiting:
        if replay.cursor != len(records):
            raise AssertionError("Partial replay did not consume the received journal")
        partial = getattr(waiting, "partial_result", None)
        if partial is None:
            # AwaitingSubmission inherits BaseException, so the frozen engine's
            # except Exception handler does not attach partial_result. Read its
            # already-computed local trace from this controller-only replay.
            trace_frame = waiting.__traceback__
            while trace_frame is not None:
                frame = trace_frame.tb_frame
                if (frame.f_globals.get("__name__") == engine.__name__
                        and frame.f_code.co_name == "run_episode"):
                    partial = frame.f_locals.get("result", {"trace": frame.f_locals.get("trace", [])})
                    break
                trace_frame = trace_frame.tb_next
        if partial is None or len(partial.get("trace", [])) != len(records):
            raise AssertionError("Incomplete diagnostic extraction from the observed prefix")
        probes = [t for t in partial.get("trace", []) if t.get("stage") == "update"]
        return {"completed_episode_score": None,
                "probe_submissions": count(t["grade"]["passed"] for t in probes),
                "probe_errors": [t for t in probes if not t["grade"]["passed"]],
                "observed_decisions": partial.get("decisions", []),
                "unreceived_request": waiting.request["request"]}
    raise AssertionError("An interrupted attempt unexpectedly completed")


def flat_fields(value, prefix=""):
    fields = {}
    for key, item in value.items():
        name = f"{prefix}.{key}" if prefix else key
        if isinstance(item, dict):
            fields.update(flat_fields(item, name))
        else:
            fields[name] = item
    return fields


def analyze(directory, report_name="analysis.json"):
    if Path(report_name).name != report_name or not report_name.endswith(".json"):
        raise ValueError("Report name must be a JSON filename inside the study directory")
    manifest, cases = relay.load(directory)
    registry_path = directory / "attempt_registry.json"
    registry = json.loads(registry_path.read_bytes()) if registry_path.exists() else {"replacements": []}
    mapping = {entry["logical_episode"]: entry for entry in registry["replacements"]}
    results, saved_by_episode, interruptions = [], {}, []
    recovered = []
    for path in sorted((directory / "recovered_runtime_responses").glob("*.json")):
        item = json.loads(path.read_bytes())
        if sha256(item["raw"].encode("utf-8")).hexdigest() != item["raw_sha256"]:
            raise AssertionError("Recovered response hash mismatch")
        recovered.append({**item, "artifact": str(path.resolve())})
    # Check every selected attempt is complete before releasing any scores.
    selected = []
    for job in manifest["jobs"]:
        entry = mapping.get(job["episode"])
        run_dir = Path(entry["replacement_run"]) if entry else directory
        attempt_id = entry["replacement_episode"] if entry else job["episode"]
        attempt_manifest, _ = relay.load(run_dir)
        attempt_job = next(j for j in attempt_manifest["jobs"] if j["episode"] == attempt_id)
        if any(attempt_job[k] != job[k] for k in ("case", "condition", "level", "domain")):
            raise AssertionError("Replacement changed the task or condition")
        saved = relay.state(run_dir, attempt_id)
        if "result" not in saved:
            raise ValueError("All logical episodes must finish before scores are released")
        selected.append((job, run_dir, attempt_id, saved))
    for job, run_dir, attempt_id, saved in selected:
        relay._verify_records(saved["records"])
        replayed = relay.advance(cases[job["case"]], job["condition"], attempt_id, saved["records"])
        if replayed != {"result": saved["result"]}:
            raise AssertionError("Result differs from deterministic replay")
        results.append({**job, **saved["result"], "attempt_episode": attempt_id, "attempt_run": str(run_dir)})
        saved_by_episode[job["episode"]] = saved
        if job["episode"] in mapping:
            original = relay.state(directory, job["episode"])
            relay._verify_records(original["records"])
            replayed_original = relay.advance(cases[job["case"]], job["condition"], job["episode"], original["records"])
            if replayed_original != {"pending": original["pending"]}:
                raise AssertionError("Original interruption differs from replay")
            interruptions.append({**mapping[job["episode"]], "received_responses": len(original["records"]),
                                  "observed_partial": partial_observations(cases[job["case"]], job["condition"],
                                                                          job["episode"], original["records"]),
                                  "raw_journal": str((directory / "private" / (job["episode"] + ".json")).resolve())})
    delivery_errors = []
    for path in sorted((directory / "delivery_errors").glob("*.json")):
        entry = json.loads(path.read_bytes())
        for field, digest in (("delivered_prompt", "delivered_sha256"),
                              ("expected_prompt", "expected_sha256"), ("raw", "raw_sha256")):
            if sha256(entry[field].encode("utf-8")).hexdigest() != entry[digest]:
                raise AssertionError("Delivery deviation journal hash mismatch")
        valid = saved_by_episode[entry["episode"]]["records"]
        if entry["expected_prompt"] != relay.render(valid[0]["packet"]):
            raise AssertionError("Corrected delivery changed the original expected input")
        if any(r["candidate_id"] == entry["candidate_id"] for s in saved_by_episode.values() for r in s["records"]):
            raise AssertionError("A contaminated participant was reused")
        delivery_errors.append({"episode": entry["episode"], "candidate_id": entry["candidate_id"],
                                "classification": entry["classification"], "reason": entry["reason"],
                                "received_responses": entry["received_responses"], "scored": False,
                                "input_bytes": len(entry["delivered_prompt"].encode("utf-8")),
                                "output_bytes": len(entry["raw"].encode("utf-8")),
                                "raw_journal": str(path.resolve())})
    summary = {"episodes": len(results), "strict_passed": sum(bool(r["passed"]) for r in results),
               "pass_definition_differs_by_domain": True,
               "distinct_cases": len({r["case"] for r in results}),
               "source_groups": len({cases[r["case"]]["source_group"] for r in results}),
               "main_conditions": count(r["passed"] for r in results if r["condition"] in ("stream", "summary", "full", "autonomous")),
               "diagnostic_controls": count(r["passed"] for r in results if r["condition"] in ("gold", "centralized", "no_communication")),
               "completed_attempt_responses": sum(len(s["records"]) for s in saved_by_episode.values()),
               "interrupted_attempt_responses": sum(r["received_responses"] for r in interruptions),
               "infrastructure_interrupted_attempts": len(interruptions),
               "sent_without_received_response": len(interruptions),
               "controller_delivery_errors": len(delivery_errors),
               "delivery_error_received_responses": sum(e["received_responses"] for e in delivery_errors),
               "runtime_recovered_unsubmitted_responses": len(recovered),
               "sent_without_any_recovered_response": len(interruptions) - len(recovered),
               "budget_comparable_to_local_runs": False}
    output, contexts = [], {}
    for result in results:
        episode = result["episode"]
        saved = saved_by_episode[episode]
        records = saved["records"]
        probes = [t for t in result.get("trace", []) if t.get("stage") == "update"]
        errors = [t for t in probes if not t["grade"]["passed"]]
        notes = [t for t in result.get("trace", []) if t.get("stage") == "note"]
        decisions = result.get("decisions", [])
        root = [d for d in decisions if not d["path"]]
        continuations = [d for d in decisions if d["path"]]
        grade = result.get("terminal", result.get("grade", {}))
        field_checks = grade.get("correct_fields", {})
        if not field_checks and grade.get("format_valid") and "gold" in grade:
            expected = flat_fields(grade["gold"])
            observed = flat_fields(json.loads(records[-1]["raw"]))
            field_checks = {name: name in observed and type(observed[name]) is type(value)
                            and observed[name] == value for name, value in expected.items()}
        context_loads = {}
        for record in records:
            packet = record["packet"]
            rendered = relay.render(packet)
            # State values supplied by diagnostic conditions are intentional public inputs.
            for forbidden in ('"source_group"', '"provenance"', '"winning_first_moves"',
                              '"required_role_by_dependency"', '"correct_fields"', '"expected"'):
                if forbidden in rendered:
                    raise AssertionError((episode, forbidden))
            if result["case"] in rendered:
                raise AssertionError("Private case ID exposed")
            previous = contexts.setdefault(packet["context"], record["candidate_id"])
            if previous != record["candidate_id"]:
                raise AssertionError("Candidate identity changed within a context")
            load = context_loads.setdefault(packet["context"], {
                "candidate_id": record["candidate_id"], "requests": 0,
                "delivered_bytes": 0, "largest_public_transcript_bytes": 0,
                "unique_visible_event_ids": set()})
            load["requests"] += 1
            load["delivered_bytes"] += len(rendered.encode("utf-8"))
            transcript = "\n".join(m["content"] for m in packet["messages"])
            load["largest_public_transcript_bytes"] = max(
                load["largest_public_transcript_bytes"], len(transcript.encode("utf-8")))
            load["unique_visible_event_ids"].update(re.findall(r"\be\d{5}\b", transcript))
        for load in context_loads.values():
            load["visible_event_id_count"] = len(load.pop("unique_visible_event_ids"))
        output.append({
            "episode": episode, "attempt_episode": result["attempt_episode"], "attempt_run": result["attempt_run"],
            "case": result["case"], "domain": result["domain"],
            "level": result["level"], "condition": result["condition"], "passed": result["passed"],
            "pass_definition": ("execution_and_all_conditional_plans_and_commitments"
                                if result["domain"] == "planning"
                                else "all_terminal_fields; intermediate_probes_are_diagnostics"),
            "status": result.get("status", "completed"), "responses": len(records),
            "contexts": len({r["candidate_id"] for r in records}),
            "final_format": grade.get("format_valid"), "final_fields": count(field_checks.values()),
            "final_field_checks": field_checks,
            "probe_submissions": count(t["grade"]["passed"] for t in probes),
            "probe_fields": count(v for t in probes for v in t["grade"].get("correct_fields", {}).values()),
            "first_probe_error": errors[0]["turn"] if errors else None,
            "probe_errors": [{"turn": t["turn"], "raw": t["raw"], "grade": t["grade"]} for t in errors],
            "note_bytes": [t.get("bytes") for t in notes],
            "first_move_winning": count(d["winning"] for d in root),
            "decision_format": count(d["format_valid"] for d in decisions),
            "decision_legal": count(d["legal"] for d in decisions),
            "conditional_plan": count(d.get("policy_complete_correct") for d in decisions),
            "continuation_winning": count(d["winning"] for d in continuations),
            "continuation_commitment": count(d.get("matches_prior_commitment") for d in continuations),
            "execution_passed": result.get("execution_passed"), "decisions": decisions,
            "communication_exchanges": len(result.get("communication", [])),
            "communication_bytes": result.get("message_bytes"),
            "contacted_roles": result.get("contacted_roles"),
            "required_source_coverage": result.get("required_source_coverage"),
            "communication": result.get("communication", []),
            "context_loads": context_loads,
            "delivered_input_bytes": sum(len(r["delivered_prompt"].encode("utf-8")) for r in records),
            "output_bytes": sum(len(r["raw"].encode("utf-8")) for r in records)})
    if len(set(contexts.values())) != len(contexts):
        raise AssertionError("One candidate instance served different contexts")
    by_group = defaultdict(list)
    for item in output:
        by_group[item["domain"], item["level"], item["condition"]].append(item)
    groups = [{"domain": k[0], "level": k[1], "condition": k[2],
               "strict": count(r["passed"] for r in values), "episodes": [r["episode"] for r in values]}
              for k, values in sorted(by_group.items())]
    joint = []
    for condition in ("autonomous", "centralized", "no_communication"):
        subset = [r for r in output if r["domain"] == "cooperation" and r["level"] == 4 and r["condition"] == condition]
        assert len(subset) == 4
        joint.append({"condition": condition, "individual": count(r["passed"] for r in subset),
                      "all_four_worlds": all(r["passed"] for r in subset)})
    audit = {"analysis_version": 2, "summary": summary, "episodes": output, "groups": groups, "L4_joint_worlds": joint,
             "infrastructure_interruptions": interruptions,
             "controller_delivery_errors": delivery_errors,
             "runtime_recovered_unsubmitted": recovered,
             "verified_contexts": len(contexts), "source_fingerprints_match": True,
             "saved_results_match_replay": True, "private_metadata_screen_passed": True,
             "independent_transport_and_tool_audit": False,
             "model_token_usage": None, "estimated_currency_cost": None,
             "script_sha256": sha256(Path(__file__).read_bytes()).hexdigest()}
    runtime_path = directory / "runtime_audit.json"
    if runtime_path.exists():
        runtime = json.loads(runtime_path.read_bytes())
        audit["post_hoc_runtime_audit"] = {"artifact": str(runtime_path.resolve()),
                                           "sha256": sha256(runtime_path.read_bytes()).hexdigest(),
                                           "summary": runtime["summary"], "limits": runtime["limits"]}
        audit["platform_token_telemetry"] = runtime["summary"]["platform_token_totals"]
    target = directory / report_name
    with target.open("x", encoding="utf-8") as stream:
        json.dump(audit, stream, ensure_ascii=False, indent=2)
    print(json.dumps({"summary": summary, "groups": groups, "L4_joint_worlds": joint}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--report-name", default="analysis.json")
    args = parser.parse_args()
    analyze(args.out, args.report_name)
