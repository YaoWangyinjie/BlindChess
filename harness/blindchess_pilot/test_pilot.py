"""Network-free referee, information-boundary and real framework integration checks."""
import json
import unittest

from blindchess_pilot.agents import decide
from blindchess_pilot.harness import episode, match
from blindchess_pilot.judge import grade_plan, grade_refutation, grade_state
from blindchess_pilot.model import Calls, msg
from blindchess_pilot.tasks import boards_after, cases


ITEMS = {item.name: item for item in cases()}


def position(case):
    return boards_after(case.before + case.after)["A"]


def scripted(*answers):
    remaining = iter(answers)
    def reply(_messages):
        value = next(remaining)
        return value if isinstance(value,str) else json.dumps(value), {}, "stop"
    return reply


class PilotTest(unittest.TestCase):
    def test_history_pairs(self):
        for family, key, first in [("castle","e1g1",False),("ep","e5d6",True)]:
            a,b = (ITEMS[family+"-"+v] for v in "ab")
            self.assertEqual(position(a).board_fen(), position(b).board_fen())
            self.assertEqual(position(a).turn, position(b).turn)
            for item,truth in [(a,first),(b,not first)]:
                check = lambda text: grade_state(position(item), item.probe, text)["passed"]
                self.assertTrue(check(json.dumps({key:truth})))
                self.assertFalse(check(json.dumps({key:int(truth)})))
                self.assertFalse(check(json.dumps({key:truth, "other":True})))

    def test_branches_boards_and_stale_advice(self):
        for name, answer in [
            ("branch-a", dict(b5="B",c4=".",g8="n",d2="P")),
            ("branch-b", dict(b5=".",c4="B",g8=".",d2=".")),
            ("interleaved", dict(e5="P",d4=".",g1="N")),
            ("stale", dict(e5d6=False,f1b5=True)),
        ]:
            item = ITEMS[name]
            self.assertTrue(grade_state(position(item),item.probe,json.dumps(answer))["passed"])

    def test_planning_and_execution(self):
        plan = {"first":"c4f7","replies":{"e8e7":"c3d5"}}
        case = ITEMS["mate"]
        good = episode(case, "bare", scripted({}, plan, {"move":"c3d5"}))
        self.assertTrue(good["passed"])
        self.assertTrue(good["executed_mate"])
        bad = episode(case, "bare", scripted({}, plan, {"move":"a1a8"}))
        self.assertTrue(bad["plan"]["passed"])
        self.assertFalse(bad["passed"])
        self.assertFalse(grade_plan(position(case), '{"first":"c4f7","replies":{}}')[0]["passed"])
        self.assertTrue(grade_refutation(position(ITEMS["replan"]), '{"defense":"e8f7"}')["passed"])
        self.assertFalse(grade_plan(position(ITEMS["replan"]),json.dumps(plan))[0]["passed"])

    def test_handoff_discards_original_and_advice(self):
        case = ITEMS["branch-a"]
        backend = scripted("private review", "old answer", "private memo draft", "my note " + "x"*300,
                           dict(b5="B",c4=".",g8="n",d2="P"))
        r = episode(case,"bare",backend,"handoff","reference")
        self.assertTrue(r["passed"])
        self.assertTrue(r["note_truncated"])
        receiver = str(r["turns"][-1]["calls"][0]["messages"])
        for secret in ("private review","old answer","Bc4 Nf6 d3","e4 e5","private memo draft","x"*256):
            self.assertNotIn(secret, receiver)
        self.assertIn("my note", receiver)
        self.assertIn("Bb5", receiver)
        self.assertNotIn(position(case).fen(), receiver)

    def test_external_frameworks(self):
        history = [msg("user","Return one move in JSON.")]
        calls = Calls(scripted({"name":"final_answer","arguments":{"answer":{"move":"e2e4"}}}))
        self.assertEqual(json.loads(decide("smolagents",history,calls)), {"move":"e2e4"})
        self.assertEqual(len(calls.log), 1)
        calls = Calls(scripted("private analysis", {"move":"e2e4"}))
        self.assertEqual(json.loads(decide("autogen",history,calls)), {"move":"e2e4"})
        self.assertEqual([c["role"] for c in calls.log], ["analyst","captain"])
        self.assertIn("private analysis", str(calls.log[-1]["messages"]))

    def test_self_and_cross_play(self):
        moves = ["f2f3","e7e5","g2g4","d8h4"]
        game = match("bare","bare",scripted(*[{"move":m} for m in moves]), 4)
        self.assertEqual((game["status"],game["result"],game["moves"]), ("terminal","0-1",moves))
        cap = match("reference","bare",scripted("private white plan", {"move":"e2e4"},{"move":"e7e5"}),2)
        self.assertEqual(cap["status"],"ply_cap")
        self.assertNotIn("private white plan", str(cap["turns"][1]["calls"]))
        illegal = match("bare","bare",scripted({"move":"e2e5"}),4)
        self.assertEqual((illegal["status"],illegal["loser"]),("forfeit","white"))


if __name__ == "__main__":
    unittest.main()
