"""Ground-truth, construction provenance, balance, and public-input checks."""
from collections import Counter
import unittest

import chess

from blindchess_v2.foundations_cases import build_cases, position_facts


class FoundationsCasesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = build_cases()

    def test_corpus_counts_and_unique_ids(self):
        self.assertEqual(Counter(c["domain"] for c in self.cases),
                         {"facts": 8, "state": 8, "legality": 8, "planning": 8})
        self.assertEqual(len({c["id"] for c in self.cases}), 32)

    def test_all_chess_provenance_replays_and_positions_are_nonterminal(self):
        for case in self.cases:
            if case["domain"] == "facts":
                continue
            p = case["provenance"]
            board = chess.Board(p["initial_fen"])
            for san, uci in zip(p["san_history"], p["uci_history"], strict=True):
                self.assertFalse(board.is_game_over(claim_draw=False), case["id"])
                move = board.parse_san(san)
                self.assertEqual(move.uci(), uci)
                self.assertIn(move, board.legal_moves)
                board.push(move)
            self.assertTrue(board.is_valid(), case["id"])
            self.assertFalse(board.is_game_over(claim_draw=False), case["id"])
            self.assertEqual(board.fen(en_passant="fen"), p["final_fen"])
            self.assertEqual(case["facts"], position_facts(board))

    def test_public_text_has_complete_state_but_no_fen_or_fixture_labels(self):
        for case in self.cases:
            public = case["facts"] + "\n" + case["question"]
            self.assertNotIn(case["id"], public)
            self.assertNotIn(case["provenance"]["family"], public)
            if case["domain"] != "facts":
                self.assertNotIn(case["provenance"]["final_fen"], public)
                self.assertIn("Every square not listed above is empty.", public)
                self.assertIn("Side to move:", public)
                self.assertIn("Remaining castling rights:", public)
                self.assertIn("En passant target square:", public)

    def test_fact_answers_require_selection_mapping_and_missing_slot_handling(self):
        active = []
        legends = set()
        for case in self.cases:
            if case["domain"] != "facts":
                continue
            p = case["provenance"]
            expected = case["expected"]
            self.assertEqual(list(expected["values"]), p["requested"])
            self.assertEqual(len(p["requested"]), 4)
            legends.add(tuple(p["legend"].items()))
            for key, code in expected["values"].items():
                self.assertEqual(code, p["legend"][p["records"][key]] if key in p["records"] else ".")
                self.assertEqual(len(code), 1)
            self.assertEqual(list(expected["values"].values()).count("."), 2)
            self.assertIs(expected["active"], p["lamp_on"])
            active.append(expected["active"])
        self.assertEqual(Counter(active), {True: 4, False: 4})
        self.assertEqual(len(legends), 8)

    def test_state_requested_squares_match_board_with_empty_and_color_balance(self):
        turns = []
        for case in self.cases:
            if case["domain"] != "state":
                continue
            board = chess.Board(case["provenance"]["final_fen"])
            pieces = case["expected"]["pieces"]
            self.assertEqual(len(pieces), 4)
            self.assertEqual(list(pieces), case["provenance"]["requested"])
            self.assertEqual(list(pieces.values()).count("."), 2)
            self.assertEqual(sum(v.isupper() for v in pieces.values()), 1)
            self.assertEqual(sum(v.islower() for v in pieces.values()), 1)
            for square, symbol in pieces.items():
                piece = board.piece_at(chess.parse_square(square))
                self.assertEqual(symbol, piece.symbol() if piece else ".")
            expected_turn = "white" if board.turn else "black"
            self.assertEqual(case["expected"]["turn"], expected_turn)
            turns.append(expected_turn)
        self.assertEqual(Counter(turns), {"white": 4, "black": 4})

    def test_legality_independent_legal_and_illegal_moves_and_order_balanced(self):
        first_values = []
        turns = []
        for case in self.cases:
            if case["domain"] != "legality":
                continue
            board = chess.Board(case["provenance"]["final_fen"])
            turns.append(board.turn)
            labels = case["expected"]["legal"]
            self.assertEqual(Counter(labels.values()), {True: 1, False: 1})
            self.assertEqual(list(labels), case["provenance"]["candidates"])
            first_values.append(next(iter(labels.values())))
            for uci, label in labels.items():
                self.assertIs(label, board.is_legal(chess.Move.from_uci(uci)))
            self.assertIn("independently", case["question"])
        self.assertEqual(Counter(first_values), {True: 4, False: 4})
        self.assertEqual(Counter(turns), {chess.WHITE: 4, chess.BLACK: 4})

    def test_planning_all_legal_mating_moves_are_accepted_both_sides(self):
        turns = []
        for case in self.cases:
            if case["domain"] != "planning":
                continue
            board = chess.Board(case["provenance"]["final_fen"])
            turns.append(board.turn)
            all_mates = []
            # Independently make/unmake every legal move, not a single cached PV.
            for move in list(board.legal_moves):
                board.push(move)
                if board.is_checkmate():
                    all_mates.append(move.uci())
                board.pop()
            self.assertTrue(all_mates)
            self.assertEqual(case["accepted_moves"], sorted(all_mates))
            self.assertIn(case["expected"]["move"], all_mates)
        self.assertEqual(Counter(turns), {chess.WHITE: 4, chess.BLACK: 4})
        promotion = next(c for c in self.cases if c["provenance"]["family"] == "promotion_mate")
        self.assertEqual(promotion["accepted_moves"], ["a2a1q", "a2a1r"])


if __name__ == "__main__":
    unittest.main()
