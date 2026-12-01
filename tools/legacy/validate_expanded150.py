"""Privileged offline validation and public first-request export for expanded150."""
import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path

from blindchess_v2.core import gold_answer, grade_state
from blindchess_v3 import ladder
from blindchess_v4 import curriculum, dialogue, plans, orchestration
from blindchess_v4.test_environments import scripted_player


class FirstPacket(BaseException):
    def __init__(self, messages, schema):
        self.packet = {"messages": messages, "schema": schema}


class Capture:
    session_id = "public-export"

    def __call__(self, messages, schema):
        raise FirstPacket(messages, schema)


def first_packet(case):
    actor = Capture()
    try:
        if case["domain"] == "planning":
            plans.run_episode(case, actor, "full")
        elif case["domain"] == "cooperation":
            orchestration.run_episode(case, actor, None, "autonomous")
        else:
            dialogue.run_episode(case, actor, "stream")
    except FirstPacket as request:
        return request.packet
    raise AssertionError("Task emitted no initial request")


def correct_state_actor(case):
    index = 0
    def answer(messages, schema):
        nonlocal index
        if schema == dialogue.NOTE:
            return json.dumps({"note": dialogue.checkpoint_state(case, case["checkpoints"][0])})
        if schema == dialogue.query_schema(case["query"]):
            return json.dumps(gold_answer(case, ladder.boards_at(case)))
        index += 1
        query = dialogue.probe_query(case["events"][index - 1], index)
        return json.dumps(gold_answer({"query": query}, ladder.boards_at(case, index)))
    return answer


def validate(cases):
    checks, packets, groups = [], [], defaultdict(list)
    for number, case in enumerate(cases, 1):
        packet = first_packet(case)
        visible = json.dumps(packet, ensure_ascii=False)
        for forbidden in ("source_group", "winning_first_moves", "required_role_by_dependency", "counterfactual_variant"):
            if forbidden in visible:
                raise AssertionError("Private metadata entered participant input")
        packets.append({"public_id": f"E{number:03d}", **packet})
        row = {"case": case["id"], "public_id": f"E{number:03d}", "checks": {}}
        if case["domain"] == "planning":
            for mode in plans.CONDITIONS:
                actor = scripted_player(case)
                result = plans.run_episode(case, actor, mode, receiver=actor)
                expected = result["passed"] or (mode == "given_plan" and case["mate_in"] == 1
                                                  and result["status"] == "diagnostic_not_applicable")
                if not expected:
                    raise AssertionError((case["id"], mode, result))
                row["checks"][mode] = result["status"]
        elif case["domain"] == "cooperation":
            groups[case["pair_id"]].append(case)
            row["checks"]["joint_world_audit"] = "verified_by_corpus_audit"
        else:
            for mode in dialogue.CONDITIONS:
                actor = correct_state_actor(case)
                result = dialogue.run_episode(case, actor, mode, receiver=actor)
                if not result["passed"] or result["first_observed_probe_error"] is not None:
                    raise AssertionError((case["id"], mode, result.get("status")))
                row["checks"][mode] = result["status"]
            boards = ladder.boards_at(case)
            wrong = gold_answer(case, boards)
            first = next(iter(wrong["pieces"]))
            wrong["pieces"][first] = "P" if wrong["pieces"][first] == "." else "."
            grade = dialogue.score(case["query"], json.dumps(wrong), boards)
            if grade["passed"] or not grade["format_valid"]:
                raise AssertionError("Factual and format errors were not separated")
            if dialogue.score(case["query"], "invalid JSON", boards)["format_valid"]:
                raise AssertionError("Malformed output accepted")
            row["checks"]["wrong_state_and_format_separated"] = True
            if case["provenance"]["comparison"] == "counterfactual":
                groups[case["pair_id"]].append(case)
        checks.append(row)
    negatives = []
    for group, rows in groups.items():
        first = rows[0]
        answer = gold_answer(first) if first["domain"] == "cooperation" else gold_answer(first, ladder.boards_at(first))
        passed = []
        for case in rows:
            grade = (grade_state(case, json.dumps(answer)) if case["domain"] == "cooperation" else
                     dialogue.score(case["query"], json.dumps(answer), ladder.boards_at(case)))
            passed.append(grade["passed"])
        if sum(passed) != 1:
            raise AssertionError("Fixed-answer diagnostic does not discriminate worlds")
        negatives.append({"group": group, "instances": len(rows), "fixed_world_answer_passed": sum(passed)})
    return {"scope": "privileged_scripted_validation", "model_generations": 0,
            "cases_checked": len(checks), "checks": checks, "fixed_answer_controls": negatives}, packets


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    cases, corpus = curriculum.load()
    # Rebuild and compare every case, then independently replay all controls.
    if cases != curriculum.build_cases():
        raise ValueError("Frozen corpus differs from its generator")
    curriculum.audit(cases)
    report, packets = validate(cases)
    report["cases_sha256"] = corpus["sha256"]
    report["validation_source_sha256"] = sha256(Path(__file__).read_bytes()).hexdigest()
    artifacts = {"verification.json": json.dumps(report, ensure_ascii=False, indent=2),
                 "public_starters.jsonl": "".join(json.dumps(p, ensure_ascii=False) + "\n" for p in packets)}
    args.out.mkdir(parents=True, exist_ok=True)
    if any((args.out / name).exists() for name in artifacts):
        raise FileExistsError("Choose a fresh validation directory")
    for name, text in artifacts.items():
        with (args.out / name).open("x", encoding="utf-8") as stream:
            stream.write(text)
    print(json.dumps({"cases_checked": len(cases), "state_mode_episodes": 104 * len(dialogue.CONDITIONS),
                      "planning_mode_checks": 22 * len(plans.CONDITIONS),
                      "counterfactual_control_groups": len(report["fixed_answer_controls"]), "model_generations": 0}))


if __name__ == "__main__":
    main()
