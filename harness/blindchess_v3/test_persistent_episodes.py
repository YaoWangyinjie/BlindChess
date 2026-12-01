"""Exercise persistent sessions through real task engines and audited calls."""
from contextlib import contextmanager
from dataclasses import replace
import json
import unittest

from blindchess_v2.budget import AuditedBackend
from . import ladder, plans
from .run import BUDGET, execute_episode
from .test_plans import scripted_player


class TaskBackend:
    """Referee-aware fixture only; never a candidate used in model evaluation."""

    def __init__(self, answer):
        self.answer = answer
        self.schema = None

    @contextmanager
    def use_schema(self, schema):
        previous = self.schema
        self.schema = schema
        try:
            yield
        finally:
            self.schema = previous

    def call_with_limit(self, messages, cap):
        text = self.answer(messages, self.schema)
        return text, {"prompt_tokens": 10, "completion_tokens": 10}, "stop"


class PersistentEpisodeTests(unittest.TestCase):
    def test_every_planning_condition_forks_complete_candidate_state(self):
        for case in plans.build_cases():
            for mode in plans.CONDITIONS:
                with self.subTest(case=case["id"], mode=mode):
                    backend = TaskBackend(scripted_player(case))
                    ledger = AuditedBackend(backend, BUDGET, lambda messages: 10)
                    row = execute_episode(case, mode, "bare", "bare", backend, ledger, "persistent")
                    if mode == "given_plan" and case["mate_in"] == 1:
                        self.assertEqual(row["status"], "diagnostic_not_applicable")
                        self.assertEqual(ledger.calls, 0)
                        continue
                    self.assertTrue(row["passed"], row)
                    decisions = [t for t in row["trace"] if t["phase"] == "decision"]
                    self.assertEqual(len({t["session_id"] for t in decisions}), len(decisions))
                    forks = [e for e in row["session_events"] if e["event"] == "fork"]
                    self.assertEqual(len(forks), len(decisions) - int(mode != "given_plan"))
                    self.assertEqual(ledger.calls, len(row["model_calls"]))
                    self.assertEqual(ledger.consumed_tokens, ledger.calls * 20)
                    opened = {e["session_id"] for e in row["session_events"] if e["event"] == "open"}
                    closed = {e["session_id"] for e in row["session_events"] if e["event"] == "close"}
                    self.assertEqual(opened, closed)

    def test_reference_private_review_is_cleared_by_summary_and_handoff(self):
        case = next(c for c in ladder.build_cases() if c["family"] == "adopt_king_line" and c["level"] == 2)
        for mode in ("retain_note", "summary", "handoff", "gold_memory"):
            with self.subTest(mode=mode):
                def answer(messages, schema):
                    properties = schema["properties"]
                    if "record" in properties:
                        # A unique marker detects private-state leakage after reset.
                        return '{"record":"PRIVATE_PREFIX_SECRET"}'
                    if "review" in properties:
                        return '{"review":"Review of the candidate."}'
                    if "note" in properties:
                        return '{"note":"ONLY_TRANSFER_THIS"}'
                    return json.dumps({"pieces": {}, "turn": "white"})

                backend = TaskBackend(answer)
                ledger = AuditedBackend(backend, BUDGET, lambda messages: 10)
                row = execute_episode(case, mode, "reference", "reference", backend, ledger, "persistent")
                self.assertEqual(row["status"], "completed", row)
                cut = case["checkpoints"][0]
                # Each task turn uses four stages; a handover note adds one turn.
                after_reset_review = row["model_calls"][(cut + 1) * 4]
                text = json.dumps(after_reset_review["messages"])
                self.assertEqual("PRIVATE_PREFIX_SECRET" in text, mode == "retain_note")
                events = row["session_events"]
                self.assertEqual(sum(e["event"] == "reset" for e in events), int(mode != "retain_note"))
                if mode == "handoff":
                    self.assertEqual(after_reset_review["actor"], "receiver")

    def test_budget_failure_keeps_earlier_trace_and_shared_accounting(self):
        case = next(c for c in ladder.build_cases() if c["family"] == "rook_return" and c["level"] == 1)
        backend = TaskBackend(lambda messages, schema: '{"pieces":{"g1":"."},"turn":"white"}')
        ledger = AuditedBackend(backend, replace(BUDGET, max_calls=1), lambda messages: 10)
        row = execute_episode(case, "stream", "bare", "bare", backend, ledger, "persistent")
        self.assertEqual(row["status"], "budget_or_interface_error")
        self.assertEqual(row["error"], "call_budget")
        self.assertEqual(len(row["trace"]), 1)
        self.assertEqual(len(row["model_calls"]), 2)
        self.assertEqual(ledger.calls, 1)
        self.assertEqual(row["model_calls"][1]["status"], "error")
        self.assertEqual(ledger.consumed_tokens, 20)


if __name__ == "__main__":
    unittest.main()
