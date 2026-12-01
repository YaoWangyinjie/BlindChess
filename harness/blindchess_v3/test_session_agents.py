"""Regressions for framework-private state across turns, forks and resets."""
import json
import logging
import unittest

from blindchess_v2.budget import AuditedBackend, BudgetConfig, BudgetError
from .contract import BOOL, MOVE, object_schema
from .session_agents import clone, make_agent


class ScriptedGenerate:
    def __init__(self):
        self.calls = []

    def __call__(self, messages, schema, role):
        self.calls.append((clone(messages), clone(schema), role))
        if schema is None:
            return "Private review remembers token PERSISTENT_NOTE."
        if "record" in schema["properties"]:
            return json.dumps({"record": "State record retains PERSISTENT_NOTE."})
        if "review" in schema["properties"]:
            return json.dumps({"review": "Checked the candidate against PERSISTENT_NOTE."})
        answer_schema = schema
        if "name" in schema["properties"]:
            answer_schema = schema["properties"]["arguments"]["properties"]["answer"]
        answer = {"move": "a1a2"} if "move" in answer_schema["properties"] else {"occupied": True}
        if "name" in schema["properties"]:
            answer = {"name": "final_answer", "arguments": {"answer": answer}}
        return json.dumps(answer)


class PersistentAdapterTests(unittest.TestCase):
    def test_restored_framework_calls_share_one_budget_ledger(self):
        for name, expected in (("reference", 8), ("smolagents", 2), ("autogen", 4)):
            with self.subTest(name=name):
                scripted = ScriptedGenerate()

                class Backend:
                    def call_with_limit(self, messages, cap):
                        raw = scripted(messages, self.schema, self.role)
                        return raw, {"prompt_tokens": 10, "completion_tokens": 10}, "stop"

                backend = Backend()
                ledger = AuditedBackend(backend, BudgetConfig(), lambda messages: 10)

                def generate(messages, schema, role):
                    backend.schema, backend.role = schema, role
                    return ledger(messages)[0]

                first, second = make_agent(name, generate), make_agent(name, generate)
                try:
                    first.observe([{"role": "user", "content": "SHARED_START"}])
                    first.act(object_schema({"move": MOVE}))
                    count_at_snapshot = ledger.calls
                    second.load_state(first.save_state())
                    self.assertEqual(ledger.calls, count_at_snapshot)
                    second.observe([{"role": "user", "content": "ACTUAL_DEFENSE"}])
                    second.act(object_schema({"occupied": BOOL}))
                    self.assertEqual(ledger.calls, expected)
                    self.assertEqual(len(scripted.calls), expected)
                    self.assertEqual(ledger.consumed_tokens, expected * 20)
                    self.assertEqual(len(ledger.records), expected)
                finally:
                    first.close()
                    second.close()

    def test_frameworks_preserve_budget_failure_and_can_reset(self):
        prior_logging = logging.root.manager.disable
        logging.disable(logging.CRITICAL)
        try:
            for name in ("smolagents", "autogen"):
                with self.subTest(name=name):
                    scripted = ScriptedGenerate()
                    reject = [True]

                    def generate(*args):
                        if reject[0]:
                            raise BudgetError("call_budget", "Regression sentinel")
                        return scripted(*args)

                    session = make_agent(name, generate)
                    try:
                        session.observe([{"role": "user", "content": "FAILED_CONTEXT"}])
                        with self.assertRaises(BudgetError) as raised:
                            session.act(object_schema({"move": MOVE}))
                        self.assertEqual(raised.exception.code, "call_budget")
                        reject[0] = False
                        session.reset()
                        session.observe([{"role": "user", "content": "RECOVERED_CONTEXT"}])
                        self.assertEqual(json.loads(session.act(object_schema({"occupied": BOOL}))), {"occupied": True})
                        self.assertNotIn("FAILED_CONTEXT", json.dumps(scripted.calls))
                    finally:
                        session.close()
        finally:
            logging.disable(prior_logging)

    def test_each_adapter_keeps_native_memory_and_uses_new_schema(self):
        for name in ("bare", "reference", "smolagents", "autogen"):
            with self.subTest(name=name):
                generate = ScriptedGenerate()
                session = make_agent(name, generate)
                try:
                    native = getattr(session, "agent", getattr(session, "team", session))
                    session.observe([{"role": "user", "content": "EARLY_EVENT ask for move."}])
                    self.assertEqual(json.loads(session.act(object_schema({"move": MOVE}))), {"move": "a1a2"})
                    first_count = len(generate.calls)
                    session.observe([{"role": "user", "content": "LATE_EVENT ask if occupied."}])
                    self.assertEqual(json.loads(session.act(object_schema({"occupied": BOOL}))), {"occupied": True})
                    self.assertIs(native, getattr(session, "agent", getattr(session, "team", session)))
                    later = generate.calls[first_count:]
                    self.assertTrue(all("EARLY_EVENT" in json.dumps(c[0]) for c in later))
                    self.assertTrue(all(json.dumps(c[0]).count("EARLY_EVENT") == 1 for c in later))
                    self.assertEqual([c[2] for c in later], {
                        "bare": ["submit"], "reference": ["state_record", "candidate", "review", "submit"],
                        "smolagents": ["toolcalling-player"], "autogen": ["analyst", "captain"]}[name])
                    if name == "reference":
                        self.assertIn("PERSISTENT_NOTE", json.dumps(later[0][0]))
                finally:
                    session.close()

    def test_snapshot_restores_private_sdk_memory_without_aliasing(self):
        for name in ("bare", "reference", "smolagents", "autogen"):
            with self.subTest(name=name):
                first_calls, second_calls = ScriptedGenerate(), ScriptedGenerate()
                first, second = make_agent(name, first_calls), make_agent(name, second_calls)
                try:
                    first.observe([{"role": "user", "content": "SHARED_PREFIX"}])
                    first.act(object_schema({"move": MOVE}))
                    snapshot = clone(first.save_state())
                    second.load_state(snapshot)
                    snapshot["history"][0]["content"] = "MUTATED_SNAPSHOT"
                    first.observe([{"role": "user", "content": "BRANCH_A"}])
                    first.act(object_schema({"occupied": BOOL}))
                    second.observe([{"role": "user", "content": "BRANCH_B"}])
                    second.act(object_schema({"occupied": BOOL}))
                    wire = json.dumps(second_calls.calls)
                    self.assertIn("SHARED_PREFIX", wire)
                    self.assertIn("BRANCH_B", wire)
                    self.assertNotIn("BRANCH_A", wire)
                    self.assertNotIn("MUTATED_SNAPSHOT", wire)
                    self.assertNotIn("BRANCH_B", json.dumps(first.save_state()))
                    if name in {"reference", "autogen"}:
                        self.assertIn("PERSISTENT_NOTE", wire)
                finally:
                    first.close()
                    second.close()

    def test_reset_removes_all_old_observations_and_private_notes(self):
        for name in ("bare", "reference", "smolagents", "autogen"):
            with self.subTest(name=name):
                generate = ScriptedGenerate()
                session = make_agent(name, generate)
                try:
                    session.observe([{"role": "user", "content": "PRIVATE_OLD_EVENT"}])
                    session.act(object_schema({"move": MOVE}))
                    session.reset()
                    self.assertEqual(session.history, [])
                    if name == "reference":
                        self.assertEqual(session.note, "")
                        self.assertEqual(session.candidate, "")
                        self.assertEqual(session.review, "")
                    before = len(generate.calls)
                    session.observe([{"role": "user", "content": "NEW_CONTEXT"}])
                    session.act(object_schema({"occupied": BOOL}))
                    self.assertNotIn("PRIVATE_OLD_EVENT", json.dumps(generate.calls[before:]))
                    self.assertNotIn("PRIVATE_OLD_EVENT", json.dumps(session.save_state()))
                finally:
                    session.close()
                with self.assertRaises(RuntimeError):
                    session.observe([])

    def test_reference_records_candidate_and_review_before_final_submission(self):
        calls = []

        def generate(messages, schema, role):
            calls.append((clone(messages), clone(schema), role))
            return {
                "state_record": '{"record":"White pawn moved to e4."}',
                "candidate": '{"occupied":false}',
                "review": '{"review":"The candidate conflicts with the recorded pawn on e4."}',
                "submit": '{"occupied":true}',
            }[role]

        session = make_agent("reference", generate)
        try:
            session.observe([{"role": "user", "content": "A COMMIT e2e4. Is e4 occupied?"}])
            schema = object_schema({"occupied": BOOL})
            self.assertEqual(json.loads(session.act(schema)), {"occupied": True})
            self.assertEqual([call[2] for call in calls], ["state_record", "candidate", "review", "submit"])
            self.assertEqual(calls[1][1], schema)
            self.assertEqual(calls[3][1], schema)
            self.assertIn("White pawn moved to e4.", json.dumps(calls[1][0]))
            self.assertIn(session.candidate, [m["content"] for m in calls[2][0]])
            self.assertIn(session.review, "\n".join(m["content"] for m in calls[3][0]))
            snapshot = session.save_state()
            self.assertEqual(snapshot["workflow_version"], 2)
            self.assertEqual(json.loads(snapshot["candidate"]), {"occupied": False})
            self.assertEqual(snapshot["review"], session.review)
            self.assertEqual(session.history[-1]["content"], '{"occupied":true}')
            self.assertEqual(len(session.history), 2)
        finally:
            session.close()

    def test_reference_migrates_old_private_note_snapshot(self):
        generate = ScriptedGenerate()
        session = make_agent("reference", generate)
        try:
            old = {"adapter": "reference", "version": 1, "history": [], "pending": [],
                   "note": "LEGACY_PRIVATE_STATE"}
            session.load_state(old)
            self.assertEqual(session.note, "LEGACY_PRIVATE_STATE")
            self.assertEqual(session.candidate, "")
            self.assertEqual(session.review, "")
            session.observe([{"role": "user", "content": "Current question."}])
            session.act(object_schema({"occupied": BOOL}))
            self.assertIn("LEGACY_PRIVATE_STATE", json.dumps(generate.calls[0][0]))
            invalid = session.save_state()
            invalid["workflow_version"] = 99
            with self.assertRaisesRegex(ValueError, "workflow snapshot version"):
                session.load_state(invalid)
        finally:
            session.close()

    def test_reference_rejects_malformed_record_before_candidate_call(self):
        calls = []

        def generate(messages, schema, role):
            calls.append(role)
            return '{"record":17}'

        session = make_agent("reference", generate)
        try:
            session.observe([{"role": "user", "content": "Current question."}])
            with self.assertRaisesRegex(ValueError, "record must be one text field"):
                session.act(object_schema({"occupied": BOOL}))
            self.assertEqual(calls, ["state_record"])
        finally:
            session.close()


if __name__ == "__main__":
    unittest.main()
