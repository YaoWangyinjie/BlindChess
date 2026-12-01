"""Exact certificate, alternative-policy and execution checks, without a model."""
import copy
import json
import unittest

import chess

from blindchess_v2.planning import (
    branching_eligible, generate_planning, grade_execution, grade_plan,
    mating_moves, solve_mate_in_two, verify_certificate,
)


class PlanningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tasks = generate_planning()

    @staticmethod
    def submission(first, replies):
        return {"first": first, "replies": {defense: moves[0] for defense, moves in replies.items()}}

    def test_every_branch_certificate_and_execution(self):
        self.assertEqual(len(self.tasks), 18)
        self.assertEqual(len({task["initial_fen"] for task in self.tasks}), 18)
        for task in self.tasks:
            board = chess.Board(task["initial_fen"])
            self.assertTrue(board.is_valid())
            self.assertFalse(board.is_game_over(claim_draw=False))
            self.assertEqual(mating_moves(board), [])
            self.assertTrue(branching_eligible(task["solution"]))
            self.assertTrue(verify_certificate(board, task["solution"]))
            for first, replies in task["solution"].items():
                after = board.copy()
                self.assertIn(chess.Move.from_uci(first), after.legal_moves)
                after.push_uci(first)
                self.assertEqual(set(replies), {m.uci() for m in after.legal_moves})
                self.assertGreaterEqual(len(replies), 2)
                self.assertFalse(set.intersection(*(set(moves) for moves in replies.values())))
                policy = self.submission(first, replies)
                self.assertTrue(grade_plan(board, json.dumps(policy))["passed"])
                for defense, finishes in replies.items():
                    for finish in finishes:
                        actual = grade_execution(board, first, defense, {"move": finish})
                        self.assertTrue(actual["passed"])
                        leaf = after.copy()
                        leaf.push_uci(defense)
                        self.assertIn(chess.Move.from_uci(finish), leaf.legal_moves)
                        leaf.push_uci(finish)
                        self.assertTrue(leaf.is_checkmate())

    def test_missing_or_extra_defense_cannot_pass(self):
        task = max(self.tasks, key=lambda t: t["complexity"]["max_defenses"])
        first, replies = next(iter(task["solution"].items()))
        policy = self.submission(first, replies)
        removed = next(iter(policy["replies"]))
        del policy["replies"][removed]
        result = grade_plan(task["initial_fen"], policy)
        self.assertTrue(result["first_winning"])
        self.assertFalse(result["passed"])
        self.assertEqual(result["missing_defenses"], [removed])
        self.assertEqual(result["correct_defenses"], result["total_defenses"] - 1)
        policy = self.submission(first, replies)
        policy["replies"]["a1a2"] = "a2a3"
        self.assertFalse(grade_plan(task["initial_fen"], policy)["passed"])

    def test_repeating_one_continuation_fails_some_branch(self):
        for task in self.tasks:
            first, replies = next(iter(task["solution"].items()))
            one_move = next(iter(replies.values()))[0]
            policy = {"first": first, "replies": {d: one_move for d in replies}}
            result = grade_plan(task["initial_fen"], policy)
            self.assertFalse(result["passed"])
            self.assertLess(result["correct_defenses"], result["total_defenses"])

    def test_wrong_legal_continuation_fails_actual_execution(self):
        task = self.tasks[0]
        first, replies = next(iter(task["solution"].items()))
        defense, mates = next(iter(replies.items()))
        board = chess.Board(task["initial_fen"])
        board.push_uci(first)
        board.push_uci(defense)
        bad = next(m.uci() for m in board.legal_moves if m.uci() not in mates)
        result = grade_execution(task["initial_fen"], first, defense, {"move": bad})
        self.assertTrue(result["legal"])
        self.assertFalse(result["passed"])

    def test_alternative_winning_roots_and_replies_all_accepted(self):
        alternative_tasks = [t for t in self.tasks if len(t["solution"]) > 1]
        self.assertGreater(len(alternative_tasks), 0)
        for task in alternative_tasks:
            for first, replies in task["solution"].items():
                for defense, alternatives in replies.items():
                    for alternative in alternatives:
                        policy = self.submission(first, replies)
                        policy["replies"][defense] = alternative
                        self.assertTrue(grade_plan(task["initial_fen"], policy)["passed"])

    def test_certificate_tampering_and_exact_json(self):
        task = self.tasks[0]
        bad = copy.deepcopy(task["solution"])
        first, replies = next(iter(bad.items()))
        del replies[next(iter(replies))]
        self.assertFalse(verify_certificate(task["initial_fen"], bad))
        for raw in ('{"first":"a1a2","first":"b1b2","replies":{}}',
                    '{"first":true,"replies":{}}', '[]',
                    '```json\n{"first":"a1a2","replies":{}}\n```'):
            self.assertFalse(grade_plan(task["initial_fen"], raw)["format_valid"])

    def test_cache_cannot_be_mutated_and_seed_selection_is_reproducible(self):
        task = self.tasks[0]
        result = solve_mate_in_two(task["initial_fen"])
        result.clear()
        self.assertEqual(solve_mate_in_two(task["initial_fen"]), task["solution"])
        self.assertEqual(generate_planning(9, 3), generate_planning(9, 3))
        self.assertEqual(len(generate_planning(9, 3)), 3)
        with self.assertRaises(ValueError):
            generate_planning(count=19)


if __name__ == "__main__":
    unittest.main()
