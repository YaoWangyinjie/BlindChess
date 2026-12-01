"""Information boundaries and stream/packed counterfactual controls."""
import json
import unittest

from blindchess_v2.core import gold_answer
from . import dialogue, ladder


class SessionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = ladder.build_cases()

    def setUp(self):
        self.case = next(c for c in self.cases if c["family"] == "adopt_king_line" and c["level"] == 2)

    def actor(self, case):
        # Scripted referee for testing the harness, never a model baseline.
        self.wire = []
        self.steps = 0
        def answer(messages, schema):
            self.wire.append(messages.copy())
            if "note" in schema["properties"]:
                return json.dumps({"note": "TRANSFERRED_NOTE"})
            if "legal" in schema["properties"]:
                return json.dumps(gold_answer(case, ladder.boards_at(case)))
            event = case["events"][self.steps]
            self.steps += 1
            q = dialogue.probe_query(event, self.steps)
            return json.dumps(gold_answer({"query": q}, ladder.boards_at(case, self.steps)))
        return answer

    def test_complete_matrix_scores_all_paired_histories(self):
        for case in self.cases:
            for mode in dialogue.CONDITIONS:
                with self.subTest(case=case["id"], mode=mode):
                    result = dialogue.run_episode(case, self.actor(case), mode)
                    self.assertTrue(result["passed"], result)
                    self.assertIsNone(result["first_observed_probe_error"])

    def test_causal_delivery_and_no_grade_feedback(self):
        case = self.case
        actor = self.actor(case)
        wrong = '{"pieces":{"a1":"K"},"turn":"white"}'
        def first_wrong(wire, schema):
            raw = actor(wire, schema)
            return wrong if len(self.wire) == 1 else raw
        result = dialogue.run_episode(case, first_wrong, "stream")
        self.assertEqual(len(self.wire), 1 + len(case["events"]))
        self.assertEqual(result["first_observed_probe_error"], 1)
        self.assertEqual(self.wire[1][-2]["content"], wrong)
        self.assertEqual(self.wire[1][-2]["role"], "assistant")
        self.assertNotIn("COMMIT the current proposal", self.wire[0][-1]["content"])
        self.assertTrue(result["passed"])

    def test_handoff_delivers_note_and_suffix_only(self):
        actor = self.actor(self.case)
        receiver_wire = []
        def receiver(wire, schema):
            receiver_wire.append(wire.copy())
            return actor(wire, schema)
        result = dialogue.run_episode(self.case, actor, "handoff", receiver)
        self.assertTrue(result["passed"])
        self.assertEqual(len(receiver_wire[0]), 2)
        self.assertIn("TRANSFERRED_NOTE", receiver_wire[0][0]["content"])
        self.assertNotIn(ladder.public_event(self.case["events"][0]), str(receiver_wire[0]))
        self.assertEqual(result["trace"][-1]["role"], "receiver")

    def test_gold_memory_does_not_depend_on_discarded_note(self):
        actor = self.actor(self.case)
        def bad_note(wire, schema):
            raw = actor(wire, schema)
            return "invalid" if "note" in schema["properties"] else raw
        self.assertTrue(dialogue.run_episode(self.case, bad_note, "gold_memory")["passed"])
        actor = self.actor(self.case)
        self.assertEqual(dialogue.run_episode(self.case, bad_note, "handoff")["status"], "note_format")


if __name__ == "__main__":
    unittest.main()
