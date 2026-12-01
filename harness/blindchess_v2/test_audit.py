"""Audit semantics tested with explicit counting fixtures, never reported as real token counts."""
import unittest

import chess

from .audit import audit_cases, canonical_memory, distribution, initial_messages, plumbing_smoke
from .core import RULES


def case_fixture():
    return {
        "id": "audit-fixture", "family_id": "audit-fixture", "domain": "context", "split": "development",
        "initial_fens": {"A": chess.STARTING_FEN},
        "events": [{"id": "e1", "kind": "COMMIT", "game": "A", "seq": 1, "moves": ["e2e4"]},
                   {"id": "e2", "kind": "COMMIT", "game": "A", "seq": 2, "moves": ["e7e5"]}],
        "checkpoints": [1], "query": {"kind": "state", "game": "A", "squares": ["e4"]},
    }


class AuditTests(unittest.TestCase):
    def test_output_fit_includes_prompt_and_cap(self):
        result = audit_cases([case_fixture()], lambda _: 7000, 8192)
        self.assertEqual(result["request_count"], 3)
        row = result["requests"][0]
        self.assertTrue(row["output_profiles"]["1024"]["fits"])
        self.assertFalse(row["output_profiles"]["2048"]["fits"])
        self.assertEqual(result["summaries"]["full"]["output_profile_failures"]["2048"], ["audit-fixture"])

    def test_prompt_matches_bare_adapter_boundary(self):
        fixture = case_fixture()
        messages = initial_messages(fixture, "full")
        self.assertEqual(messages[0], {"role": "system", "content": RULES})
        self.assertIn("e2e4", messages[1]["content"])
        self.assertIn("Required shape", messages[-1]["content"])
        self.assertNotIn("family_id", str(messages))

    def test_memory_uses_checkpoint_state_not_final_state(self):
        note = canonical_memory(case_fixture(), 1)
        self.assertIn("e7=p", note)
        self.assertNotIn("e5=p", note)
        self.assertIn("turn=black", note)
        result = audit_cases([case_fixture()], lambda _: 100, 8192)
        self.assertEqual(result["memories"][0]["canonical_gold_note_utf8_bytes"], len(note.encode("utf-8")))

    def test_nearest_rank_percentile_and_empty_set(self):
        self.assertEqual(distribution(list(range(1, 21)))["p95"], 19)
        self.assertEqual(distribution([2, 4])["median"], 3)
        self.assertIsNone(distribution([])["maximum"])

    def test_smoke_has_one_generation_and_no_chess_question(self):
        class Inspector:
            def count_prompt_tokens(self, messages):
                return 20

        class Backend:
            calls = 0

            def call_with_limit(self, messages, cap):
                self.calls += 1
                if cap != 32 or "Copy exactly" not in messages[-1]["content"]:
                    raise AssertionError("Unexpected smoke request")
                return '{"ok":true}', {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25}, "stop"

        backend = Backend()
        result = plumbing_smoke(backend, Inspector(), 8192)
        self.assertEqual(backend.calls, 1)
        self.assertTrue(result["actual_usage_verified"])
        self.assertTrue(result["json_copy_passed"])
        self.assertEqual(result["kind"], "plumbing_only_not_benchmark_evaluation")


if __name__ == "__main__":
    unittest.main()
