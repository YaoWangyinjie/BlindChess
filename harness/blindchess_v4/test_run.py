"""Offline checks for native-session dispatch, accounting and run manifests."""
from contextlib import contextmanager, redirect_stdout
from dataclasses import replace
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from blindchess_v2.budget import AuditedBackend
from blindchess_v2.core import gold_answer
from blindchess_v3 import ladder
from . import plans, run
from .protocol import BUDGET
from .test_environments import scripted_player


class Endpoint:
    """Privileged test fixture; no real model or external service."""
    def __init__(self, answer):
        self.answer = answer
        self.schema = None
        self.caps = []

    @contextmanager
    def use_schema(self, schema):
        previous, self.schema = self.schema, schema
        try:
            yield
        finally:
            self.schema = previous

    def call_with_limit(self, messages, cap):
        self.caps.append(cap)
        return self.answer(messages, self.schema), {"prompt_tokens": 10, "completion_tokens": 10}, "stop"


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.case = next(c for c in ladder.build_cases() if c["id"] == "rook_return-L1-w0")

    def check_closed_and_accounted(self, row, ledger):
        opens = {e["session_id"] for e in row["session_events"] if e["event"] == "open"}
        closes = {e["session_id"] for e in row["session_events"] if e["event"] == "close"}
        self.assertEqual(opens, closes)
        completed = [c for c in row["model_calls"] if c["status"] == "completed"]
        self.assertEqual(ledger.calls, len(completed))
        self.assertEqual(ledger.consumed_tokens, 20 * ledger.calls)
        for call in completed:
            record = ledger.records[call["ledger_attempt"] - 1]
            self.assertEqual(call["raw"], record["text"])
            self.assertEqual(call["usage"], record["usage"])

    def test_all_native_adapters_use_v4_state_engine(self):
        expected = gold_answer(self.case, ladder.boards_at(self.case))

        def answer(messages, schema):
            if schema is None:
                return "The submitted fields must match the supplied current state."
            properties = schema["properties"]
            if "record" in properties:
                return '{"record":"Preserved supplied state."}'
            if "review" in properties:
                return '{"review":"Candidate matches supplied facts."}'
            if "name" in properties:
                return json.dumps({"name": "final_answer", "arguments": {"answer": expected}})
            return json.dumps(expected)

        for agent, calls in (("bare", 1), ("reference", 4), ("smolagents", 1), ("autogen", 2)):
            with self.subTest(agent=agent):
                endpoint = Endpoint(answer)
                ledger = AuditedBackend(endpoint, BUDGET, lambda messages: 10)
                row = run.execute_episode(self.case, "gold", agent, agent, endpoint, ledger)
                self.assertTrue(row["passed"], row)
                self.assertEqual(ledger.calls, calls)
                self.assertEqual(endpoint.caps, [2048] * calls)
                self.assertIn("every square not listed is empty", json.dumps(row["model_calls"]))
                self.check_closed_and_accounted(row, ledger)

    def test_persistent_planning_has_real_branches_without_note_requests(self):
        case = plans.build_cases()[5]
        endpoint = Endpoint(scripted_player(case))
        ledger = AuditedBackend(endpoint, BUDGET, lambda messages: 10)
        row = run.execute_episode(case, "given_plan", "bare", "bare", endpoint, ledger)
        self.assertTrue(row["passed"], row)
        self.assertEqual(sum(e["event"] == "fork" for e in row["session_events"]), 2)
        self.assertTrue(all(c["schema"] != plans.NOTE_SCHEMA for c in row["model_calls"]))
        self.assertEqual(ledger.calls, 4)  # Two background confirmations and two actual continuations.
        self.check_closed_and_accounted(row, ledger)

    def test_budget_failure_keeps_partial_trace_and_closes(self):
        endpoint = Endpoint(lambda messages, schema: '{"pieces":{"g1":"."},"turn":"white"}')
        ledger = AuditedBackend(endpoint, replace(BUDGET, max_calls=1), lambda messages: 10)
        row = run.execute_episode(self.case, "stream", "bare", "bare", endpoint, ledger)
        self.assertEqual(row["status"], "budget_or_interface_error")
        self.assertEqual(row["error"], "call_budget")
        self.assertEqual(len(row["trace"]), 1)
        self.assertEqual(len(row["model_calls"]), 2)
        self.check_closed_and_accounted(row, ledger)

    def test_manifest_covers_imported_sources_and_output_cannot_be_overwritten(self):
        sources = run.source_hashes()
        for path in ("blindchess_v4/run.py", "blindchess_v4/protocol.py", "blindchess_v4/dialogue.py",
                     "blindchess_v4/plans.py", "blindchess_v3/run.py", "blindchess_v3/session_agents.py",
                     "blindchess_v3/sessions.py", "blindchess_v3/plans.py", "blindchess_v2/budget.py",
                     "blindchess_v2/core.py", "blindchess_pilot/local_runtime.py"):
            self.assertIn(path, sources)
        self.assertNotIn("blindchess_v4/relay.py", sources)
        args = SimpleNamespace(ids=[self.case["id"]], conditions=["gold"], model="q3",
                               agent="reference", receiver=None, out=None, dry_run=True)
        with patch.object(run.model_runtime, "connect", side_effect=AssertionError("No model calls allowed")):
            stream = io.StringIO()
            with redirect_stdout(stream):
                run.measure(args)
            manifest = json.loads(stream.getvalue())
            self.assertEqual(manifest["budget"]["output_tokens"], 2048)
            self.assertEqual(manifest["agent_runtime"], "persistent")
            self.assertEqual(manifest["protocol_version"], 4)
            with tempfile.TemporaryDirectory(dir=run.WORKSPACE) as directory:
                args.out = Path(directory) / "existing.jsonl"
                args.out.write_text("original", encoding="utf-8")
                args.dry_run = False
                with self.assertRaisesRegex(ValueError, "already exists"):
                    run.measure(args)
                self.assertEqual(args.out.read_text(encoding="utf-8"), "original")

    def test_inadequate_fixed_schedule_is_rejected_before_inference(self):
        case = max(ladder.build_cases(), key=lambda c: len(c["events"]))
        needed = (len(case["events"]) + 1) * 4
        self.assertGreater(needed, 192)
        args = SimpleNamespace(ids=[case["id"]], conditions=["stream"], model="q3",
                               agent="reference", receiver=None, out=None, dry_run=False, max_calls=192)
        with patch.object(run.model_runtime, "connect") as endpoint:
            with self.assertRaisesRegex(ValueError, "configuration budget inadequate"):
                run.measure(args)
            endpoint.assert_not_called()
            args.dry_run = True
            stream = io.StringIO()
            with redirect_stdout(stream), self.assertRaisesRegex(ValueError, "configuration budget inadequate"):
                run.measure(args)
            report = json.loads(stream.getvalue())
            self.assertFalse(report["budget_preflight"]["valid"])
            self.assertEqual(report["budget_preflight"]["checks"][0]["minimum_completion_calls"], needed)
            args.max_calls = 512
            stream = io.StringIO()
            with redirect_stdout(stream):
                run.measure(args)
            report = json.loads(stream.getvalue())
            self.assertTrue(report["budget_preflight"]["valid"])
            self.assertEqual(report["budget"]["max_calls"], 512)
            endpoint.assert_not_called()

    def test_handoff_counts_sender_and_receiver_and_planning_is_only_an_estimate(self):
        case = max(ladder.build_cases(), key=lambda c: len(c["events"]))
        cut = case["checkpoints"][0]
        report = run.budget_preflight([(case, "handoff")], "reference", "autogen", replace(BUDGET, max_calls=512))
        expected = (cut + 1) * 4 + (len(case["events"]) - cut + 1) * 2
        self.assertEqual(report["checks"][0]["minimum_completion_calls"], expected)
        report = run.budget_preflight([(plans.build_cases()[5], "full")], "bare", "bare", replace(BUDGET, max_calls=1))
        self.assertTrue(report["valid"])
        self.assertIsNone(report["checks"][0]["minimum_completion_calls"])
        self.assertEqual(len(report["warnings"]), 1)


if __name__ == "__main__":
    unittest.main()
