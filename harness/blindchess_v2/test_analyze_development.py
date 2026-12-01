"""Analysis gates and observable-error evidence must not overclaim causality."""
import copy
import json
import unittest

import chess

from .analyze_development import analyze_model, inspect_record, requested_field_scores
from .core import gold_answer, grade_state


def case(index=0):
    return {"id": f"case-{index}", "family_id": f"family-{index}", "domain": "context", "subtype": "state_updates",
            "initial_fens": {"A": chess.STARTING_FEN}, "events": [],
            "query": {"kind": "state", "game": "A", "squares": ["e2", "e4"], "legal_moves": ["e2e4"], "fields": ["turn"]}}


def record(item, condition="gold", raw=None):
    raw = raw if raw is not None else json.dumps(gold_answer(item))
    grade = grade_state(item, raw)
    return {"case": item["id"], "condition": condition, "agent": "bare", "status": "scored",
            "passed": grade["passed"], "grade": grade, "turns": [{"phase": "submit", "answer": raw}],
            "budget": {"records": [], "usage_complete": True, "calls": 1, "consumed_tokens": 10},
            "config": {"cases_sha256": "same-hash", "model": "test", "budgets": {"output_tokens": 2048}}}


def calibration():
    return [{"case": f"format-{i:02d}", "condition": "full", "agent": "bare", "status": "scored", "passed": True,
             "grade": {"format_valid": True, "passed": True},
             "budget": {"records": [], "usage_complete": True, "calls": 1, "consumed_tokens": 5}} for i in range(20)]


class DevelopmentAnalysisTests(unittest.TestCase):
    def test_partial_scores_count_missing_zero_ignore_extra_and_reject_integer_bool(self):
        item = case()
        # Two requested squares, one requested legality and one metadata field.
        value = {"pieces": {"e2": "P", "a1": "R"}, "legal": {"e2e4": 1}, "turn": "white"}
        score = requested_field_scores(item, value)
        self.assertTrue(score["assessable"])
        self.assertEqual(score["pieces"], {"correct": 1, "expected": 2})
        self.assertEqual(score["legal"], {"correct": 0, "expected": 1})
        self.assertEqual(score["metadata"], {"correct": 1, "expected": 1})
        self.assertEqual(requested_field_scores(item, {})["pieces"], {"correct": 0, "expected": 2})

    def test_invalid_duplicate_json_has_no_partial_credit_and_coverage_is_explicit(self):
        item = case()
        raw = '{"pieces":{"e2":"P","e2":".","e4":"."},"legal":{"e2e4":true},"turn":"white"}'
        bad = record(item, "full", raw)
        detail = inspect_record(item, bad)
        self.assertFalse(detail["requested_field_scores"]["assessable"])
        self.assertIsNone(detail["requested_field_scores"]["pieces"]["correct"])
        result = analyze_model([item], calibration(), [record(item), record(item, "short"), bad])
        self.assertEqual(result["requested_field_partial_scores"]["full"]["assessable_state_cases"], 0)
        self.assertEqual(result["requested_field_partial_scores"]["full"]["total_state_cases"], 1)
        self.assertEqual(result["requested_field_partial_scores"]["gold"]["pieces"],
                         {"correct": 2, "expected_on_assessable_cases": 2})
        self.assertFalse(result["cases"][0]["conditions"]["full"]["passed"])

    def test_gate_requires_complete_and_sufficient_domain(self):
        items = [case(i) for i in range(5)]
        baseline = [record(item, condition) for item in items for condition in ("gold", "short", "full")]
        result = analyze_model(items, calibration(), baseline, expected_hash="same-hash")
        self.assertTrue(result["domain_gates"]["state"]["eligible"])
        self.assertFalse(result["domain_gates"]["planning"]["eligible"])
        partial = analyze_model(items, calibration(), baseline[:-1])
        self.assertFalse(partial["complete"])
        self.assertFalse(partial["domain_gates"]["state"]["eligible"])

    def test_fence_recovery_preserves_strict_format_failure(self):
        item = case()
        original = record(item, "full", "```json\n" + json.dumps(gold_answer(item)) + "\n```")
        result = inspect_record(item, original)
        self.assertFalse(result["passed"])
        self.assertFalse(result["format_valid"])
        self.assertTrue(result["content_diagnostic_passed"])
        self.assertIn("format", result["labels"])
        self.assertEqual(result["field_errors"], [])

    def test_field_errors_and_boolean_types_stay_distinct(self):
        item = case()
        value = gold_answer(item)
        value["pieces"]["e2"] = "."
        value["legal"]["e2e4"] = 1
        result = inspect_record(item, record(item, "full", json.dumps(value)))
        errors = {e["field"]: e for e in result["field_errors"]}
        self.assertEqual(set(errors), {"pieces.e2", "legal.e2e4"})
        self.assertEqual(result["first_observable_failure"], "submit")
        self.assertIn("format", result["labels"])
        self.assertIn("state_output_error", result["labels"])

    def test_gold_pass_full_failure_is_not_proof_of_memory_loss(self):
        item = case()
        value = gold_answer(item)
        value["pieces"]["e2"] = "."
        result = analyze_model([item], calibration(), [record(item), record(item, "short"), record(item, "full", json.dumps(value))])
        interpretation = " ".join(result["cases"][0]["interpretation"])
        self.assertIn("历史敏感性", interpretation)
        self.assertIn("需额外", interpretation)
        self.assertEqual(result["gold_passed_subset"]["full"]["target_passed"], 0)

    def test_extra_keys_and_literal_placeholders_are_not_memory_claims(self):
        item = case()
        value = gold_answer(item)
        value["pieces"]["a1"] = "R"
        value["pieces"]["e2"] = "KQRBNP/kqrbnp/."
        result = inspect_record(item, record(item, "full", json.dumps(value)))
        self.assertIn("format", result["labels"])
        self.assertNotIn("state_output_error", result["labels"])
        self.assertFalse(any(e["semantic_error_observable"] for e in result["field_errors"]))

    def test_duplicates_mixed_configs_and_accounting_prevent_eligibility(self):
        items = [case(i) for i in range(5)]
        baseline = [record(item, condition) for item in items for condition in ("gold", "short", "full")]
        duplicate = analyze_model(items, calibration(), baseline + [baseline[0]])
        self.assertFalse(duplicate["complete"])
        modified = copy.deepcopy(baseline)
        modified[0]["config"]["budgets"]["output_tokens"] = 160
        mixed = analyze_model(items, calibration(), modified, expected_hash="same-hash")
        self.assertIn("mixed_baseline_configurations", mixed["integrity"]["configuration_errors"])
        cal = calibration()
        cal[0]["budget"]["usage_complete"] = False
        broken = analyze_model(items, cal, baseline)
        self.assertFalse(broken["calibration"]["eligible"])
        self.assertFalse(broken["domain_gates"]["state"]["eligible"])


if __name__ == "__main__":
    unittest.main()
