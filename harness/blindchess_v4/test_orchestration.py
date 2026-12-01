"""Native routing, evidence privacy and shared-budget regression checks."""
from blindchess_paths import REPO, dataset
from dataclasses import replace
import json
from pathlib import Path
import re
import unittest

from blindchess_v2.budget import AuditedBackend
from blindchess_v2.core import gold_answer, public_history
from . import run
from .protocol import BUDGET
from .test_run import Endpoint


def cases():
    rows = [json.loads(l) for l in dataset("v2", "cases.jsonl").read_text(encoding="utf-8").splitlines()]
    return [{**r, "suite": "orchestration"} for r in rows if r["split"] == "development" and r["subtype"] == "evidence_routing"]


def scripted(case):
    def generate(messages, schema):
        fields = schema["properties"] if schema else {}
        if "record" in fields:
            return '{"record":"Remember only supplied evidence."}'
        if "review" in fields:
            return '{"review":"Check supplied evidence."}'
        if schema is None:
            return "Check supplied evidence."
        wrapped = "name" in fields
        if wrapped:
            schema = fields["arguments"]["properties"]["answer"]
            fields = schema["properties"]
        if "action" in fields:
            text = "\n".join(m["content"] for m in messages if m["role"] == "user")
            required = sorted(set(case["metadata"]["required_role_by_dependency"].values()))
            remaining = [r for r in required if f"Message from {r}:" not in text]
            value = ({"action": "send", "recipient": remaining[0], "message": "Report relevant events."} if remaining else
                     {"action": "submit", "recipient": "none", "message": ""})
        elif "message" in fields:
            value = {"message": "Evidence response from the scripted fixture."}
        else:
            value = gold_answer(case)
        if wrapped:
            value = {"name": "final_answer", "arguments": {"answer": value}}
        return json.dumps(value)
    return generate


class OrchestrationTests(unittest.TestCase):
    def test_four_worlds_have_same_coordinator_view_and_distinct_joint_answers(self):
        rows = cases()
        self.assertEqual(len(rows), 4)
        local = [public_history(c, event_ids=c["private_views"]["coordinator"]) for c in rows]
        self.assertTrue(all(view == local[0] for view in local))
        self.assertEqual(len({json.dumps(gold_answer(c), sort_keys=True) for c in rows}), 4)

    def test_native_agents_route_and_keep_worker_evidence_private(self):
        case = cases()[0]
        for agent in run.SYSTEMS:
            with self.subTest(agent=agent):
                endpoint = Endpoint(scripted(case))
                ledger = AuditedBackend(endpoint, BUDGET, lambda m: 10)
                row = run.execute_episode(case, "autonomous", agent, agent, endpoint, ledger)
                self.assertTrue(row["passed"], row)
                self.assertEqual(row["required_source_coverage"], 1)
                self.assertEqual(len(row["communication"]), 2)
                self.assertEqual(ledger.calls, len(row["model_calls"]))
                self.assertIn("4096 UTF-8 bytes", json.dumps(row["model_calls"][0]["messages"]))
                self.assertIn("message string", json.dumps(row["model_calls"][0]["messages"]))
                for call in row["model_calls"]:
                    role = call["actor"]
                    if role in case["private_views"]:
                        observed = set(re.findall(r"\be\d{5}\b", json.dumps(call["messages"])))
                        self.assertLessEqual(observed, set(case["private_views"][role]))

    def test_controls_and_budget_failure_preserve_partial_trace(self):
        case = cases()[0]
        for mode, messages in (("fixed", 3), ("centralized", 0), ("no_communication", 0)):
            endpoint = Endpoint(scripted(case))
            ledger = AuditedBackend(endpoint, BUDGET, lambda m: 10)
            row = run.execute_episode(case, mode, "bare", "bare", endpoint, ledger)
            self.assertTrue(row["passed"], row)  # Privileged fixture checks mechanics only.
            self.assertEqual(len(row["communication"]), messages)
        endpoint = Endpoint(scripted(case))
        ledger = AuditedBackend(endpoint, replace(BUDGET, max_calls=1), lambda m: 10)
        row = run.execute_episode(case, "autonomous", "bare", "bare", endpoint, ledger)
        self.assertEqual(row["error"], "call_budget")
        self.assertEqual(len(row["trace"]), 1)
        self.assertFalse(row["passed"])

    def test_review_reuses_worker_and_enforces_communication_limits(self):
        case = cases()[0]
        role = next(r for r in case["private_views"] if r != "coordinator")
        def review(messages, schema):
            if "action" in schema["properties"]:
                return json.dumps({"action": "review", "recipient": role, "message": "Verify evidence."})
            return '{"message":"Check recorded events."}'
        ledger = AuditedBackend(Endpoint(review), BUDGET, lambda m: 10)
        row = run.execute_episode(case, "autonomous", "bare", "bare", ledger.backend, ledger)
        self.assertEqual(row["error"], "communication_budget")
        self.assertEqual(len(row["communication"]), 4)
        self.assertTrue(all(m["action"] == "review" for m in row["communication"]))
        worker_opens = [e for e in row["session_events"] if e["event"] == "open" and e["actor"] == role]
        self.assertEqual(len(worker_opens), 1)
        endpoint = Endpoint(lambda m, s: json.dumps({"action": "send", "recipient": role, "message": "x" * 4097}))
        ledger = AuditedBackend(endpoint, BUDGET, lambda m: 10)
        row = run.execute_episode(case, "autonomous", "bare", "bare", endpoint, ledger)
        self.assertEqual(row["error"], "communication_budget")
        self.assertEqual(len(row["communication"]), 0)


if __name__ == "__main__":
    unittest.main()
