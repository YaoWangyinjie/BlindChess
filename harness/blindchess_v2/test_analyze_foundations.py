"""Checks of paired accounting, artifact integrity and non-causal error labels."""
import csv
import json
from pathlib import Path
import tempfile
import unittest

import chess

from .analyze_foundations import analyze_model, inspect_record, paired, write_outputs
from .foundations import MODES, flatten, grade, messages


def make_case(index=0):
    return {"id": f"state-{index}", "domain": "state", "facts": "White king at e1. All other squares empty.",
            "question": "Report e1, e4 and turn.", "expected": {"pieces": {"e1": "K", "e4": "."}, "turn": "white"},
            "provenance": {}}


def make_record(case, mode, raw=None):
    if raw is None:
        raw = "pieces.e1=K\npieces.e4=.\nturn=white" if mode == "explicit_text" else json.dumps(case["expected"])
    return {"case": case["id"], "domain": case["domain"], "mode": mode, "raw": raw,
            "messages": messages(case, mode), "status": "completed", "grade": grade(case, raw, mode),
            "config": {"cases_sha256": "frozen", "model": "test", "source_hashes": {"source.py": "a"},
                       "budgets": {"output_tokens": 512}},
            "budget": {"calls": 1, "usage_complete": True, "consumed_tokens": 15,
                       "records": [{"usage": {"prompt_tokens": 10, "completion_tokens": 5},
                                    "prompt_tokens_preflight": 10, "length_exhausted": False, "seconds": 1.0}]}}


class FoundationsAnalysisTests(unittest.TestCase):
    def test_matrix_complete_and_all_pass(self):
        case = make_case()
        result = analyze_model([case], [make_record(case, mode) for mode in MODES], "frozen")
        self.assertEqual(result["totals"]["passed"], 3)
        self.assertEqual(result["totals"]["total_tokens"], 45)
        self.assertEqual(result["groups"]["state"]["compact_json"]["fields_correct"], 3)

    def test_missing_duplicate_and_unknown_matrix_rejected(self):
        case = make_case()
        records = [make_record(case, mode) for mode in MODES]
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            analyze_model([case], records[:-1])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            analyze_model([case], records + records[:1])
        records[-1]["case"] = "unknown"
        with self.assertRaisesRegex(ValueError, "unexpected"):
            analyze_model([case], records)

    def test_regrading_detects_tampered_score(self):
        case = make_case()
        record = make_record(case, "compact_json")
        record["grade"]["passed"] = False
        with self.assertRaisesRegex(ValueError, "regrading"):
            inspect_record(case, record)

    def test_bad_json_does_not_become_chess_error(self):
        case = make_case()
        record = make_record(case, "compact_json", '{"pieces":{"e1":"K","e1":"k"},"turn":"white"}')
        result = inspect_record(case, record)
        self.assertEqual(result["fields_recovered"], 0)
        self.assertIn("format", result["tags"])
        self.assertNotIn("state_reading", result["tags"])

    def test_wrong_valid_values_and_missing_are_separate(self):
        case = make_case()
        record = make_record(case, "compact_json", '{"pieces":{"e1":"k"},"turn":"white"}')
        result = inspect_record(case, record)
        self.assertEqual(result["fields_recovered"], 2)
        self.assertEqual(result["fields_correct"], 1)
        self.assertEqual([e["issue"] for e in result["field_errors"]], ["wrong_value", "missing"])
        self.assertIn("state_reading", result["tags"])

    def test_pair_counts_gains_and_losses_without_net_concealment(self):
        cases = [{"id": "a", "modes": {"before": {k: False for k in ("passed", "format_valid", "content_correct")},
                                       "after": {k: True for k in ("passed", "format_valid", "content_correct")}}},
                 {"id": "b", "modes": {"before": {k: True for k in ("passed", "format_valid", "content_correct")},
                                       "after": {k: False for k in ("passed", "format_valid", "content_correct")}}}]
        score = paired(cases, "before", "after")
        self.assertEqual(score["passed"]["gain"], 1)
        self.assertEqual(score["passed"]["loss"], 1)
        self.assertEqual(score["passed"]["case_ids"]["gain"], ["a"])

    def test_prompt_or_configuration_change_is_rejected(self):
        case = make_case()
        records = [make_record(case, mode) for mode in MODES]
        records[-1]["messages"][-1]["content"] += "new fact"
        with self.assertRaisesRegex(ValueError, "prompt"):
            analyze_model([case], records)
        records = [make_record(case, mode) for mode in MODES]
        records[-1]["config"]["source_hashes"]["source.py"] = "changed"
        with self.assertRaisesRegex(ValueError, "Mixed"):
            analyze_model([case], records)
        records = [make_record(case, mode) for mode in MODES]
        with self.assertRaisesRegex(ValueError, "corpus"):
            analyze_model([case], records, "other-hash")
        with self.assertRaisesRegex(ValueError, "Cross-model"):
            analyze_model([case], records, expected_config={"different": True})

    def test_ledger_failure_cannot_be_silently_summarized(self):
        case = make_case()
        records = [make_record(case, mode) for mode in MODES]
        records[0]["budget"]["consumed_tokens"] += 1
        with self.assertRaisesRegex(ValueError, "ledger"):
            analyze_model([case], records)

    def test_planning_outcomes_separate_unreadable_illegal_and_nonmate(self):
        from .foundations_cases import build_cases
        case = next(c for c in build_cases() if c["domain"] == "planning")
        board = chess.Board(case["provenance"]["final_fen"])
        nonmate = next(m.uci() for m in board.legal_moves if m.uci() not in case["accepted_moves"])
        for raw, wanted in (("not JSON", "no_identifiable_move"),
                            ('{"move":"not-uci"}', "invalid_uci"),
                            ('{"move":"a1a2"}', "illegal_move"),
                            (json.dumps({"move": nonmate}), "legal_nonmate"),
                            (json.dumps(case["expected"]), "mate")):
            with self.subTest(wanted=wanted):
                detail = inspect_record(case, make_record(case, "compact_json", raw))
                self.assertEqual(detail["planning_outcome"], wanted)

    def test_real_32_case_oracle_roundtrip_and_temporary_reports(self):
        """Scripted answers only; temporary output is never a measured run."""
        from .foundations_cases import build_cases
        cases = build_cases()
        records = []
        for case in cases:
            for mode in MODES:
                raw = ("\n".join(key + "=" + (str(value).lower() if type(value) is bool else value)
                                 for key, value in flatten(case["expected"]).items())
                       if mode == "explicit_text" else json.dumps(case["expected"]))
                records.append(make_record(case, mode, raw))
        model = analyze_model(cases, records, "frozen")
        self.assertEqual(model["totals"]["passed"], 96)
        self.assertEqual(model["groups"]["planning"]["explicit_text"]["planning_outcomes"], {"mate": 8})
        summary = {"cases_sha256": "scripted-test-not-real-model-data", "models": {"q3": model, "q25": model}}
        with tempfile.TemporaryDirectory(prefix="blindchess-analysis-unit-") as folder:
            directory = Path(folder)
            write_outputs(directory, summary)
            with (directory / "per_case.csv").open(encoding="utf-8-sig") as stream:
                self.assertEqual(len(list(csv.DictReader(stream))), 64)
            self.assertIn("一步将杀", (directory / "report.md").read_text(encoding="utf-8"))
            self.assertEqual(json.loads((directory / "summary.json").read_text(encoding="utf-8"))["models"]["q3"]["totals"]["passed"], 96)


if __name__ == "__main__":
    unittest.main()
