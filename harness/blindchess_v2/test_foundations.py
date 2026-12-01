"""Independent checks of prompt isolation, unambiguous scoring and call budgets."""
from argparse import Namespace
from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import chess

from . import foundations as f
from .budget import AuditedBackend, BudgetError


def state_case():
    return {
        "id": "PRIVATE_ID_SENTINEL", "domain": "state",
        "facts": "One current game. White rook on a1, black king on e8. All other squares are empty. White to move.",
        "question": "Report a1, a2, e8 and the side to move.",
        "expected": {"pieces": {"a1": "R", "a2": ".", "e8": "k"}, "turn": "white"},
        "provenance": {"private_note": "PRIVATE_PROVENANCE_SENTINEL"},
    }


def fact_case():
    return {
        "id": "fact-fixture", "domain": "facts",
        "facts": "The alpha category has code X. Slot A holds alpha; slot B is absent. The switch is on.",
        "question": "Report slots A and B under values, and whether the switch is active.",
        "expected": {"values": {"A": "X", "B": "."}, "active": True},
        "provenance": {},
    }


def planning_case():
    fen = "7k/5Q2/6K1/8/8/8/8/8 w - - 0 1"
    board = chess.Board(fen)
    mates = []
    for move in board.legal_moves:
        child = board.copy()
        child.push(move)
        if child.is_checkmate():
            mates.append(move.uci())
    assert board.is_valid() and len(mates) > 1
    return {
        "id": "plan-fixture", "domain": "planning",
        "facts": "White king g6, white queen f7, black king h8. All other squares are empty. White to move.",
        "question": "Find a legal move that gives immediate checkmate.",
        "expected": {"move": mates[0]}, "accepted_moves": mates,
        "provenance": {"final_fen": fen},
    }


class PromptIsolationTests(unittest.TestCase):
    def test_private_answers_do_not_change_any_prompt(self):
        for case in (state_case(), fact_case(), planning_case()):
            altered = deepcopy(case)
            altered["id"] = "OTHER_PRIVATE_ID"
            altered["provenance"] = {"secret": "DIFFERENT_PRIVATE_EVIDENCE"}
            if case["domain"] == "state":
                altered["expected"] = {"pieces": {"a1": "q", "a2": "K", "e8": "."}, "turn": "black"}
            elif case["domain"] == "facts":
                altered["expected"] = {"values": {"A": "Z", "B": "Y"}, "active": False}
            else:
                altered["expected"] = {"move": "a1a8"}
                altered["accepted_moves"] = ["a1a8"]
            for mode in f.MODES:
                self.assertEqual(f.messages(case, mode), f.messages(altered, mode))
                rendered = json.dumps(f.messages(case, mode))
                self.assertNotIn("PRIVATE_ID_SENTINEL", rendered)
                self.assertNotIn("PRIVATE_PROVENANCE_SENTINEL", rendered)

    def test_public_facts_and_query_identical_in_all_conditions(self):
        case = state_case()
        bodies = [f.messages(case, mode)[1]["content"].split("\n\nResponse contract:\n")[0]
                  for mode in f.MODES]
        self.assertEqual(len(set(bodies)), 1)
        self.assertEqual(bodies[0], case["facts"] + "\n\nTask:\n" + case["question"])
        for mode in f.MODES:
            messages = f.messages(case, mode)
            self.assertEqual([m["role"] for m in messages], ["system", "user"])
            self.assertTrue(all(set(m) == {"role", "content"} for m in messages))
            self.assertIn("No code", messages[0]["content"])
            self.assertIn("external tools", messages[0]["content"])


class ScoringTests(unittest.TestCase):
    def test_valid_but_wrong_value_is_content_not_format_failure(self):
        case = state_case()
        wrong = deepcopy(case["expected"])
        wrong["pieces"]["a2"] = "p"
        grade = f.grade(case, json.dumps(wrong), "explicit_json")
        self.assertTrue(grade["format_valid"])
        self.assertFalse(grade["passed"])
        self.assertEqual(grade["fields_correct"], 3)

    def test_booleans_do_not_accept_numbers_or_quoted_values(self):
        case = fact_case()
        for wrong in (1, "true"):
            answer = deepcopy(case["expected"])
            answer["active"] = wrong
            grade = f.grade(case, json.dumps(answer), "compact_json")
            self.assertFalse(grade["format_valid"])
            self.assertFalse(grade["content_correct"])
            self.assertFalse(grade["fields"]["active"]["valid"])

    def test_public_code_enumeration_is_part_of_format_contract(self):
        case = fact_case()
        case["public_codes"] = ["X", "Y"]
        answer = deepcopy(case["expected"])
        answer["values"]["A"] = "Z"
        grade = f.grade(case, json.dumps(answer), "explicit_json")
        self.assertFalse(grade["format_valid"])
        self.assertFalse(grade["fields"]["values.A"]["valid"])

    def test_duplicate_json_keys_have_no_recovered_content(self):
        grade = f.grade(fact_case(), '{"values":{"A":"X","B":"."},"active":false,"active":true}',
                        "explicit_json")
        self.assertFalse(grade["passed"])
        self.assertEqual(grade["fields_recovered"], 0)

    def test_dotted_json_aliases_never_override_nested_answers(self):
        case = state_case()
        answer = deepcopy(case["expected"])
        answer["pieces"]["a1"] = "Q"
        answer["pieces.a1"] = "R"
        grade = f.grade(case, json.dumps(answer), "explicit_json")
        self.assertFalse(grade["format_valid"])
        self.assertFalse(grade["content_correct"])
        self.assertEqual(grade["fields_recovered"], 0)

    def test_extra_unique_field_is_format_only_when_requested_values_correct(self):
        case = state_case()
        answer = deepcopy(case["expected"])
        answer["pieces"]["h8"] = "."
        grade = f.grade(case, json.dumps(answer), "compact_json")
        self.assertFalse(grade["passed"])
        self.assertFalse(grade["format_valid"])
        self.assertTrue(grade["content_correct"])
        self.assertEqual(grade["fields_total"], 4)

    def test_only_prespecified_json_wrapper_is_recoverable(self):
        case = state_case()
        answer = json.dumps(case["expected"])
        fenced = f.grade(case, "```json\n" + answer + "\n```", "explicit_json")
        self.assertFalse(fenced["passed"])
        self.assertTrue(fenced["content_correct"])
        prose = f.grade(case, "Here is my answer: " + answer, "explicit_json")
        self.assertFalse(prose["content_correct"])
        self.assertEqual(prose["fields_recovered"], 0)

    def test_text_order_and_whitespace_do_not_change_answer(self):
        grade = f.grade(fact_case(), "active = true\nvalues.B=.\nvalues.A=X\n", "explicit_text")
        self.assertTrue(grade["passed"])

    def test_text_unknown_fields_are_diagnostic_only(self):
        grade = f.grade(fact_case(), "values.A=X\nvalues.B=.\nactive=true\nextra=ignored", "explicit_text")
        self.assertFalse(grade["passed"])
        self.assertTrue(grade["content_correct"])

    def test_duplicate_requested_text_fields_are_not_recovered(self):
        for last in ("true", "false"):
            grade = f.grade(fact_case(), "values.A=X\nvalues.B=.\nactive=true\nactive=" + last,
                            "explicit_text")
            self.assertFalse(grade["content_correct"])
            self.assertEqual(grade["fields_recovered"], 0)

    def test_text_quoted_strings_and_uppercase_boolean_are_not_silently_repaired(self):
        grade = f.grade(fact_case(), 'values.A="X"\nvalues.B=.\nactive=True', "explicit_text")
        self.assertFalse(grade["format_valid"])
        self.assertFalse(grade["fields"]["values.A"]["valid"])
        self.assertFalse(grade["fields"]["active"]["valid"])

    def test_all_mating_moves_accepted_and_legal_nonmate_separated(self):
        case = planning_case()
        for move in case["accepted_moves"]:
            grade = f.grade(case, json.dumps({"move": move}), "explicit_json")
            self.assertTrue(grade["passed"])
            self.assertTrue(grade["move_legal"])
            self.assertTrue(grade["move_mates"])
        board = chess.Board(case["provenance"]["final_fen"])
        other = next(move.uci() for move in board.legal_moves if move.uci() not in case["accepted_moves"])
        grade = f.grade(case, json.dumps({"move": other}), "compact_json")
        self.assertTrue(grade["format_valid"])
        self.assertTrue(grade["move_legal"])
        self.assertFalse(grade["move_mates"])
        self.assertFalse(grade["passed"])

    def test_invalid_uci_never_crashes_planning_grader(self):
        for move in ("e1e1", "0000", "Qg7#", "a9a8", "f7f8k"):
            grade = f.grade(planning_case(), json.dumps({"move": move}), "compact_json")
            self.assertFalse(grade["format_valid"])
            self.assertFalse(grade["passed"])
            self.assertNotIn("move_legal", grade)


class FrozenPromptTests(unittest.TestCase):
    def write_fixture(self, directory):
        case = state_case()
        corpus = directory / "cases.jsonl"
        corpus.write_text(json.dumps(case) + "\n", encoding="utf-8")
        prompts = directory / "public_prompts.jsonl"
        records = [{"audit_id": case["id"], "mode": mode, "messages": f.messages(case, mode)}
                   for mode in f.MODES]
        prompts.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
        manifest = {"cases_sha256": f.digest(corpus), "prompt_sha256": f.digest(prompts)}
        (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        return case, records, manifest

    def test_frozen_corpus_and_public_prompts_must_match_actual_renderer(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            case, records, manifest = self.write_fixture(directory)
            with patch.object(f, "DATA", directory):
                loaded, _ = f.load_cases()
                self.assertEqual(loaded, [case])
                records[0]["messages"][1]["content"] += "\nUnexpected prompt mutation."
                prompts = directory / "public_prompts.jsonl"
                prompts.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
                manifest["prompt_sha256"] = f.digest(prompts)
                (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
                with self.assertRaises(ValueError):
                    f.load_cases()

    def test_changed_corpus_or_prompt_bytes_rejected_before_use(self):
        for filename in ("cases.jsonl", "public_prompts.jsonl"):
            with self.subTest(filename=filename), tempfile.TemporaryDirectory() as temporary:
                directory = Path(temporary)
                self.write_fixture(directory)
                path = directory / filename
                path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
                with patch.object(f, "DATA", directory), self.assertRaises(ValueError):
                    f.load_cases()


class BudgetAndRuntimeTests(unittest.TestCase):
    def test_one_call_budget_and_actual_usage_are_enforced(self):
        class Backend:
            def call_with_limit(self, messages, cap):
                self.cap = cap
                return "answer", {"prompt_tokens": 20, "completion_tokens": 3}, "stop"

        backend = Backend()
        ledger = AuditedBackend(backend, f.CONFIG, lambda messages: 20)
        messages = f.messages(state_case(), "explicit_text")
        ledger(messages)
        self.assertEqual(backend.cap, 512)
        self.assertEqual(ledger.snapshot()["consumed_tokens"], 23)
        with self.assertRaises(BudgetError) as rejected:
            ledger(messages)
        self.assertEqual(rejected.exception.code, "call_budget")
        self.assertEqual(ledger.snapshot()["calls"], 1)

    def test_runner_preflights_every_request_before_first_generation(self):
        @contextmanager
        def fake_local_endpoint(*args, **kwargs):
            yield "http://127.0.0.1:12345/v1", "fake-model"

        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "run.jsonl"
            (out.parent / "protocol.md").write_text("Frozen test protocol", encoding="utf-8")
            args = Namespace(weights="unused.gguf", out=out, device="Vulkan1")
            manifest = {"cases_sha256": "casehash", "prompt_sha256": "prompthash"}
            with patch.object(f, "load_cases", return_value=([state_case()], manifest)), \
                 patch.object(f, "sources", return_value={}), \
                 patch.object(f, "digest", return_value="fakehash"), \
                 patch.object(f, "local_endpoint", fake_local_endpoint), \
                 patch.object(f, "LlamaInspector") as inspector, \
                 patch.object(f, "Endpoint") as endpoint:
                inspector.return_value.verify_context.return_value = {"context_per_slot": 8192, "slots": 1}
                inspector.return_value.count_prompt_tokens.return_value = 8192
                with self.assertRaisesRegex(ValueError, "exceeds context"):
                    f.run(args)
                endpoint.return_value.call_with_limit.assert_not_called()
                self.assertEqual(inspector.return_value.count_prompt_tokens.call_count, len(f.MODES))
                self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
