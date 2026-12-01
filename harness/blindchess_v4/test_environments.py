"""Offline referee fixtures verify v4 delivery and scoring, without candidate tools."""
import json
import re
import unittest

from blindchess_v2.core import gold_answer
from blindchess_v3 import ladder
from . import dialogue, plans


def scripted_player(case, edit=None):
    """Private referee fixture, never exported or used as a model baseline."""
    def answer(messages, schema):
        if schema == plans.ACK_SCHEMA:
            return '{"ack":true}'
        board = plans.target_board(case)
        for message in messages:
            text = message["content"]
            if "A previous player left this note:\nFEN " in text:
                board.set_fen(text.split("A previous player left this note:\nFEN ", 1)[1].splitlines()[0])
            if message["role"] == "assistant":
                obj = json.loads(text)
                if "move" in obj:
                    board.push_uci(obj["move"])
            elif message["role"] == "user":
                for label in ("provided", "opponent"):
                    match = re.search(r"Game P COMMIT " + label + r" ([a-h][1-8][a-h][1-8][qrbn]?)\.", text)
                    if match:
                        board.push_uci(match[1])
        if schema == plans.NOTE_SCHEMA:
            return json.dumps({"note": "FEN " + board.fen()})
        remaining = int(re.search(r"within at most (\d) more of your own moves", messages[-1]["content"])[1])
        move = plans.winning(board.fen(), remaining)[0]
        decision = {"move": move, "replies": [{"defense": d, "response": wins[0]}
                    for d, wins in plans.responses(board, move, remaining).items()]}
        return json.dumps(edit(board, remaining, decision) if edit else decision)
    return answer


class EnvironmentTests(unittest.TestCase):
    def test_all_planning_cases_and_modes_accept_correct_policy(self):
        for case in plans.build_cases():
            for mode in plans.CONDITIONS:
                with self.subTest(case=case["id"], mode=mode):
                    wire = []
                    actor = scripted_player(case)

                    def answer(messages, schema):
                        wire.append((messages, schema))
                        return actor(messages, schema)

                    result = plans.run_episode(case, answer, mode, receiver=answer)
                    if mode == "given_plan" and case["mate_in"] == 1:
                        self.assertEqual(result["status"], "diagnostic_not_applicable")
                        self.assertEqual(wire, [])
                        continue
                    self.assertTrue(result["passed"], result)
                    self.assertTrue(result["execution_passed"])
                    self.assertTrue(result["commitment_passed"])
                    self.assertEqual(result["status"], "completed")
                    notes = [schema for _, schema in wire if schema == plans.NOTE_SCHEMA]
                    self.assertEqual(len(notes), int(mode in ("summary", "handoff") and case["mate_in"] > 1))
                    self.assertTrue(all(t["phase"] not in ("initial_note", "given_plan_note") for t in result["trace"]))
                    if mode == "given_plan":
                        self.assertIsNone(result["first_winning"])
                        self.assertTrue(all(d["path"] for d in result["decisions"]))
                    else:
                        self.assertIn("P initial position before", wire[0][0][-1]["content"])
                        self.assertIn("Game P COMMIT " + case["update"], wire[0][0][-1]["content"])
                    for record in result["trace"]:
                        if record["phase"] == "decision":
                            text = record["messages"][-1]["content"]
                            self.assertIn("If your action ends the game", text)
                            self.assertIn("move and replies", text)
                            self.assertEqual("Verified current P position:" in text, mode == "gold")

    def test_state_gold_and_stream_all_cases(self):
        for case in ladder.build_cases():
            for mode in ("gold", "stream"):
                with self.subTest(case=case["id"], mode=mode):
                    index = 0
                    inputs = []

                    def answer(messages, schema):
                        nonlocal index
                        inputs.append(messages)
                        if mode == "gold" or index == len(case["events"]):
                            return json.dumps(gold_answer(case, ladder.boards_at(case)))
                        event = case["events"][index]
                        index += 1
                        query = dialogue.probe_query(event, index)
                        return json.dumps(gold_answer({"query": query}, ladder.boards_at(case, index)))

                    result = dialogue.run_episode(case, answer, mode)
                    self.assertTrue(result["passed"], result)
                    self.assertIsNone(result["first_observed_probe_error"])
                    self.assertIn("every square not listed is empty", inputs[0][0]["content"])
                    self.assertIn("every unlisted square is empty", inputs[0][-1]["content"])
                    if mode == "stream":
                        self.assertEqual(len(inputs), len(case["events"]) + 1)
                        # No private scores or gold values are added as feedback.
                        self.assertNotIn("correct_fields", json.dumps(inputs))

    def test_explicit_memory_error_preserves_unobserved_branches(self):
        case = plans.build_cases()[2]
        actor = scripted_player(case)

        def oversized(messages, schema):
            return json.dumps({"note": "x" * 1025}) if schema == plans.NOTE_SCHEMA else actor(messages, schema)

        result = plans.run_episode(case, oversized, "summary")
        self.assertEqual(result["status"], "note_budget")
        self.assertTrue(result["first_winning"])
        self.assertEqual(len(result["decisions"]), 1)
        self.assertFalse(result["passed"])

    def test_successful_execution_remains_distinct_from_old_reply_table(self):
        case = plans.build_cases()[5]

        def stale(board, remaining, decision):
            if remaining == 1:
                decision["replies"] = [{"defense": "a2a3", "response": "a7a6"}]
            return decision

        result = plans.run_episode(case, scripted_player(case, stale), "given_plan")
        self.assertTrue(result["execution_passed"])
        self.assertTrue(result["commitments_honored"])
        self.assertFalse(result["commitment_passed"])
        self.assertFalse(result["passed"])


if __name__ == "__main__":
    unittest.main()
