"""Independent board, public reference and within-source pairing checks."""
from collections import Counter, defaultdict
from copy import deepcopy
import re
import unittest

import chess

from blindchess_v2.core import gold_answer
from .ladder import boards_at, build_cases, pending_proposals, public_event


class HistoryLadderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = build_cases()
        cls.pairs = defaultdict(list)
        for c in cls.cases:
            if c["provenance"]["comparison"] == "counterfactual":
                cls.pairs[c["pair_id"]].append(c)

    def test_streams_are_unique_and_legal_including_unplayed_variations(self):
        self.assertEqual(len({c["id"] for c in self.cases}), 40)
        self.assertEqual(len(self.pairs), 16)
        for c in self.cases:
            states = boards_at(c)
            for game, board in states.items():
                self.assertFalse(board.is_game_over(claim_draw=False))
                plies = sum(len(e["moves"]) for e in c["events"] if e["game"] == game and e["kind"] == "COMMIT")
                self.assertEqual(len(board.move_stack), plies)
            self.assertTrue(gold_answer(c, states)["legal"])

    def test_length_controls_match_full_terminal_state_and_task(self):
        grouped = defaultdict(list)
        for c in self.cases:
            if c["world"] == "length":
                grouped[c["family"]].append(c)
        self.assertEqual(len(grouped), 2)
        for rows in grouped.values():
            terminal = boards_at(rows[0])["A"].fen(en_passant="fen")
            self.assertEqual([len(c["events"]) for c in rows], [4, 8, 16, 32])
            for c in rows:
                self.assertEqual(set(c["initial_fens"]), {"A"})
                self.assertEqual(c["query"], rows[0]["query"])
                self.assertEqual(boards_at(c)["A"].fen(en_passant="fen"), terminal)
                self.assertTrue(all(e["kind"] == "COMMIT" and len(e["moves"]) == 1 for e in c["events"]))
            full = rows[-1]
            board, captures = chess.Board(), 0
            for e in full["events"]:
                m = chess.Move.from_uci(e["moves"][0])
                captures += board.is_capture(m)
                board.push(m)
            self.assertGreater(captures, 0)

    def test_worlds_same_visible_suffix_and_genuine_different_answers(self):
        for a, b in self.pairs.values():
            self.assertEqual(a["initial_fens"], b["initial_fens"])
            self.assertEqual(a["query"], b["query"])
            self.assertEqual(a["checkpoints"], b["checkpoints"])
            cut = a["checkpoints"][0]
            self.assertEqual(list(map(public_event, a["events"][cut:])),
                             list(map(public_event, b["events"][cut:])))
            self.assertNotEqual(list(map(public_event, a["events"][:cut])),
                                list(map(public_event, b["events"][:cut])))
            ab, bb = boards_at(a), boards_at(b)
            for game in ab:
                if game != a["target"]:
                    self.assertEqual(ab[game].fen(), bb[game].fen())
            self.assertNotEqual(gold_answer(a, ab), gold_answer(b, bb))
            if a["family"] != "adopt_promotion":
                self.assertEqual(ab[a["target"]].board_fen(), bb[a["target"]].board_fen())
                self.assertEqual(ab[a["target"]].turn, bb[a["target"]].turn)

    def test_difficulty_tiers_preserve_target_answer(self):
        groups = defaultdict(list)
        for c in self.cases:
            groups[c["family"], c["world"]].append(c)
        for rows in groups.values():
            counts = [len(c["events"]) for c in rows]
            self.assertEqual(counts, sorted(set(counts)))
            target_answer = gold_answer(rows[0], boards_at(rows[0]))
            for c in rows:
                self.assertEqual(gold_answer(c, boards_at(c)), target_answer)

    def test_reference_submission_does_not_expose_resolved_move(self):
        c = next(c for c in self.cases if c["domain"] == "dialogue")
        event = next(e for e in c["events"] if "public_ref" in e)
        self.assertIsNone(re.search(r"[a-h][1-8][a-h][1-8]", public_event(event)))
        mutated = deepcopy(c)
        clone = next(e for e in mutated["events"] if "public_ref" in e)
        clone["moves"] = ["e2e4"]
        self.assertEqual(public_event(event), public_event(clone))
        with self.assertRaisesRegex(ValueError, "incorrectly expanded"):
            boards_at(mutated)

    def test_proposal_state_uses_latest_binding_and_expires_at_commit(self):
        for a, b in self.pairs.values():
            if a["domain"] != "dialogue":
                continue
            cut = a["checkpoints"][0]
            for c in (a, b):
                target, events = c["target"], c["events"]
                idx, adoption = next((i, e) for i, e in enumerate(events) if e["game"] == target and "public_ref" in e)
                latest = {}
                for e in events[:cut]:
                    if e["game"] != target:
                        continue
                    if e["kind"] == "COMMIT":
                        latest.clear()
                    if "proposal_id" in e:
                        latest[e["proposal_id"]] = e["moves"]
                self.assertEqual(set(latest), {"Lime", "Pine"})
                self.assertEqual(latest[adoption["public_ref"]], adoption["moves"])
                checkpoint = pending_proposals(c, cut)
                for name, line in latest.items():
                    self.assertIn(f"Game {target}, proposal {name}: {' '.join(line)}", checkpoint)
                self.assertNotIn(f"Game {target}, proposal", pending_proposals(c, idx + 1))

    def test_hard_games_balance_target_identity_and_match_event_ownership(self):
        hard = [a for a, b in self.pairs.values() if a["level"] == 4]
        self.assertEqual(Counter(c["target"] for c in hard), Counter("ABCD"))
        for c in hard:
            self.assertGreaterEqual(len(c["events"]), 32)
            ownership = Counter(e["game"] for e in c["events"])
            self.assertEqual(set(ownership), set("ABCD"))
            self.assertEqual(len(set(ownership.values())), 1)
            self.assertEqual(c["events"][-1]["game"], "A")


if __name__ == "__main__":
    unittest.main()
