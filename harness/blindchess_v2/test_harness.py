"""Offline oracle/scripted integration; these checks do not measure model ability."""
from blindchess_paths import REPO, dataset
import copy
import json
from pathlib import Path
import unittest

import chess

from .adapters import decide
from .budget import AuditedBackend, BudgetConfig, BudgetError
from .build import assign_splits
from .core import gold_answer, public_history, query_text, replay
from .harness import Episode, shadow_probe
from .planning import solve_mate_in_two

DATA = dataset("v2") / "cases.jsonl"


class Scripted:
    def __init__(self, answers):
        self.answers = iter(answers)

    def call_with_limit(self, messages, limit):
        answer = next(self.answers)
        if not isinstance(answer, str):
            answer = json.dumps(answer)
        return answer, {"prompt_tokens": 7, "completion_tokens": 5, "total_tokens": 12}, "stop"


def ledger(answers, **config):
    options = dict(context_tokens=32768, output_tokens=2048, max_calls=64,
                   total_tokens=1048576, note_bytes=8192)
    options.update(config)
    return AuditedBackend(Scripted(answers), BudgetConfig(**options), lambda _: 7)


class HarnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = [json.loads(line) for line in DATA.read_text(encoding="utf-8").splitlines()]

    def context(self):
        return next(c for c in self.cases if c["domain"] == "context")

    def planning(self):
        return next(c for c in self.cases if c["domain"] == "planning")

    def test_all_cases_pass_private_scripted_oracle(self):
        for case in self.cases:
            if case["query"]["kind"] == "state":
                answers = [gold_answer(case)]
            else:
                solution = solve_mate_in_two(replay(case)["P"])
                first = sorted(solution)[0]
                replies = {d: ms[0] for d, ms in solution[first].items()}
                answers = [{"first": first, "replies": replies}]
                answers.extend({"move": replies[d]} for d in sorted(replies))
            result = Episode(case, "bare", ledger(answers), live_plies=0).run()
            self.assertEqual(result["status"], "scored", case["id"])
            self.assertTrue(result["passed"], case["id"])

    def test_legal_probe_does_not_mask_illegal_continuation(self):
        case = self.context()
        result = Episode(case, "bare", ledger([gold_answer(case), {"move": "a1a8"}])).run()
        self.assertTrue(result["probe_passed"])
        self.assertFalse(result["passed"])
        self.assertFalse(result["continuation_passed"])

    def test_budget_failure_after_correct_probe_still_fails_episode(self):
        case = self.context()
        result = Episode(case, "bare", ledger([gold_answer(case)], max_calls=1)).run()
        self.assertTrue(result["probe_passed"])
        self.assertEqual(result["error_code"], "call_budget")
        self.assertFalse(result["passed"])

    def test_memory_retry_no_truncation_and_query_hidden_before_note(self):
        case = self.context()
        full_note = "过长" * 100
        accepted = "short-note"
        result = Episode(case, "bare", ledger([full_note, accepted, gold_answer(case)], note_bytes=20),
                         condition="summary", live_plies=0).run()
        self.assertTrue(result["passed"])
        self.assertEqual([n["accepted"] for n in result["notes"]], [False, True])
        self.assertEqual(result["notes"][0]["text"], full_note)
        receiver = result["turns"][-1]["calls"][0]["messages"]
        self.assertIn(accepted, str(receiver))
        self.assertNotIn(full_note, str(receiver))
        for turn in result["turns"][:-1]:
            self.assertNotIn(query_text(case), str(turn["calls"]))

    def test_memory_exhaustion_is_not_chess_failure(self):
        case = self.context()
        result = Episode(case, "bare", ledger(["too long", "still long"], note_bytes=2),
                         condition="summary", live_plies=0).run()
        self.assertEqual(result["error_code"], "note_budget")
        self.assertNotIn("grade", result)
        self.assertEqual(result["budget"]["calls"], 2)

    def test_plan_clones_are_independent_and_every_defense_executes(self):
        case = self.planning()
        solution = solve_mate_in_two(replay(case)["P"])
        first = sorted(solution)[0]
        replies = {d: ms[0] for d, ms in solution[first].items()}
        answers = [{"first": first, "replies": replies}]
        answers.extend({"move": replies[d]} for d in sorted(replies))
        result = Episode(case, "bare", ledger(answers), condition="plan-retention").run()
        self.assertTrue(result["passed"])
        self.assertEqual(result["execution_coverage"], len(replies))
        for turn in result["turns"][1:]:
            messages = turn["calls"][0]["messages"]
            previous_executions = [m for m in messages if m["role"] == "user" and "Continue the actual game." in m["content"]]
            self.assertEqual(len(previous_executions), 1)

    def test_plan_handoff_sender_plans_and_receiver_gets_only_note(self):
        case = self.planning()
        solution = solve_mate_in_two(replay(case)["P"])
        first = sorted(solution)[0]
        replies = {d: ms[0] for d, ms in solution[first].items()}
        plan = {"first": first, "replies": replies}
        answers = ["private planning review", plan, "private memory review", "accepted plan note"]
        answers.extend({"move": replies[d]} for d in sorted(replies))
        result = Episode(case, "bare", ledger(answers), condition="plan-handoff", sender="reference").run()
        self.assertTrue(result["passed"])
        self.assertEqual(result["plan_author"], "reference")
        self.assertEqual(result["turns"][0]["agent"], "reference")
        for turn in result["turns"][2:]:
            self.assertEqual(turn["agent"], "bare")
            receiver = str(turn["calls"][0]["messages"])
            self.assertIn("accepted plan note", receiver)
            self.assertNotIn("private planning review", receiver)
            self.assertNotIn("private memory review", receiver)
            self.assertNotIn(case["events"][0]["id"], receiver)

    def test_communication_and_disabled_control_share_final_envelope(self):
        case = next(c for c in self.cases if c["domain"] == "cooperation")
        role = next(r for r in case["private_views"] if r != "coordinator")
        response = {"final": gold_answer(case)}
        team = Episode(case, "bare", ledger([{"send": role, "message": "Provide your events."},
                                               "public evidence only", response]),
                       condition="cooperate", live_plies=0).run()
        disabled = Episode(case, "bare", ledger([response]), condition="no-communication", live_plies=0).run()
        self.assertTrue(team["passed"])
        self.assertTrue(disabled["passed"])
        self.assertEqual(len(team["communication"]), 1)
        self.assertEqual(disabled["communication"], [])
        request = disabled["turns"][0]["calls"][0]["messages"][-1]["content"]
        self.assertIn('{"final":ANSWER_OBJECT}', request)

    def test_private_recorder_does_not_receive_other_recorders_events(self):
        case = next(c for c in self.cases if c["subtype"] == "evidence_routing")
        witness = case["metadata"]["witnesses"][0]
        role = witness["required_role"]
        result = Episode(case, "bare", ledger([{"send": role, "message": "Which history do you hold?"},
                                                  "reply", {"final": gold_answer(case)}]),
                         condition="cooperate", live_plies=0).run()
        self.assertTrue(result["passed"])
        recorder = result["turns"][1]["calls"][0]["messages"]
        own = set(case["private_views"][role])
        for event in case["events"]:
            if event["id"] not in own:
                self.assertNotIn(event["id"] + " COMMIT", str(recorder))

    def test_source_and_counterfactual_dependents_share_split(self):
        cases = copy.deepcopy(self.cases)
        counts = assign_splits(cases, 20261124)
        self.assertEqual(counts, {"holdout": 46, "development": 20})
        families = {}
        for case in cases:
            families.setdefault(case["family_id"], set()).add(case["split"])
            related = case["metadata"].get("background_family_id")
            if related:
                other = next(c for c in cases if c["family_id"] == related)
                self.assertEqual(case["split_group"], other["split_group"])
                self.assertEqual(case["split"], other["split"])
        self.assertTrue(all(len(splits) == 1 for splits in families.values()))

    def test_short_control_has_target_updates_not_only_distractors(self):
        case = self.context()
        text = public_history(case, "short")[0]["content"]
        self.assertEqual(text.count(" COMMIT "), 8)
        self.assertNotIn("COMMIT [B]", text)

    def test_shadow_probe_does_not_mutate_main_case(self):
        case = self.context()
        original = copy.deepcopy(case)
        checkpoint = case["checkpoints"][0]
        result = shadow_probe(case, "bare", ledger([{}]), checkpoint)
        self.assertEqual(case, original)
        self.assertEqual(result["status"], "scored")
        self.assertFalse(result["passed"])

    def test_existing_frameworks_have_text_only_integration(self):
        history = [{"role": "user", "content": 'Return {"move":"e2e4"}.'}]
        trace = []
        answer = decide("smolagents", history, ledger([
            {"name": "final_answer", "arguments": {"answer": {"move": "e2e4"}}}]), trace)
        self.assertEqual(json.loads(answer), {"move": "e2e4"})
        trace = []
        answer = decide("autogen", history, ledger(["analysis only", {"move": "e2e4"}]), trace)
        self.assertEqual(json.loads(answer), {"move": "e2e4"})
        self.assertEqual([t["role"] for t in trace], ["analyst", "captain"])

    def test_framework_cannot_swallow_budget_exception(self):
        history = [{"role": "user", "content": "Submit a note."}]
        # Force the SDK retry/fallback path: no request is allowed to reach backend.
        blocked = ledger([], total_tokens=1)
        with self.assertRaises(BudgetError) as context:
            decide("smolagents", history, blocked, [])
        self.assertEqual(context.exception.code, "token_budget")
        self.assertEqual(blocked.calls, 0)


if __name__ == "__main__":
    unittest.main()
