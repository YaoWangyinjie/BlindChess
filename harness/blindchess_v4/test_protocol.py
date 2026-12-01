"""Protocol regressions for ambiguity fixes and independent scoring dimensions."""
import json
import unittest

import chess

from blindchess_v3 import plans
from blindchess_v4 import protocol


class ProtocolTests(unittest.TestCase):
    def test_public_state_explicitly_covers_empty_squares_and_piece_colors(self):
        board = chess.Board()
        board.push_uci("g1f3")
        text = protocol.format_state(board)
        self.assertIn("f3=N", text)
        self.assertNotIn("g1=N", text)
        self.assertIn("every unlisted square is empty", text)
        for rules in (protocol.state_rules(), protocol.planning_rules()):
            self.assertIn("case-sensitive", rules)
            self.assertIn("every square not listed is empty", rules)
            self.assertIn("switches the side to move", rules)
            self.assertIn("All other squares are empty", rules)
            self.assertIn("Execute no code", rules)

    def test_blind_request_does_not_insert_an_oracle_side(self):
        blind = protocol.planning_request(2)
        self.assertNotIn("white pieces", blind)
        self.assertNotIn("black pieces", blind)
        self.assertIn("already been played", blind)
        self.assertIn("empty array []", blind)
        self.assertIn("exactly two fields: move and replies", blind)
        self.assertNotIn('"pattern"', blind)
        explicit = protocol.planning_request(2, "black")
        self.assertIn("You now move the black pieces", explicit)
        with self.assertRaises(ValueError):
            protocol.planning_request(0)
        with self.assertRaises(ValueError):
            protocol.planning_request(2, "red")

    def test_winning_execution_survives_wrong_conditional_table(self):
        case = next(c for c in plans.build_cases() if c["id"] == "plan-l3-queen-block")
        board = plans.target_board(case)
        board.push_uci("e6f5")
        board.push_uci("h5h4")
        before = board.fen()
        raw = json.dumps({"move": "b6f2", "replies": [{"defense": "h5h4", "response": "b6f2"}]})
        grade = protocol.final_action_grade(board, 1, raw, "b6f2")
        self.assertTrue(grade["format_valid"])
        self.assertTrue(grade["legal"])
        self.assertTrue(grade["checkmate"])
        self.assertTrue(grade["action_passed"])
        self.assertTrue(grade["matches_prior_commitment"])
        self.assertFalse(grade["policy_complete_correct"])
        self.assertFalse(grade["strict_decision_passed"])
        self.assertEqual(grade["required_defenses"], 0)
        self.assertEqual(grade["extra_defenses"], ["h5h4"])
        self.assertEqual(board.fen(), before)
        clean = protocol.final_action_grade(board, 1, '{"move":"b6f2","replies":[]}', "b6f2")
        self.assertTrue(clean["strict_decision_passed"])

    def test_invalid_action_does_not_become_a_format_or_budget_error(self):
        case = next(c for c in plans.build_cases() if c["id"] == "plan-l3-queen-block")
        board = plans.target_board(case)
        grade = protocol.final_action_grade(board, 2, '{"move":"a4a3","replies":[]}')
        self.assertTrue(grade["format_valid"])
        self.assertFalse(grade["legal"])
        self.assertIsNone(grade["required_defenses"])
        self.assertNotIn("budget_error", grade)
        malformed = protocol.final_action_grade(board, 2, '{"move":"')
        self.assertFalse(malformed["format_valid"])
        self.assertIn("format_error", malformed)

    def test_note_budget_is_explicit_and_never_silently_truncates(self):
        text = "界" * 350
        grade = protocol.inspect_note(text)
        self.assertEqual(grade["bytes"], 1050)
        self.assertFalse(grade["accepted"])
        self.assertFalse(grade["truncated"])
        self.assertFalse(grade["retry_allowed"])
        self.assertEqual(protocol.DEFAULT_NOTE_MODE, "none")
        self.assertEqual(protocol.BUDGET.output_tokens, 2048)
        self.assertIn("not its JSON wrapper", protocol.note_request(1024))


if __name__ == "__main__":
    unittest.main()
