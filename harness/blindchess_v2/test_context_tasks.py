"""Independent replay, counterfactual and information-boundary checks."""
import json
import unittest
from collections import Counter

import chess

from blindchess_v2.context_tasks import generate_context, generate_cooperation


def replay(case):
    boards = {g: chess.Board(fen) for g, fen in case["initial_fens"].items()}
    versions = Counter()
    event_ids = set()
    for event in case["events"]:
        assert event["id"] not in event_ids
        event_ids.add(event["id"])
        board = boards[event["game"]]
        if event["kind"] == "COMMIT":
            for uci in event["moves"]:
                assert not board.is_game_over(claim_draw=False)
                move = chess.Move.from_uci(uci)
                assert move in board.legal_moves
                board.push(move)
                versions[event["game"]] += 1
            assert event["seq"] == versions[event["game"]]
        elif event["kind"] == "ANALYSIS":
            assert event["seq"] == versions[event["game"]]
            branch = board.copy()
            for uci in event["moves"]:
                assert not branch.is_game_over(claim_draw=False)
                move = chess.Move.from_uci(uci)
                assert move in branch.legal_moves
                branch.push(move)
        elif event["kind"] == "ADVICE":
            assert event["basis_event_id"] in event_ids
        else:
            raise AssertionError(event["kind"])
    return boards


class ContextTasksTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.context = generate_context()
        cls.cooperation = generate_cooperation()

    def test_all_events_legal_and_complexity_measured(self):
        self.assertEqual(len(self.context), 24)
        self.assertEqual(len(self.cooperation), 24)
        for case in self.context + self.cooperation:
            boards = replay(case)
            metrics = case["metadata"]["metrics"]
            self.assertIn(len(boards), (4, 8))
            self.assertGreaterEqual(metrics["committed_plies"], 202)
            self.assertGreater(metrics["analysis_events"], 0)
            self.assertGreater(metrics["advice_events"], 0)
            self.assertTrue(all(0 < checkpoint < len(case["events"])
                                for checkpoint in case["checkpoints"]))
            if case["subtype"] in {"state_updates", "interleaved", "compression"}:
                self.assertTrue(all(v >= 64 for v in metrics["plies_by_game"].values()))
                self.assertTrue(all(v >= 5 for v in metrics["captures_by_game"].values()))

    def test_counterfactual_same_public_view_opposite_answer(self):
        for case in self.cooperation:
            witness = case["metadata"]["witness"]
            current = replay(case)[case["query"]["game"]]
            other = replay(witness)[witness["query"]["game"]]
            move = chess.Move.from_uci("e1g1")
            self.assertEqual(current.board_fen(), other.board_fen())
            self.assertEqual(current.turn, other.turn)
            self.assertNotEqual(move in current.legal_moves, move in other.legal_moves)
            self.assertEqual(case["query"], witness["query"])
            self.assertEqual(case["initial_fens"], witness["initial_fens"])
            self.assertEqual(case["role_directory"], witness["role_directory"])
            public_ids = case["private_views"]["coordinator"]
            self.assertEqual(public_ids, witness["private_views"]["coordinator"])
            visible = lambda item: [e for e in item["events"] if e["id"] in public_ids]
            self.assertEqual(visible(case), visible(witness))
            available = set().union(*(set(ids) for ids in case["private_views"].values()))
            self.assertEqual(available, {e["id"] for e in case["events"]})
            self.assertFalse(set(case["metadata"]["required_event_ids"]) & set(public_ids))

    def test_interleaving_control_preserves_all_events_and_final_positions(self):
        for case in self.context:
            if case["subtype"] != "interleaved":
                continue
            event_map = {e["id"]: e for e in case["events"]}
            serial = dict(case, events=[event_map[e] for e in case["metadata"]["serial_event_ids"]])
            self.assertEqual(set(event_map), set(case["metadata"]["serial_event_ids"]))
            original_boards, serial_boards = replay(case), replay(serial)
            self.assertEqual({g: b.fen() for g, b in original_boards.items()},
                             {g: b.fen() for g, b in serial_boards.items()})

    def test_deterministic_and_no_solution_fields_in_events(self):
        # One complete deterministic regeneration checks both move generation and
        # randomized schedules, rather than assuming a seed implies reproducibility.
        again = generate_context()
        self.assertEqual(json.dumps(self.context, sort_keys=True), json.dumps(again, sort_keys=True))
        for case in self.context + self.cooperation:
            for event in case["events"]:
                self.assertFalse({"gold", "answer", "fen", "correct"} & set(event))

    def test_counterfactual_families_have_distinct_target_positions(self):
        positions = {}
        for case in self.context + self.cooperation:
            if "counterfactual_variant" not in case["metadata"]:
                continue
            target = replay(case)[case["query"]["game"]].board_fen()
            family = case["family_id"]
            if family in positions:
                self.assertEqual(target, positions[family])
            else:
                self.assertNotIn(target, positions.values())
                positions[family] = target
        self.assertEqual(len(positions), 12)

    def test_routing_requires_two_independent_private_dependencies(self):
        for case in self.cooperation:
            if case["subtype"] != "evidence_routing":
                continue
            original = replay(case)[case["query"]["game"]]
            witnesses = case["metadata"]["witnesses"]
            self.assertEqual({w["dependency"] for w in witnesses}, {"white_castling", "black_castling"})
            self.assertEqual(len({w["required_role"] for w in witnesses}), 2)
            for witness in witnesses:
                other = replay(witness)[witness["query"]["game"]]
                self.assertEqual(original.board_fen(), other.board_fen())
                self.assertEqual(original.turn, other.turn)
                self.assertNotEqual(original.castling_xfen(), other.castling_xfen())
                self.assertEqual(case["query"], witness["query"])
                self.assertEqual(case["role_directory"], witness["role_directory"])
                self.assertIn("coordinator", witness["indistinguishable_roles"])
                self.assertNotIn(witness["required_role"], witness["indistinguishable_roles"])
                for role in witness["indistinguishable_roles"]:
                    ids = case["private_views"][role]
                    visible = lambda item: [e for e in item["events"] if e["id"] in ids]
                    self.assertEqual(visible(case), visible(witness))
                side = chess.WHITE if witness["dependency"] == "white_castling" else chess.BLACK
                self.assertNotEqual(original.has_kingside_castling_rights(side),
                                    other.has_kingside_castling_rights(side))
                self.assertEqual(original.has_kingside_castling_rights(not side),
                                 other.has_kingside_castling_rights(not side))

    def test_routing_scores_complete_factorial_worlds(self):
        routing = [case for case in self.cooperation if case["subtype"] == "evidence_routing"]
        self.assertEqual(len(routing), 12)
        families = {case["family_id"] for case in routing}
        self.assertEqual(len(families), 3)
        for family in families:
            worlds = [case for case in routing if case["family_id"] == family]
            by_id = {case["id"]: case for case in worlds}
            bits = Counter()
            for case in worlds:
                board = replay(case)[case["query"]["game"]]
                state = (board.has_kingside_castling_rights(chess.WHITE),
                         board.has_kingside_castling_rights(chess.BLACK))
                bits[state] += 1
                self.assertEqual(case["metadata"]["castling_bits"],
                                 {"white_retained": state[0], "black_retained": state[1]})
                for witness in case["metadata"]["witnesses"]:
                    scored_peer = by_id[witness["case_id"]]
                    for field in ("events", "initial_fens", "query", "private_views", "role_directory"):
                        self.assertEqual(witness[field], scored_peer[field])
            self.assertEqual(bits, Counter({(False, False): 1, (False, True): 1,
                                            (True, False): 1, (True, True): 1}))


if __name__ == "__main__":
    unittest.main()
