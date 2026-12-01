"""Export current public packets and a model-unbound pilot schedule, without inference."""
import argparse
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import re

from blindchess_v2 import foundations
from blindchess_v4 import curriculum, run
from blindchess_v4.protocol import BUDGET
from scripts.validate_expanded150 import first_packet


def write(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)


def prepare(out):
    out.mkdir(parents=True, exist_ok=True)
    cases, corpus = curriculum.load()
    lookup = {c["id"]: c for c in cases}
    basics, metadata = foundations.load_cases()
    basics = [{**c, "suite": "foundations"} for c in basics]
    history = ["rook_return-L1-w0", "rook_return-L1-w1", "adopt_king_line-L2-w0", "adopt_king_line-L2-w1"]
    planning = ["plan-l2-queen-king", "plan-l3-queen-block"]
    worlds = [c for c in cases if c["domain"] == "cooperation" and c["level"] == 2
              and c["source_group"] == "cooperation-evidence_routing-00"]
    assert len(worlds) == 4
    phases = []

    def phase(name, suite, selected, systems, conditions):
        jobs, preflight = [], {}
        for agent in systems:
            pairs = [(c, mode) for c in selected for mode in conditions(c)]
            check = run.budget_preflight(pairs, agent, agent, BUDGET)
            if not check["valid"]:
                raise AssertionError(check)
            preflight[agent] = check
            jobs.extend({"case": c["id"], "condition": mode, "agent": agent, "receiver": agent}
                        for c, mode in pairs)
        phases.append({"phase": name, "suite": suite, "jobs": jobs, "preflight": preflight})

    phase("A_foundation_calibration", "foundations", basics, ["bare"], lambda c: ["gold"])
    phase("B_core_contrasts", "expanded150", [lookup[cid] for cid in history + planning], run.SYSTEMS,
          lambda c: ["gold", "full"] if c["domain"] == "planning" else ["gold", "stream"])
    phase("C_plan_execution_diagnostic", "expanded150", [lookup[cid] for cid in planning], run.SYSTEMS,
          lambda c: ["given_plan"])
    phase("D_routing_controls", "expanded150", worlds, run.SYSTEMS,
          lambda c: ["autonomous", "fixed", "centralized", "no_communication"])
    total = sum(len(p["jobs"]) for p in phases)
    assert total == 152
    write(out / "next_pilot_jobs.json", {
        "scope": "prepared_development_schedule_not_an_executed_or_authorized_paid_run",
        "model": None, "model_generations": 0, "repeats": 1, "budget_per_episode": asdict(BUDGET),
        "suite_sha256": {"expanded150": corpus["sha256"], "foundations": metadata["cases_sha256"]},
        "runtime_source_hashes": run.source_hashes(), "planned_episodes": total, "phases": phases,
        "limitations": ["Run phases separately after model selection and interface calibration.",
                        "Token lengths, monetary price and elapsed cost remain unmeasured.",
                        "This is a diagnostic pilot, not an agent ranking or independent held-out test.",
                        "Memory, fixed-note cross-adapter handoff and long-level trials require a subsequent frozen batch."]})
    packets = out / "public_starters.jsonl"
    with packets.open("x", encoding="utf-8") as stream:
        for index, case in enumerate(cases, 1):
            stream.write(json.dumps({"public_id": f"E{index:03d}", **first_packet(case)}, ensure_ascii=False) + "\n")
    log = out / "tests.txt"
    text = log.read_bytes()
    # Tee-Object uses UTF-16 on Windows PowerShell and UTF-8 on newer PowerShell.
    decoded = text.decode("utf-16" if text.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
    match = re.search(r"Ran (\d+) tests in ([0-9.]+)s", decoded)
    if not match or decoded.rstrip().splitlines()[-1].strip() != "OK":
        raise AssertionError("A complete passing unittest log is required")
    files = [packets, out / "next_pilot_jobs.json", log]
    write(out / "audit.json", {
        "date": "2026-11-30", "kind": "offline_harness_and_reporting_audit", "real_model_generations": 0,
        "tests_passed": int(match[1]), "test_seconds": float(match[2]), "cases": len(cases),
        "candidate_code_policy": "forbidden", "source_hashes": run.source_hashes(),
        "additional_source_hashes": {name: sha256(Path(name).read_bytes()).hexdigest() for name in
                                     ("blindchess_v4/report.py", "blindchess_v4/test_report.py",
                                      "blindchess_v4/test_orchestration.py", "scripts/prepare_harness_audit.py")},
        "artifacts": {p.name: sha256(p.read_bytes()).hexdigest() for p in files},
        "runtime_change": "Publish the coordinator request and reply UTF-8 byte allowance.",
        "historical_artifacts": "Prior runs and public exports are preserved under their original source fingerprints."})
    print(json.dumps({"tests_passed": int(match[1]), "public_packets": len(cases),
                      "planned_episodes": total, "real_model_generations": 0}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    prepare(parser.parse_args().out)
