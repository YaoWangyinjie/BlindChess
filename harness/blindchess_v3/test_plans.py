import json
import re
import unittest

from blindchess_v2.planning import solve_mate_in_two
from blindchess_v3 import plans


def scripted_player(case, edit=None):
    """Fixture with access to private chess truth, used only in offline tests."""
    def ask(messages, schema):
        prompt = messages[-1]["content"]
        if schema == plans.ACK_SCHEMA:
            return '{"ack": true}'
        board = plans.target_board(case)
        for message in messages:
            text = message["content"]
            if "A previous player left this note:\nFEN " in text:
                fen = text.split("A previous player left this note:\nFEN ", 1)[1].splitlines()[0]
                board.set_fen(fen)
            if message["role"] == "assistant":
                record = json.loads(text)
                if "move" in record:
                    board.push_uci(record["move"])
            elif message["role"] == "user":
                provided = re.search(r"Game P COMMIT provided ([a-h][1-8][a-h][1-8][qrbn]?)\.", text)
                if provided:
                    board.push_uci(provided[1])
                match = re.search(r"Game P COMMIT opponent ([a-h][1-8][a-h][1-8][qrbn]?)\.", text)
                if match:
                    board.push_uci(match[1])
        if schema == plans.NOTE_SCHEMA:
            return json.dumps({"note": "FEN " + board.fen()})
        remaining = int(re.search(r"in at most (\d) of your moves", prompt)[1])
        roots = plans.winning(board.fen(), remaining)
        move = roots[0]
        replies = [{"defense": d, "response": wins[0]}
                   for d, wins in plans.responses(board, move, remaining).items()]
        decision = {"move": move, "replies": replies}
        return json.dumps(edit(board, remaining, decision) if edit else decision)
    return ask


class PlanningLadderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = plans.build_cases()

    def test_depth_and_defense_proofs(self):
        audits = [plans.audit_case(case) for case in self.cases]
        self.assertEqual(sum(a["exact_mate_in"] == 3 for a in audits), 3)
        self.assertEqual(max(a["max_calls"] for a in audits), 17)
        for a in audits:
            if a["level"] in (3, 4):
                self.assertTrue(a["disjoint_response_requirement"])

    def test_all_hard_roots_match_independent_two_step_solver(self):
        for c in (c for c in self.cases if c["level"] == 4):
            board = plans.target_board(c)
            self.assertFalse(solve_mate_in_two(board))
            roots = set()
            for m in list(board.legal_moves):
                after = board.copy()
                after.push(m)
                if after.is_game_over(claim_draw=False):
                    continue
                allowed = True
                for defense in list(after.legal_moves):
                    after.push(defense)
                    allowed = bool(solve_mate_in_two(after))
                    after.pop()
                    if not allowed:
                        break
                if allowed:
                    roots.add(m.uci())
            self.assertEqual(roots, set(plans.winning(board.fen(), 3)), c["id"])

    def test_all_branches_fork_and_complete_for_all_conditions(self):
        for case in self.cases:
            for condition in plans.CONDITIONS:
                with self.subTest(case=case["id"], condition=condition):
                    actor = scripted_player(case)
                    result = plans.run_episode(case, actor, condition, receiver=scripted_player(case))
                    if condition == "given_plan" and case["mate_in"] == 1:
                        self.assertEqual(result["status"], "diagnostic_not_applicable")
                        self.assertEqual(result["calls"], 0)
                        self.assertFalse(result["passed"])
                        continue
                    self.assertTrue(result["passed"], result.get("protocol_error"))
                    self.assertLessEqual(result["calls"], plans.audit_case(case)["max_calls"])
                    paths = [tuple(row["path"]) for row in result["decisions"]]
                    self.assertEqual(len(set(paths)), len(paths))
                    for row, trace in zip(result["decisions"], (t for t in result["trace"] if t["phase"] == "decision")):
                        board = plans.target_board(case)
                        for uci in row["path"]:
                            board.push_uci(uci)
                        board.push_uci(row["move"])
                        children = {p[-1] for p in paths if len(p) == len(row["path"]) + 2
                                    and p[:-2] == tuple(row["path"])}
                        self.assertEqual(children, {m.uci() for m in board.legal_moves})
                        hist = [m["content"] for m in trace["messages"]]
                        own_defenses = re.findall(r"Game P COMMIT opponent (\w+)\.", "\n".join(hist))
                        self.assertEqual(own_defenses, row["path"][1::2])
                        self.assertEqual("Verified current P position:" in hist[-1], condition == "gold")
                        if row["path"] and condition in ("summary", "handoff"):
                            self.assertFalse(any("initial position before the next official event" in s for s in hist))
                            self.assertTrue(any("A previous player left this note" in s for s in hist))
                    self.assertTrue(all(t["messages"][-1]["role"] == "user" for t in result["trace"]))

    def test_given_plan_forces_live_defenses_without_crediting_supplied_root(self):
        case = self.cases[5]
        supplied = plans.winning(plans.target_board(case).fen(), case["mate_in"])[0]
        received = []
        actor = scripted_player(case)
        def record(messages, schema):
            received.append((messages, schema))
            return actor(messages, schema)
        result = plans.run_episode(case, record, "given_plan")
        self.assertTrue(result["passed"])
        self.assertIsNone(result["first_winning"])
        self.assertEqual(result["provided_plan"]["move"], supplied)
        self.assertEqual(result["provided_plan"]["source"], "referee")
        self.assertTrue(all(d["path"] and d["source"] == "agent" for d in result["decisions"]))
        supplied_moves = [d for d in result["decisions"] if not d["path"]]
        self.assertEqual(supplied_moves, [])
        plan_message = received[0][0][-1]
        self.assertEqual(plan_message["role"], "user")
        self.assertIn("DIAGNOSTIC given_plan", plan_message["content"])
        self.assertIn("Verified current P position after", plan_message["content"])
        self.assertEqual(len(result["decisions"]), len(result["provided_plan"]["replies"]))
        self.assertTrue(all(d["matches_prior_commitment"] for d in result["decisions"]))

    def test_given_plan_still_scores_wrong_continuations(self):
        case = self.cases[5]
        def wrong(board, remaining, decision):
            decision["move"] = "h8h7"
            return decision
        result = plans.run_episode(case, scripted_player(case, wrong), "given_plan")
        self.assertIsNone(result["first_winning"])
        self.assertFalse(result["passed"])
        self.assertFalse(result["execution_passed"])
        self.assertEqual(len(result["decisions"]), len(result["provided_plan"]["replies"]))
        self.assertTrue(all(d["format_valid"] and not d["legal"] for d in result["decisions"]))

    def test_missing_policy_does_not_hide_successful_actual_execution(self):
        case = self.cases[4]
        def forget(board, remaining, decision):
            if remaining == 2:
                decision["replies"].pop()
            return decision
        result = plans.run_episode(case, scripted_player(case, forget))
        self.assertTrue(result["execution_passed"])
        self.assertFalse(result["commitment_passed"])
        self.assertFalse(result["commitments_honored"])
        self.assertFalse(result["passed"])

    def test_alternative_winning_reply_counts_as_execution_but_breaks_promise(self):
        case = self.cases[-1]
        def promise_other(board, remaining, decision):
            if remaining == 3:
                options = plans.responses(board, decision["move"], remaining)
                for row in decision["replies"]:
                    row["response"] = options[row["defense"]][-1]
            return decision
        r = plans.run_episode(case, scripted_player(case, promise_other), "compact")
        self.assertTrue(r["commitment_passed"])
        self.assertTrue(r["execution_passed"])
        self.assertFalse(r["commitments_honored"])

    def test_illegal_commit_and_duplicate_defense(self):
        case = self.cases[-1]
        def bad_move(board, remaining, decision):
            decision["move"] = "h8h7"
            return decision
        result = plans.run_episode(case, scripted_player(case, bad_move))
        self.assertEqual(len(result["decisions"]), 1)
        self.assertTrue(result["decisions"][0]["format_valid"])
        self.assertFalse(result["decisions"][0]["legal"])
        def duplicate(board, remaining, decision):
            decision["replies"].append(decision["replies"][0])
            return decision
        result = plans.run_episode(case, scripted_player(case, duplicate))
        self.assertFalse(result["decisions"][0]["format_valid"])

    def test_oversized_note_not_delivered(self):
        result = plans.run_episode(self.cases[-1], lambda *args: json.dumps({"note": "界" * 350}))
        self.assertFalse(result["passed"])
        self.assertEqual(result["protocol_error"], "note_byte_budget")
        self.assertEqual(result["calls"], 1)


if __name__ == "__main__":
    unittest.main()
