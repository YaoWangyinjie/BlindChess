"""Offline developer regression tests. No model, solver, SDK agent or network."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from .codex_backend import CodexBackend
from .codex_backend import StdioRPC
import queue
import time
from .curriculum import DATA, INITIAL, NEUTRAL, history_case, audit
from .tasks import State, advance, grade, query_schema
from .transport import Delivery, PublicRequest, Receipt, TransportError, public_request
from .native import preflight


def packet(request="Q001", context="C01", fresh=True):
    messages = [{"role": "user", "content": "Transport fixture: 测试字节\nDo not solve any task."}]
    return {"episode": "T01", "request": request, "context": context, "fresh_context": fresh,
            "messages": messages, "delta": messages, "schema": {"type": "object"}}


class EchoBackend:
    def __init__(self):
        self.calls = []
        self.bad_text, self.tool_calls, self.constant_id = False, 0, None

    def exchange(self, request, session_id):
        self.calls.append(request)
        return Receipt(request.request_key, self.constant_id or session_id or "S" + str(len(self.calls)),
                       request.prompt + ("changed" if self.bad_text else ""), '{"received":true}',
                       {"total_tokens": 7}, {"tool_calls": self.tool_calls})


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.backend = EchoBackend()
        self.delivery = Delivery(self.temp.name, self.backend)

    def test_exact_unicode_and_durable_receipt(self):
        receipt = self.delivery.deliver(packet())
        p = Path(self.temp.name) / "T01_Q001/sent_prompt.utf8"
        self.assertEqual(p.read_bytes(), receipt.received_prompt.encode())

    def test_idempotent_after_receipt(self):
        self.delivery.deliver(packet())
        self.delivery.deliver(packet())
        self.assertEqual(len(self.backend.calls), 1)

    def test_same_key_changed_text_rejected(self):
        self.delivery.deliver(packet())
        changed = packet()
        changed["messages"][0]["content"] = "different"
        with self.assertRaises(TransportError):
            self.delivery.deliver(changed)

    def test_actual_receiver_mismatch_and_no_retry(self):
        self.backend.bad_text = True
        with self.assertRaises(TransportError):
            self.delivery.deliver(packet())
        self.backend.bad_text = False
        with self.assertRaisesRegex(TransportError, "Ambiguous"):
            self.delivery.deliver(packet())
        self.assertEqual(len(self.backend.calls), 1)

    def test_continuity_and_new_context(self):
        first = self.delivery.deliver(packet())
        second = self.delivery.deliver(packet("Q002", fresh=False))
        third = self.delivery.deliver(packet("Q003", "C02"))
        self.assertEqual(first.session_id, second.session_id)
        self.assertNotEqual(first.session_id, third.session_id)

    def test_reused_session_rejected(self):
        self.backend.constant_id = "same"
        self.delivery.deliver(packet())
        with self.assertRaises(TransportError):
            self.delivery.deliver(packet("Q002", "C02"))

    def test_missing_initial_context_rejected(self):
        with self.assertRaises(TransportError):
            self.delivery.deliver(packet(fresh=False))
        self.assertEqual(self.backend.calls, [])

    def test_tools_quarantined(self):
        self.backend.tool_calls = 1
        with self.assertRaises(TransportError):
            self.delivery.deliver(packet())

    def test_private_packet_field_rejected(self):
        bad = packet()
        bad["gold"] = "SECRET"
        with self.assertRaises(TransportError):
            self.delivery.deliver(bad)

    def test_budget_stops_before_next_call(self):
        self.delivery.max_total_tokens = 7
        self.delivery.deliver(packet())
        with self.assertRaises(TransportError):
            self.delivery.deliver(packet("Q002", fresh=False))
        self.assertEqual(len(self.backend.calls), 1)

    def test_request_budget_stops_before_send(self):
        self.delivery.max_requests = 0
        with self.assertRaises(TransportError):
            self.delivery.deliver(packet())
        self.assertEqual(self.backend.calls, [])

    def test_final_turn_missing_usage_is_quarantined(self):
        self.delivery.max_total_tokens = 100
        class MissingUsage(EchoBackend):
            def exchange(self, request, session_id):
                r = super().exchange(request, session_id)
                return Receipt(r.request_key, r.session_id, r.received_prompt, r.raw, {"total_tokens": None}, r.evidence)
        self.delivery.backend = MissingUsage()
        with self.assertRaisesRegex(TransportError, "usage"):
            self.delivery.deliver(packet())
        self.assertFalse((Path(self.temp.name) / "T01_Q001/receipt.json").exists())

    def test_unresolved_attempt_blocks_other_episode(self):
        self.backend.bad_text = True
        with self.assertRaises(TransportError):
            self.delivery.deliver(packet())
        with self.assertRaisesRegex(TransportError, "Unresolved"):
            self.delivery.deliver(packet("Q002", "C02"))
        self.assertEqual(len(self.backend.calls), 1)


class FakeRPC:
    def __init__(self):
        self.calls = []
        self.input = None
        self.bad_echo, self.tool, self.instructions = False, False, []

    def call(self, method, params):
        self.calls.append((method, params))
        if method in {"thread/start", "thread/resume"}:
            return {"model": "fixture", "thread": {"id": "session"}, "instructionSources": self.instructions,
                    "runtimeWorkspaceRoots": []}
        if method == "turn/start":
            self.input = params["input"]
            return {"turn": {"id": "turn"}}
        return {}

    def send(self, value):
        pass

    def wait_turn(self, session, turn):
        items = [{"type": "userMessage", "content": self.input},
                 {"type": "agentMessage", "text": '{"fixture":true}', "phase": "final_answer"}]
        if self.tool:
            items.append({"type": "commandExecution"})
        return {"id": "turn", "status": "completed", "items": items}, {"last": {"totalTokens": 7}, "total": {"totalTokens": 7}}


class BackendTests(unittest.TestCase):
    def test_paginated_terminal_summary_keeps_actual_user_echo(self):
        rpc = object.__new__(StdioRPC)
        rpc.timeout = 1
        user = {"id": "u1", "type": "userMessage", "content": [{"type": "text", "text": "echo fixture"}]}
        answer = {"id": "a1", "type": "agentMessage", "text": '{"ok":true}'}
        rpc.pending = [{"method": "item/completed", "params": {"threadId": "s", "turnId": "t", "item": user}},
                       {"method": "item/completed", "params": {"threadId": "s", "turnId": "t", "item": answer}},
                       {"method": "thread/tokenUsage/updated", "params": {"threadId": "s", "turnId": "t", "tokenUsage": {"total": {"totalTokens": 9}}}},
                       {"method": "turn/completed", "params": {"threadId": "s", "turn": {
                           "id": "t", "status": "completed", "itemsView": "summary", "items": [answer]}}}]
        turn, usage = rpc.wait_turn("s", "t")
        self.assertEqual(turn["items"], [user, answer])
        self.assertEqual(usage["total"]["totalTokens"], 9)

    def test_conflicting_terminal_and_stream_receipts_rejected(self):
        rpc = object.__new__(StdioRPC)
        rpc.timeout = 1
        rpc.pending = [{"method": "item/completed", "params": {"threadId": "s", "turnId": "t", "item": {
                           "id": "a1", "type": "agentMessage", "text": "original"}}},
                       {"method": "turn/completed", "params": {"threadId": "s", "turn": {"id": "t", "items": [
                           {"id": "a1", "type": "agentMessage", "text": "changed"}]}}}]
        with self.assertRaisesRegex(TransportError, "disagree"):
            rpc.wait_turn("s", "t")

    def test_server_retry_and_compaction_fail_closed(self):
        for method in ("error", "thread/compacted"):
            rpc = object.__new__(StdioRPC)
            rpc.lines = queue.Queue()
            rpc._log = lambda direction, raw: None
            rpc.lines.put(json.dumps({"method": method, "params": {"willRetry": True}}).encode())
            with self.assertRaises(TransportError):
                rpc.receive(time.monotonic() + 1)

    def test_direct_serialization_and_disabled_environment(self):
        rpc = FakeRPC()
        backend = CodexBackend(rpc, "fixture", "medium", "/empty")
        receipt = backend.exchange(public_request(packet()), None)
        params = next(p for m, p in rpc.calls if m == "turn/start")
        self.assertEqual(params["input"][0]["text"], receipt.received_prompt)
        self.assertEqual(params["environments"], [])
        self.assertEqual(params["runtimeWorkspaceRoots"], [])

    def test_resume_only_explicit_session(self):
        rpc = FakeRPC()
        CodexBackend(rpc, "fixture", "medium", "/empty").exchange(public_request(packet(fresh=False)), "session")
        self.assertEqual([p["threadId"] for m, p in rpc.calls if m == "thread/resume"], ["session"])
        self.assertFalse(any(m == "thread/start" for m, _ in rpc.calls))

    def test_injected_instructions_rejected_before_turn(self):
        rpc = FakeRPC()
        rpc.instructions = ["AGENTS.md"]
        with self.assertRaises(TransportError):
            CodexBackend(rpc, "fixture", "medium", "/empty").exchange(public_request(packet()), None)
        self.assertFalse(any(m == "turn/start" for m, _ in rpc.calls))

    def test_tool_item_rejected(self):
        rpc = FakeRPC()
        rpc.tool = True
        with self.assertRaises(TransportError):
            CodexBackend(rpc, "fixture", "medium", "/empty").exchange(public_request(packet()), None)


class TaskTests(unittest.TestCase):
    def test_old_call_allowance_cannot_start_new_l4_reference(self):
        cases = json.loads((DATA / "cases.json").read_bytes())
        case = next(c for c in cases if c["id"] == "v5-dialogue-L4-w0")
        p = preflight(case, "stream", "reference", "reference", 192)
        self.assertTrue(p["reject_before_inference"])
        self.assertEqual(p["minimum_calls"], 2812)

    def test_rebase_and_cancel_are_not_implicit_commits(self):
        s = State({"A": INITIAL})
        before = s.boards["A"].fen()
        s.apply({"id": "E1", "game": "A", "kind": "PROPOSE", "proposal": "P", "base": 0, "moves": NEUTRAL})
        s.apply({"id": "E2", "game": "A", "kind": "LINK", "proposal": "Q", "source": "P"})
        s.apply({"id": "E3", "game": "A", "kind": "CANCEL", "proposal": "P"})
        self.assertEqual(s.boards["A"].fen(), before)
        self.assertEqual(s.apply({"id": "E4", "game": "A", "kind": "ADOPT", "proposal": "P"}), "rejected")
        self.assertEqual(s.apply({"id": "E5", "game": "A", "kind": "ADOPT", "proposal": "Q"}), "applied")
        self.assertEqual(s.apply({"id": "E6", "game": "A", "kind": "ADOPT", "proposal": "Q"}), "rejected")

    def test_illegal_adoption_is_atomic(self):
        s = State({"A": INITIAL})
        before = s.boards["A"].fen()
        s.apply({"id": "E1", "game": "A", "kind": "PROPOSE", "proposal": "P", "base": 0,
                 "moves": ["b1c3", "e8e1"]})
        self.assertEqual(s.apply({"id": "E2", "game": "A", "kind": "ADOPT", "proposal": "P"}), "rejected")
        self.assertEqual(s.boards["A"].fen(), before)

    def test_bool_is_not_integer(self):
        schema = {"type": "object", "properties": {"version": {"type": "integer"}}, "required": ["version"]}
        result = grade('{"version":true}', {"version": 1}, schema)
        self.assertFalse(result["passed"])
        self.assertFalse(result["format_valid"])

    def test_first_packet_excludes_private_metadata(self):
        case = history_case("context", 1, 0)
        case["private"]["secret"] = "SECRET_CANARY_991"
        pending = advance(case, "stream", "T01", [])["pending"]
        self.assertNotIn("SECRET_CANARY_991", public_request(pending).prompt)
        self.assertNotIn(case["id"], public_request(pending).prompt)

    def test_exported_dependency_and_budget_audit(self):
        cases = json.loads((DATA / "cases.json").read_bytes())
        checked = audit(cases)
        self.assertEqual(checked["instances"], 48)
        self.assertEqual(len(checked["pair_checks"]), 12)
        self.assertEqual(checked["single_history_bit_interventions_checked"], 60)
        self.assertTrue(all(x["registry_removal_indistinguishable"] for x in checked["pair_checks"]
                            if "cooperation" in x["group"]))
        self.assertTrue(all(len(q) == 64 for c in cases for q in c["final_query"].values()))

    def test_no_communication_public_inputs_identical(self):
        cases = json.loads((DATA / "cases.json").read_bytes())
        cases = [c for c in cases if c["domain"] == "cooperation" and c["level"] == 4]
        prompts = [public_request(advance(c, "no_communication", "T01", [])["pending"]).prompt for c in cases]
        self.assertEqual(len(set(prompts)), 1)


if __name__ == "__main__":
    unittest.main()
