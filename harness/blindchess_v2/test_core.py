"""Output error separation and public/private information-boundary checks."""
import copy
import json
import unittest

import chess

from blindchess_v2.context_tasks import generate_cooperation
from blindchess_v2.core import (
    gold_answer, grade_state, public_history, replay, role_directory,
    strict_object, validate_case,
)


def small_case():
    return {
        "id": "PRIVATE_AUDIT_ID", "family_id": "PRIVATE_FAMILY", "domain": "context",
        "initial_fens": {"A": chess.STARTING_FEN},
        "events": [
            {"id": "e1", "game": "A", "kind": "COMMIT", "seq": 1, "moves": ["e2e4"]},
            {"id": "e2", "game": "A", "kind": "ANALYSIS", "seq": 1, "moves": ["c7c5"]},
            {"id": "e3", "game": "A", "kind": "COMMIT", "seq": 2, "moves": ["e7e5"]},
        ],
        "checkpoints": [1],
        "query": {"kind": "state", "game": "A", "squares": ["e4", "e5", "c5"],
                  "legal_moves": ["g1f3", "e4e5"], "fields": ["turn", "castling", "ep_square"]},
        "metadata": {"oracle_note": "PRIVATE_ORACLE_SECRET", "witness": "PRIVATE_WITNESS"},
        "solution": "PRIVATE_SOLUTION", "split": "PRIVATE_SPLIT",
    }


class CoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cooperation = generate_cooperation()

    def test_schema_errors_are_separate_from_chess_errors(self):
        case = small_case()
        gold = gold_answer(case)
        self.assertTrue(grade_state(case, json.dumps(gold))["passed"])
        for field, bad in [("turn", "WHITE"), ("castling", "qK"), ("castling", ""),
                           ("ep_square", "banana")]:
            value = copy.deepcopy(gold)
            value[field] = bad
            result = grade_state(case, json.dumps(value))
            self.assertFalse(result["format_valid"])
            self.assertEqual(result["errors"], ["schema"])
        value = copy.deepcopy(gold)
        value["pieces"]["e4"] = "white pawn"
        self.assertEqual(grade_state(case, json.dumps(value))["errors"], ["schema"])
        value["pieces"]["e4"] = "N"
        result = grade_state(case, json.dumps(value))
        self.assertTrue(result["format_valid"])
        self.assertFalse(result["passed"])
        self.assertEqual(result["errors"], ["state_or_rule"])

    def test_boolean_is_not_integer_and_diagnostic_does_not_change_strict_score(self):
        case = small_case()
        gold = gold_answer(case)
        value = copy.deepcopy(gold)
        value["legal"]["g1f3"] = 1
        self.assertFalse(grade_state(case, json.dumps(value))["format_valid"])
        fenced = "```json\n" + json.dumps(gold) + "\n```"
        result = grade_state(case, fenced)
        self.assertFalse(result["passed"])
        self.assertTrue(result["content_passed"])
        for raw in ('{"x":true,"x":false}', '{"x":NaN}', '{"x":Infinity}', '{} {}'):
            with self.assertRaises(ValueError):
                strict_object(raw)

    def test_oracle_notes_audit_ids_and_solutions_never_enter_main_history(self):
        case = small_case()
        text = json.dumps(public_history(case), ensure_ascii=False)
        for secret in ("PRIVATE_ORACLE_SECRET", "PRIVATE_WITNESS", "PRIVATE_SOLUTION",
                       "PRIVATE_AUDIT_ID", "PRIVATE_FAMILY", "PRIVATE_SPLIT"):
            self.assertNotIn(secret, text)
        self.assertNotIn(replay(case)["A"].fen(), text)
        self.assertNotIn("CURRENT state", text)
        self.assertIn("ANALYSIS", text)
        self.assertEqual(gold_answer(case)["pieces"]["c5"], ".")
        self.assertIn("CURRENT state", public_history(case, "gold")[0]["content"])
        self.assertNotIn("PRIVATE_ORACLE_SECRET", json.dumps(public_history(case, "gold")))

    def test_all_cooperative_witnesses_have_identical_public_directory(self):
        for case in self.cooperation:
            result = validate_case(case)
            self.assertTrue(result["communication_witness_verified"])
            witnesses = case["metadata"].get("witnesses", [case["metadata"]["witness"]])
            for witness in witnesses:
                self.assertEqual(role_directory(case), role_directory(witness))
                self.assertEqual(public_history(case, event_ids=case["private_views"]["coordinator"]),
                                 public_history(witness, event_ids=witness["private_views"]["coordinator"]))
            if case["subtype"] == "evidence_routing":
                self.assertEqual(len(result["indispensable_roles_verified"]), 2)

    def test_counterfactual_directory_or_extra_oracle_field_is_rejected(self):
        case = copy.deepcopy(self.cooperation[0])
        role = next(iter(case["role_directory"]))
        case["metadata"]["witness"]["role_directory"][role]["oracle_answer"] = "castle"
        with self.assertRaisesRegex(ValueError, "role directory"):
            validate_case(case)
        case = copy.deepcopy(self.cooperation[0])
        role = next(iter(case["role_directory"]))
        case["role_directory"][role]["games"].append("UNKNOWN")
        with self.assertRaisesRegex(ValueError, "role directory"):
            validate_case(case)

    def test_role_indispensability_claim_cannot_hide_evidence_seen_elsewhere(self):
        original = next(c for c in self.cooperation if c["subtype"] == "evidence_routing")
        case = copy.deepcopy(original)
        witness = case["metadata"]["witnesses"][0]
        witness["required_role"] = next(r for r in case["private_views"]
                                       if r not in {"coordinator", witness["required_role"]})
        with self.assertRaisesRegex(ValueError, "distinguishing evidence"):
            validate_case(case)
        case = copy.deepcopy(original)
        case["metadata"]["witnesses"][1]["indistinguishable_roles"] = ["coordinator"]
        with self.assertRaisesRegex(ValueError, "indistinguishable-role"):
            validate_case(case)


if __name__ == "__main__":
    unittest.main()
