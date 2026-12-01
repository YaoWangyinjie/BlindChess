"""Expanded corpus regression checks at the normal native-agent entry point."""
from collections import defaultdict
from dataclasses import replace
import json
from types import SimpleNamespace
import unittest

from blindchess_v2.budget import AuditedBackend
from blindchess_v2.core import gold_answer, role_directory
from blindchess_v3 import ladder
from . import curriculum, plans, run
from .protocol import BUDGET
from .test_orchestration import scripted
from .test_run import Endpoint


class CurriculumTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases, cls.manifest = curriculum.load()

    def test_existing_49_cases_preserve_their_original_fields(self):
        lookup = {c["id"]: c for c in self.cases}
        for old in ladder.build_cases() + plans.build_cases():
            self.assertTrue(all(lookup[old["id"]][key] == value for key, value in old.items()))
        self.assertEqual(self.cases, curriculum.build_cases())

    def test_new_history_levels_preserve_target_answers_and_increase_dependency_span(self):
        grouped = defaultdict(list)
        for c in self.cases:
            if c["id"].startswith("new-") and c["domain"] in {"context", "dialogue"}:
                grouped[c["family"], c["world"]].append(c)
        self.assertEqual(len(grouped), 16)
        for rows in grouped.values():
            lengths = [len(c["events"]) for c in rows]
            self.assertEqual(lengths, sorted(set(lengths)))
            answer = gold_answer(rows[0], ladder.boards_at(rows[0]))
            self.assertTrue(all(gold_answer(c, ladder.boards_at(c)) == answer for c in rows))

    def test_every_cooperation_case_runs_all_controls_in_all_native_adapters(self):
        groups = defaultdict(list)
        for case in self.cases:
            if case["domain"] != "cooperation":
                continue
            groups[case["pair_id"]].append(case)
            for agent in run.SYSTEMS:
                for condition in run.orchestration.CONDITIONS:
                    with self.subTest(case=case["id"], agent=agent, condition=condition):
                        endpoint = Endpoint(scripted(case))
                        ledger = AuditedBackend(endpoint, BUDGET, lambda m: 10)
                        row = run.execute_episode(case, condition, agent, agent, endpoint, ledger)
                        self.assertTrue(row["passed"], row)
                        self.assertEqual(len(row["model_calls"]), ledger.calls)
                        opened = {e["session_id"] for e in row["session_events"] if e["event"] == "open"}
                        closed = {e["session_id"] for e in row["session_events"] if e["event"] == "close"}
                        self.assertEqual(opened, closed)
        for rows in groups.values():
            self.assertTrue(all(role_directory(c) == role_directory(rows[0]) for c in rows))

    def test_expanded_schedule_and_budget_overrides(self):
        jobs = run.schedule(self.cases, None, ["stream", "full", "autonomous"])
        self.assertEqual(len(jobs), 150)
        budget = run.effective_budget(SimpleNamespace(max_calls=1024, context_tokens=65536,
                                                      output_tokens=2048, total_tokens=8388608))
        check = run.budget_preflight(jobs, "reference", "reference", budget)
        self.assertTrue(check["valid"], check["errors"])
        long = max((c for c in self.cases if c["domain"] in {"context", "dialogue"}), key=lambda c: len(c["events"]))
        failed = run.budget_preflight([(long, "stream")], "reference", "reference", BUDGET)
        self.assertFalse(failed["valid"])
        self.assertEqual(failed["checks"][0]["minimum_completion_calls"], 688)
        with self.assertRaises(ValueError):
            run.effective_budget(SimpleNamespace(context_tokens=1024, output_tokens=2048))


if __name__ == "__main__":
    unittest.main()
