"""Offline-only release checks. Never launches a candidate or a model backend."""
from __future__ import annotations

import json
import argparse
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from blindchess_v5 import VERSION, relay
from blindchess_v5.curriculum import DATA, audit
from blindchess_v5.native import preflight
from blindchess_v5.tasks import advance
from blindchess_v5.transport import public_request, digest, encoded, save


def main():
    parser = argparse.ArgumentParser(description="Offline structural validation; never overwrites historical evidence")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    source_tag = digest(encoded(relay.sources()))[:12]
    destination = args.out or ROOT / "blindchess_v5/validation" / ("revision_" + source_tag)
    if destination.exists():
        raise ValueError("Validation directory already exists; choose a new --out to preserve prior results")
    destination.mkdir(parents=True, exist_ok=False)
    legacy = json.loads((ROOT / "blindchess_v5/validation/legacy_preservation_20261201.json").read_bytes())
    changed = [name for name, old in legacy["files"].items() if digest((ROOT / name).read_bytes()) != old]
    if changed:
        raise ValueError("Legacy evidence changed: " + str(changed))
    cases = json.loads((DATA / "cases.json").read_bytes())
    report = audit(cases)
    first_packets, budgets = [], []
    for index, case in enumerate(cases):
        modes = ("autonomous", "fixed", "centralized", "no_communication") if case["domain"] == "cooperation" else (
            "stream", "packed", "gold", "summary", "handoff", "gold_memory")
        for condition in modes:
            pending = advance(case, condition, f"D{index:03d}", [])["pending"]
            public = public_request(pending)
            assert case["id"] not in public.prompt
            first_packets.append({"case": case["id"], "condition": condition,
                                  "bytes": len(public.prompt.encode()), "sha256": public.prompt_sha256})
        condition = "autonomous" if case["domain"] == "cooperation" else "stream"
        for agent in ("bare", "reference", "smolagents", "autogen"):
            budgets.append({"case": case["id"], "condition": condition, "agent": agent,
                            **preflight(case, condition, agent, agent, 192)})
    save(destination / "dependency_budget_audit.json", report)
    save(destination / "public_first_packet_checks.json", first_packets)
    save(destination / "native_call_preflight.json", budgets)
    tests = subprocess.run([sys.executable, "-X", "utf8", "-m", "unittest", "blindchess_v5.test_revision", "-v"],
                           cwd=ROOT, capture_output=True, encoding="utf-8")
    (destination / "unit_tests.txt").write_text(tests.stdout + tests.stderr, encoding="utf-8")
    if tests.returncode:
        raise RuntimeError("Offline regression failed; inspect unit_tests.txt")
    prepared = destination / "prepared_only"
    spec = json.loads((ROOT / "blindchess_v5/prepare.spec.json").read_bytes())
    if not prepared.exists():
        relay.initialize(prepared, spec)
    else:
        relay.load(prepared)
    assert all(not relay.state(prepared, j["episode"])["records"] for j in spec["jobs"])
    old_frozen = json.loads((ROOT / "blindchess_v4/validation/hard_codex_20261130/private/manifest.json").read_bytes())
    assert all(digest((ROOT / name).read_bytes()) == value for name, value in old_frozen["source_hashes"].items())
    result = {"version": VERSION, "candidate_model_calls": 0, "real_candidate_episodes": 0,
              "checks": "developer fixtures, chess-rule replay, dependencies, byte budgets and public first packets only",
              "legacy_files_unchanged": len(legacy["files"]), "old_source_closure_unchanged": len(old_frozen["source_hashes"]),
              "instances": len(cases), "public_first_packets": len(first_packets),
              "single_bit_interventions": report["single_history_bit_interventions_checked"],
              "quartet_groups": len(report["pair_checks"]), "unit_tests_exit_code": tests.returncode,
              "new_source_hashes": relay.sources(), "dataset_sha256": digest((DATA / "cases.json").read_bytes()),
              "validator_sha256": digest(Path(__file__).read_bytes()),
              "limits": ["Codex live integration not exercised", "no empirical difficulty evidence",
                         "only two procedural source families", "no OS hard isolation claim",
                         "Codex aggregate token limit is a between-turn soft stop; native ledger reserves tokens"]}
    save(destination / "verification.json", result)
    print(json.dumps({k: v for k, v in result.items() if k != "new_source_hashes"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
