from copy import deepcopy
import unittest
from .ladder import build_cases

from .report import episode, summarize


def trial(case, mode, passed, model="test"):
    return {"case": case["id"], "level": 1, "domain": case["domain"], "passed": passed,
            "condition": mode, "status": "completed", "config": {"model": model, "agent": "bare",
            "receiver": "bare", "cases_sha256": "corpus", "source_hashes": {"run.py": "hash"}},
            "budget": {"calls": 1, "records": [{"dispatched": True, "charged_tokens": 12}],
                       "consumed_tokens": 12, "usage_complete": True}}


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.cases = [dict(c, id="c" + str(c["world"]), pair_id="pair") for c in build_cases()
                      if c["family"] == "rook_return" and c["level"] == 1]

    def test_counterfactual_coverage_and_partial_paired_cells(self):
        a, b = self.cases
        rows = [trial(a, "gold", True), trial(a, "short", False), trial(b, "gold", True)]
        c = next(iter(summarize(rows, self.cases, "corpus")["cohorts"].values()))
        p = next(r for r in c["contrasts"] if r["before"] == "gold")
        self.assertEqual((p["paired"], p["loss"], p["missing_after"]), (1, 1, ["c1"]))
        w = {r["condition"]: r for r in c["worlds"]}
        self.assertTrue(w["gold"]["both_pass"])
        self.assertIsNone(w["short"]["both_pass"])

    def test_comparable_configuration_and_duplicate_rejection(self):
        case = self.cases[0]
        x = trial(case, "gold", True)
        y = deepcopy(x)
        y["config"]["source_hashes"]["report.py"] = "changed"
        with self.assertRaisesRegex(ValueError, "Repeated"):
            summarize([x,y], self.cases, "corpus")
        y["config"]["source_hashes"]["run.py"] = "changed"
        self.assertEqual(len(summarize([x,y], self.cases, "corpus")["cohorts"]), 2)

    def test_unreached_execution_and_root_format_distinguished(self):
        c = {"id":"plan", "level":1, "domain":"planning"}
        r = trial(c, "full", False)
        r["decisions"] = [{"path": [], "legal": False, "winning": False, "format_valid": False}]
        p = episode(r, c)["plan"]
        self.assertIsNone(p["first_legal"])
        self.assertIsNone(p["execution"])
        self.assertIsNone(p["root_commitment"])

    def test_supplied_plan_does_not_become_a_model_first_move(self):
        case = {"id": "plan", "level": 3, "domain": "planning"}
        row = trial(case, "given_plan", False)
        row["provided_plan"] = {"source": "referee", "move": "a1a2", "replies": {"h8h7": "a2a7"}}
        row["execution_passed"] = False
        row["decisions"] = [{"path": ["a1a2", "h8h7"], "source": "agent", "move": "a2a3",
                             "format_valid": True, "legal": True, "winning": False,
                             "matches_prior_commitment": False}]
        plan = episode(row, case)["plan"]
        self.assertEqual(plan["root_source"], "referee")
        self.assertIsNone(plan["root_format"])
        self.assertIsNone(plan["first_winning"])
        self.assertIsNone(plan["first_legal"])
        self.assertIsNone(plan["root_move"])
        self.assertEqual(plan["provided_move"], "a1a2")
        self.assertEqual(plan["continuation_decisions"], 1)
        self.assertEqual(plan["continuation_format_valid"], 1)
        self.assertFalse(plan["execution"])

    def test_supplied_mate_in_one_is_excluded_from_diagnostic_denominator(self):
        case = {"id": "plan", "level": 1, "domain": "planning"}
        row = trial(case, "given_plan", False)
        row["status"] = "diagnostic_not_applicable"
        row["provided_plan"] = {"source": "referee", "move": "a1a2", "replies": {}}
        row["decisions"] = []
        row["budget"] = {"calls": 0, "records": [], "consumed_tokens": 0, "usage_complete": True}
        summary = summarize([row], [case], "corpus")
        group = next(iter(summary["cohorts"].values()))["by_level"][0]
        self.assertEqual((group["count"], group["passed"], group["not_applicable"]), (0, 0, 1))

    def test_first_observed_mistake_survives_a_correct_endpoint(self):
        case = self.cases[0]
        r = trial(case, "stream", True)
        r["trace"] = [{"stage":"update", "turn":2, "grade":{"passed":False, "format_valid":True,
                      "correct_fields":{"pieces.a1": False, "turn":True}}}]
        detail = episode(r, case)
        self.assertTrue(detail["passed"])
        self.assertEqual(detail["state"]["first_observed_error"]["wrong_fields"], ["pieces.a1"])

    def test_length_family_excluded_from_counterfactual_denominator(self):
        c = {"id":"length4", "level":1, "domain":"context", "pair_id":"trajectory",
             "world":"length", "events":[{}]*4}
        v = next(iter(summarize([trial(c, "stream", True)], [c], "corpus")["cohorts"].values()))
        self.assertEqual(v["worlds"], [])
        self.assertEqual(v["length_profiles"][0]["missing_plies"], [8,16,32])

    def test_both_worlds_can_read_rights_and_disagree_on_legality(self):
        rows = [trial(c, "gold", False) for c in self.cases]
        for i,row in enumerate(rows):
            row["terminal"] = {"format_valid":True, "correct_fields":{
                "castling": True, "legal.e1g1": i==1, "pieces.h1":False}}
        data = summarize(rows, self.cases, "corpus")
        catalog = data["counterfactual_field_gold_w0_w1"]["pair"]
        self.assertEqual(set(catalog), {"castling", "legal.e1g1"})
        scores = next(iter(data["cohorts"].values()))["worlds"][0]["critical_fields"]
        self.assertTrue(scores["castling"]["both_correct"])
        self.assertFalse(scores["legal.e1g1"]["both_correct"])
        self.assertEqual(catalog["legal.e1g1"], [True, False])

    def test_unobserved_critical_field_excluded_when_terminal_missing(self):
        rows = [trial(self.cases[0], "gold", False)]
        data = summarize(rows, self.cases, "corpus")
        scores = next(iter(data["cohorts"].values()))["worlds"][0]["critical_fields"]
        self.assertIsNone(scores["castling"]["both_correct"])
        self.assertEqual(scores["castling"]["unobserved_reason"], ["terminal_not_reached", "world_not_run"])


if __name__ == "__main__":
    unittest.main()
