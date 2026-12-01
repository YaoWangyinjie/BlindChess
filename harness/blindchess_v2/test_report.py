"""Guard diagnostic denominators and prevent pairing incompatible experiments."""
import copy
import unittest

from .report import summarize


def record(condition="full", passed=True):
    return {"case": "case-a", "agent": "bare", "domain": "context", "condition": condition,
            "split": "development", "sender": "reference", "passed": passed, "status": "scored",
            "grade": {"format_valid": True, "passed": passed, "content_passed": passed},
            "budget": {"calls": 1, "consumed_tokens": 25, "usage_complete": True, "records": []},
            "config": {"model": "model-a", "budgets": {"output_tokens": 2048}}}


class ReportTests(unittest.TestCase):
    def test_different_budgets_are_not_paired_or_aggregated(self):
        gold = record("gold")
        full = record("full", False)
        altered = copy.deepcopy(full)
        altered["config"]["budgets"]["output_tokens"] = 160
        result = summarize([gold, full, altered])
        self.assertEqual(len(result["groups"]), 3)
        diagnostics = result["paired_diagnostics"]
        self.assertEqual(len(diagnostics), 2)
        self.assertEqual(sum(bool(d["diagnostic_flags"]) for d in diagnostics), 1)

    def test_repeats_do_not_silently_replace_each_other(self):
        result = summarize([record("gold"), record("gold"), record("full", False)])
        self.assertEqual(result["paired_diagnostics"][0]["pair_status"], "ambiguous_repeats_not_paired")

    def test_protocol_failures_keep_end_to_end_denominator(self):
        good = record()
        failed = record(passed=False)
        del failed["grade"]
        failed.update(status="protocol_failure", error_code="context_budget")
        result = summarize([good, failed])["groups"][0]
        self.assertEqual((result["episodes"], result["successes"]), (2, 1))
        self.assertEqual((result["format_attempted"], result["format_valid"]), (1, 1))
        self.assertEqual(result["protocol_failures"], {"context_budget": 1})
