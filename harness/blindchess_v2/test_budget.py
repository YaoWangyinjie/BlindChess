"""Budget boundary tests; no weights, generation, sockets, or external APIs."""
from dataclasses import replace
import json
import unittest
from unittest.mock import Mock

from blindchess_pilot.local_runtime import context_allocation
from blindchess_pilot.model import Endpoint
from blindchess_v2.budget import (
    AuditedBackend, BudgetConfig, BudgetError, LlamaInspector, note_feedback,
)


MESSAGES = [{"role": "user", "content": "Return a move."}]


class FakeBackend:
    def __init__(self, prompt=10, completion=2, finish="stop"):
        self.prompt, self.completion, self.finish = prompt, completion, finish
        self.requests = []

    def call_with_limit(self, messages, cap):
        self.requests.append((messages, cap))
        return '{"move":"e2e4"}', {
            "prompt_tokens": self.prompt, "completion_tokens": self.completion,
            "total_tokens": self.prompt + self.completion,
        }, self.finish


class BudgetTests(unittest.TestCase):
    def config(self, **changes):
        return replace(BudgetConfig(context_tokens=32, output_tokens=6,
                                    max_calls=2, total_tokens=40, note_bytes=8), **changes)

    def assert_code(self, code, callback):
        with self.assertRaises(BudgetError) as caught:
            callback()
        self.assertEqual(caught.exception.code, code)

    def test_context_rejected_before_dispatch(self):
        backend = FakeBackend()
        ledger = AuditedBackend(backend, self.config(context_tokens=15), lambda _: 10)
        self.assert_code("context_budget", lambda: ledger(MESSAGES))
        self.assertEqual(backend.requests, [])
        self.assertEqual(ledger.calls, 0)
        self.assertFalse(ledger.records[0]["dispatched"])

    def test_episode_full_request_reservation(self):
        backend = FakeBackend()
        ledger = AuditedBackend(backend, self.config(total_tokens=20), lambda _: 10)
        ledger(MESSAGES)
        self.assertEqual(ledger.consumed_tokens, 12)
        self.assert_code("token_budget", lambda: ledger(MESSAGES))
        self.assertEqual(len(backend.requests), 1)

    def test_call_cap_shared_by_roles(self):
        backend = FakeBackend()
        ledger = AuditedBackend(backend, self.config(), lambda _: 10)
        ledger([{"role": "user", "content": "Analyst: inspect history"}])
        ledger([{"role": "user", "content": "Captain: submit"}])
        self.assert_code("call_budget", lambda: ledger(MESSAGES))
        self.assertEqual(ledger.calls, 2)
        self.assertEqual(len(ledger.records), 3)

    def test_missing_usage_stops_and_keeps_reservation(self):
        backend = Mock()
        backend.call_with_limit.return_value = ("answer", {}, "stop")
        ledger = AuditedBackend(backend, self.config(), lambda _: 10)
        self.assert_code("missing_usage", lambda: ledger(MESSAGES))
        self.assertEqual(ledger.reserved_tokens, 16)
        self.assertIsNone(ledger.records[0]["charged_tokens"])
        self.assertFalse(ledger.snapshot()["usage_complete"])
        self.assert_code("ledger_invalid", lambda: ledger(MESSAGES))
        self.assertEqual(backend.call_with_limit.call_count, 1)

    def test_backend_error_is_not_zero_cost(self):
        backend = Mock()
        backend.call_with_limit.side_effect = TimeoutError("server timeout")
        ledger = AuditedBackend(backend, self.config(), lambda _: 10)
        self.assert_code("backend_error", lambda: ledger(MESSAGES))
        self.assertEqual(ledger.reserved_tokens, 16)
        self.assertEqual(ledger.calls, 1)
        self.assertFalse(ledger.snapshot()["usage_complete"])

    def test_preflight_count_must_match_real_usage(self):
        ledger = AuditedBackend(FakeBackend(prompt=11), self.config(), lambda _: 10)
        self.assert_code("prompt_count_mismatch", lambda: ledger(MESSAGES))
        self.assertEqual(ledger.consumed_tokens, 13)
        self.assertEqual(ledger.reserved_tokens, 0)

    def test_output_overrun_is_explicit(self):
        ledger = AuditedBackend(FakeBackend(completion=7), self.config(), lambda _: 10)
        self.assert_code("output_cap_exceeded", lambda: ledger(MESSAGES))
        self.assertEqual(ledger.consumed_tokens, 17)

    def test_length_finish_is_recorded_separately(self):
        ledger = AuditedBackend(FakeBackend(completion=6, finish="length"), self.config(), lambda _: 10)
        answer, usage, finish = ledger(MESSAGES)
        self.assertEqual(finish, "length")
        self.assertTrue(ledger.records[0]["length_exhausted"])
        self.assertTrue(ledger.snapshot()["usage_complete"])
        self.assertEqual(ledger.consumed_tokens, 16)

    def test_tool_messages_cannot_cross_boundary(self):
        backend = FakeBackend()
        ledger = AuditedBackend(backend, self.config(), lambda _: 10)
        for messages in ([{"role": "tool", "content": "result"}],
                         [{"role": "assistant", "content": "", "tool_calls": []}]):
            self.assert_code("non_text_input", lambda: ledger(messages))
        self.assertEqual(backend.requests, [])

    def test_exact_counter_is_required(self):
        with self.assertRaises(ValueError):
            AuditedBackend(FakeBackend(), self.config(), None)
        backend = FakeBackend()
        ledger = AuditedBackend(backend, self.config(), lambda _: True)
        self.assert_code("tokenization_failed", lambda: ledger(MESSAGES))
        self.assertEqual(backend.requests, [])

    def test_utf8_note_has_no_truncation_and_bounded_retry(self):
        text = "棋局🙂"  # 10 UTF-8 bytes; three Python code points.
        first = note_feedback(text, self.config())
        self.assertEqual(first["bytes"], 10)
        self.assertFalse(first["accepted"])
        self.assertTrue(first["retry_allowed"])
        self.assertFalse(first["truncated"])
        second = note_feedback(text, self.config(), attempt=1)
        self.assertFalse(second["retry_allowed"])
        self.assertTrue(note_feedback("棋局", self.config())["accepted"])
        self.assertEqual(text, "棋局🙂")

    def test_per_slot_context_independent_of_concurrency(self):
        self.assertEqual(context_allocation(1), (8192, 8192))
        self.assertEqual(context_allocation(6), (24576, 4096))
        self.assertEqual(context_allocation(1, 16384), (16384, 16384))
        self.assertEqual(context_allocation(6, 16384), (98304, 16384))
        with self.assertRaises(ValueError):
            context_allocation(0, 16384)

    def test_runtime_context_uses_actual_properties(self):
        inspector = LlamaInspector("http://127.0.0.1:1234/v1")
        inspector._json = Mock(return_value={
            "default_generation_settings": {"n_ctx": 4096}, "total_slots": 6,
            "chat_template": "template", "build_info": "fixture",
        })
        self.assert_code("context_capacity_mismatch", lambda: inspector.verify_context(16384, 6))
        self.assertEqual(inspector.verify_context(4096, 6)["context_per_slot"], 4096)

    def test_tokenization_applies_template_specials_and_caches(self):
        inspector = LlamaInspector("http://127.0.0.1:1234/v1")
        inspector._json = Mock(side_effect=[{"prompt": "<start>question<assistant>"},
                                           {"tokens": [1, 2, 3]}])
        self.assertEqual(inspector.count_prompt_tokens(MESSAGES), 3)
        self.assertEqual(inspector.count_prompt_tokens(MESSAGES), 3)
        self.assertEqual(inspector._json.call_count, 2)
        token_options = inspector._json.call_args_list[1].args[1]
        self.assertTrue(token_options["add_special"])
        self.assertTrue(token_options["parse_special"])

    def test_endpoint_per_call_cap_does_not_mutate_shared_default(self):
        endpoint = Endpoint("http://127.0.0.1:1234/v1", "fixture", max_tokens=160, timeout=600)
        response = Mock()
        response.read.return_value = json.dumps({
            "choices": [{"message": {"content": "answer"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2},
        }).encode()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        endpoint.opener = Mock()
        endpoint.opener.open.return_value = response
        endpoint.call_with_limit(MESSAGES, 1024)
        payload = json.loads(endpoint.opener.open.call_args.args[0].data)
        self.assertEqual(payload["max_tokens"], 1024)
        self.assertEqual(endpoint.max_tokens, 160)
        self.assertEqual(endpoint.opener.open.call_args.kwargs["timeout"], 600)


if __name__ == "__main__":
    unittest.main()
