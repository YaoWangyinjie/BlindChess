"""Check reporting denominators, partial runs and provenance without model inference."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

from . import curriculum, report, run
from .test_orchestration import scripted
from .test_run import Endpoint
from blindchess_v2.budget import AuditedBackend
from .protocol import BUDGET


def result(cid, mode="stream", passed=True, **extra):
    return {"case": cid, "condition": mode, "passed": passed, "status": "completed",
            "budget": {"calls": 1, "consumed_tokens": 20, "usage_complete": True}, **extra}


class ReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases, cls.corpus = curriculum.load()
        cls.lookup = {c["id"]: c for c in cls.cases}

    def test_paired_worlds_and_resource_failures_stay_in_denominator(self):
        ids = ["rook_return-L1-w0", "rook_return-L1-w1"]
        rows = [result(ids[0]), result(ids[1], passed=False, status="budget_or_interface_error", error="call_budget",
                trace=[{"stage": "update", "turn": 3, "grade": {"passed": False}}])]
        group = report.summarize(rows, self.lookup)[0]
        self.assertEqual(group["strict"], {"correct": 1, "observed": 2})
        self.assertEqual(group["joint_worlds"], {"complete_groups": 1, "all_passed": 0, "incomplete_groups": 0})
        self.assertEqual(group["failure_labels"], {"resource_limit": 1, "intermediate_state_error": 1})
        self.assertEqual(group["first_observed_errors"], [{"case": ids[1], "turn": 3}])
        partial = report.summarize(rows[:1], self.lookup)[0]
        self.assertEqual(partial["joint_worlds"]["complete_groups"], 0)
        self.assertEqual(partial["joint_worlds"]["incomplete_groups"], 1)

    def test_not_applicable_and_unobserved_plans_are_not_scored_as_failures(self):
        plans = [c for c in self.cases if c["domain"] == "planning"]
        rows = [result(plans[0]["id"], "given_plan", passed=False, status="diagnostic_not_applicable"),
                result(plans[1]["id"], "given_plan", decisions=[{"format_valid": True, "legal": True,
                       "winning": True, "matches_prior_commitment": None}], execution_passed=True)]
        group = report.summarize(rows, self.lookup)[0]
        self.assertEqual(group["strict"], {"correct": 1, "observed": 1})
        self.assertEqual(group["not_applicable"], 1)
        self.assertEqual(group["planning_winning"]["observed"], 1)
        self.assertEqual(group["conditional_plan"]["observed"], 0)
        self.assertEqual(group["prior_commitment"]["observed"], 0)

    def test_format_state_and_incomplete_accounting_are_distinct(self):
        cid = "rook_return-L1-w0"
        rows = [result(cid, passed=False, terminal={"format_valid": False, "passed": False}),
                result("rook_return-L1-w1", passed=False, terminal={"format_valid": True, "passed": False,
                       "correct_fields": {"turn": True, "castling": False}},
                       budget={"calls": 2, "consumed_tokens": 40, "usage_complete": False})]
        group = report.summarize(rows, self.lookup)[0]
        self.assertEqual(group["failure_labels"], {"output_format": 1, "state_or_rule_unattributed": 1})
        self.assertEqual(group["state_fields"], {"correct": 1, "observed": 2})
        self.assertEqual(group["accounting_incomplete"], 1)
        self.assertEqual(group["recorded_tokens"], 60)

    def write_run(self, directory):
        path = Path(directory) / "fixture.jsonl"
        ids = ["rook_return-L1-w0", "rook_return-L1-w1"]
        manifest = {"protocol_version": 4, "suite": "expanded150", "cases_sha256": self.corpus["sha256"], "agent": "bare",
                    "receiver": "bare", "model_source": {"kind": "scripted_fixture"}, "budget": {},
                    "jobs": [{"case": cid, "condition": "stream"} for cid in ids]}
        sidecar = path.with_suffix(".jsonl.manifest.json")
        sidecar.write_text(json.dumps(manifest), encoding="utf-8")
        row = result(ids[0], config={**manifest, "manifest_sha256": sha256(sidecar.read_bytes()).hexdigest()})
        path.write_text(json.dumps(row) + "\n", encoding="utf-8")
        return path, row

    def test_partial_run_is_reported_and_config_or_duplicate_results_rejected(self):
        with tempfile.TemporaryDirectory(dir=run.WORKSPACE) as directory:
            path, row = self.write_run(directory)
            summary = report.build_report([path])["runs"][0]
            self.assertFalse(summary["complete"])
            self.assertEqual(summary["missing_jobs"], [["rook_return-L1-w1", "stream"]])
            path.write_text((json.dumps(row) + "\n") * 2, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "duplicate"):
                report.load_run(path)
            forged = deepcopy(row)
            forged["config"]["agent"] = "autogen"
            path.write_text(json.dumps(forged) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "configuration"):
                report.load_run(path)
            forged["config"] = row["config"]
            forged["config"]["manifest_sha256"] = "wrong"
            path.write_text(json.dumps(forged) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "configuration"):
                report.load_run(path)

    def test_real_cooperation_runner_rows_can_be_summarized(self):
        # Privileged scripted final answers verify plumbing, not communication efficacy.
        pair = next(c["pair_id"] for c in self.cases if c["domain"] == "cooperation")
        cases = [c for c in self.cases if c.get("pair_id") == pair]
        self.assertEqual(len({c["pair_id"] for c in cases}), 1)
        rows = []
        for case in cases:
            endpoint = Endpoint(scripted(case))
            ledger = AuditedBackend(endpoint, BUDGET, lambda m: 10)
            row = run.execute_episode(case, "autonomous", "bare", "bare", endpoint, ledger)
            row.update(case=case["id"], budget=ledger.snapshot())
            rows.append(row)
        group = report.summarize(rows, self.lookup)[0]
        self.assertEqual(group["strict"], {"correct": 4, "observed": 4})
        self.assertEqual(group["final_format"], {"correct": 4, "observed": 4})
        self.assertEqual(group["joint_worlds"]["all_passed"], 1)
        self.assertEqual(group["communication_exchanges"], 8)
        self.assertEqual(len(group["required_source_coverage"]), 4)

    def test_wrong_first_move_does_not_create_an_observed_continuation(self):
        case = next(c for c in self.cases if c["domain"] == "planning")
        row = result(case["id"], "full", passed=False, execution_passed=False,
                     decisions=[{"path": [], "format_valid": True, "legal": True, "winning": False}])
        group = report.summarize([row], self.lookup)[0]
        self.assertEqual(group["first_move_winning"], {"correct": 0, "observed": 1})
        self.assertEqual(group["continuation_winning"], {"correct": 0, "observed": 0})
        self.assertEqual(group["strict"], {"correct": 0, "observed": 1})


if __name__ == "__main__":
    unittest.main()
