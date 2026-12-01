"""Truth-blind, bounded post-hoc transformations; no semantic answer repair."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

from .foundations import grade
from .normalize_foundations import inspect, normalize, public_types, run


class NormalizationTests(unittest.TestCase):
    def setUp(self):
        self.expected = {"values": {"A": "X", "B": "."}, "active": True}
        self.schema = public_types(self.expected)

    def test_truth_values_are_erased_and_cannot_influence_normalization(self):
        alternative = {"values": {"A": "Z", "B": "Y"}, "active": False}
        self.assertEqual(self.schema, public_types(alternative))
        self.assertEqual(self.schema, {"values": {"A": "string", "B": "string"}, "active": "boolean"})
        for mode, raw in (("explicit_json", '{"values":{"A":"X","B":"."},"active":"false"}'),
                          ("explicit_text", '-values.A: X\n-values.B: .\n-active: false')):
            first = normalize(raw, mode, self.schema, "facts")
            second = normalize(raw, mode, public_types(alternative), "facts")
            self.assertEqual(first, second)
            self.assertTrue(first["changed"])

    def test_quoted_boolean_conversion_preserves_other_values_and_case(self):
        raw = '{"values":{"A":"x","B":"Z"},"active":"false"}'
        result = normalize(raw, "explicit_json", self.schema, "facts")
        self.assertTrue(result["changed"])
        self.assertEqual(result["changed_fields"], ["active"])
        self.assertEqual(json.loads(result["text"]), {"values": {"A": "x", "B": "Z"}, "active": False})

    def test_duplicate_json_rejected_even_when_values_identical(self):
        for raw in ('{"values":{"A":"X","A":"X","B":"."},"active":"true"}',
                    '{"values":{"A":"X","B":"."},"active":"true","active":"false"}'):
            result = normalize(raw, "explicit_json", self.schema, "facts")
            self.assertFalse(result["changed"])
            self.assertTrue(result["reason"].startswith("rejected:"))

    def test_missing_extra_malformed_and_fenced_json_rejected(self):
        raws = [
            '{"values":{"A":"X"},"active":"true"}',
            '{"values":{"A":"X","B":"."},"active":"true","extra":1}',
            '{"values":{"A":"X","B":"."},"active":"true"',
            '```json\n{"values":{"A":"X","B":"."},"active":"true"}\n```',
            '{"values.A":"X","values.B":".","active":"true"}',
        ]
        for raw in raws:
            with self.subTest(raw=raw):
                self.assertFalse(normalize(raw, "compact_json", self.schema, "facts")["changed"])

    def test_nonexact_boolean_representations_rejected(self):
        for value in ("True", "FALSE", " true", 1, None, "yes"):
            answer = {"values": {"A": "X", "B": "."}, "active": value}
            self.assertFalse(normalize(json.dumps(answer), "explicit_json", self.schema, "facts")["changed"])

    def test_supported_text_syntax_preserves_values(self):
        result = normalize("- values.A: x\nvalues.B=Z\n-active: false", "explicit_text", self.schema, "facts")
        self.assertTrue(result["changed"])
        self.assertEqual(result["text"], "values.A=x\nvalues.B=Z\nactive=false")
        self.assertEqual(result["changed_fields"], ["values.A", "active"])

    def test_text_duplicate_extra_missing_and_commentary_rejected(self):
        base = "-values.A: X\n-values.B: .\n-active: true"
        for raw in (base + "\n-active: true", base + "\n-active: false", base + "\n-extra: Z",
                    base + "\nThis is my answer.", "-values.A: X\n-active: true",
                    "-values.A: X\n-values.B: .\n-active: True",
                    "-values.A: X\n-values.B: .\n-active: \"true\""):
            with self.subTest(raw=raw):
                result = normalize(raw, "explicit_text", self.schema, "facts")
                self.assertFalse(result["changed"])
                self.assertTrue(result["reason"].startswith("rejected:"))

    def test_no_conversion_of_colon_without_bullet_or_field_alias(self):
        for raw in ("values.A: X\nvalues.B=.\nactive=true",
                    "- Values.A: X\n-values.B: .\n-active: true"):
            self.assertFalse(normalize(raw, "explicit_text", self.schema, "facts")["changed"])

    def test_already_conforming_answers_are_not_counted_as_conversions(self):
        for mode, raw in (("compact_json", json.dumps(self.expected)),
                          ("explicit_text", "values.A=X\nvalues.B=.\nactive=true")):
            result = normalize(raw, mode, self.schema, "facts")
            self.assertFalse(result["changed"])
            self.assertEqual(result["reason"], "no_supported_change")

    def test_planning_never_normalized(self):
        schema = public_types({"move": "e5f7"})
        for mode, raw in (("explicit_json", '{"move":"e5xe7"}'),
                          ("explicit_text", "-move: e5f7"),
                          ("explicit_text", "move=e5f7")):
            result = normalize(raw, mode, schema, "planning")
            self.assertEqual(result["reason"], "planning_excluded")
            self.assertFalse(result["changed"])
            self.assertIsNone(result["text"])

    def test_wrong_values_stay_wrong_and_original_grade_raw_are_unchanged(self):
        case = {"id": "wrong-booleans", "domain": "legality", "expected": {"legal": {"e7f7": False, "e7e1": True}}}
        raw = '{"legal":{"e7f7":"true","e7e1":"false"}}'
        record = {"case": case["id"], "domain": case["domain"], "mode": "explicit_json", "raw": raw,
                  "grade": grade(case, raw, "explicit_json")}
        original = deepcopy(record)
        result = inspect(case, record)
        self.assertEqual(record, original)
        self.assertEqual(result["original_grade"], original["grade"])
        self.assertEqual(result["raw_utf8_sha256"], sha256(raw.encode()).hexdigest())
        self.assertTrue(result["conversion"]["changed"])
        self.assertTrue(result["normalized_grade"]["format_valid"])
        self.assertFalse(result["normalized_grade"]["passed"])
        self.assertEqual(result["normalized_grade"]["fields_correct"], 0)
        self.assertFalse(result["newly_recoverable"])

    def test_protocol_must_exist_before_any_analysis(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(ValueError, "rules before"):
                run(Path(temporary))
            self.assertEqual(list(Path(temporary).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
