"""Regressions for player isolation, terminal outcomes and explicit model choice."""
from dataclasses import replace
import json
from pathlib import Path
import re
from types import SimpleNamespace
import unittest

from . import arena, runtime, run
from .protocol import BUDGET
from .test_run import Endpoint


LINE = ["f2f3", "e7e5", "g2g4", "d8h4"]


def answer(messages, schema):
    text = "\n".join(m["content"] for m in messages)
    side = "white" if "You play white." in text else "black"
    if schema is None:
        return "PRIVATE_" + side
    fields = schema["properties"]
    if "record" in fields:
        return json.dumps({"record": "PRIVATE_" + side})
    if "review" in fields:
        return json.dumps({"review": "PRIVATE_" + side})
    commits = re.findall(r"COMMIT ([a-h][1-8][a-h][1-8])", text)
    move = LINE[len(commits)]
    result = {"move": move}
    if "name" in fields:
        result = {"name": "final_answer", "arguments": {"answer": result}}
    return json.dumps(result)


def job(white="bare", black="bare"):
    return {"id": "offline", "white": white, "black": black, "moves": []}


class ArenaTests(unittest.TestCase):
    def test_foundations_follow_native_session_and_scoring_entry(self):
        cases, _ = run.foundations.load_cases()
        for domain in ("facts", "state", "legality", "planning"):
            case = {**next(c for c in cases if c["domain"] == domain), "suite": "foundations"}
            endpoint = Endpoint(lambda m, s: json.dumps(case["expected"]))
            ledger = arena.AuditedBackend(endpoint, BUDGET, lambda m: 10)
            result = run.execute_episode(case, "gold", "bare", "bare", endpoint, ledger)
            self.assertTrue(result["passed"], result)
            self.assertEqual(ledger.calls, 1)

    def test_all_native_adapters_complete_game_and_keep_private_sessions(self):
        for agent in arena.SYSTEMS:
            with self.subTest(agent=agent):
                row = arena.play(job(agent, agent), Endpoint(answer), lambda m: 10, max_plies=4)
                self.assertEqual(row["status"], "terminal", row)
                self.assertEqual(row["result"], "0-1")
                self.assertEqual(row["reason"], "CHECKMATE")
                self.assertEqual(row["moves"], LINE)
                seats = []
                for color, other in (("white", "black"), ("black", "white")):
                    player = row["players"][color]
                    events = player["session_events"]
                    opened = {e["session_id"] for e in events if e["event"] == "open"}
                    closed = {e["session_id"] for e in events if e["event"] == "close"}
                    self.assertEqual(opened, closed)
                    seats.append(opened)
                    self.assertNotIn("PRIVATE_" + other, json.dumps(player["model_calls"]))
                    self.assertEqual(player["budget"]["calls"], len(player["model_calls"]))
                    self.assertTrue(player["budget"]["usage_complete"])
                self.assertFalse(seats[0] & seats[1])

    def test_schedule_contains_three_self_matches_and_all_six_cross_matches(self):
        agents = ["reference", "smolagents", "autogen"]
        jobs = arena.schedule([{"id": "start", "moves": []}], agents)
        self.assertEqual(len(jobs), 9)
        self.assertEqual(sum(j["kind"] == "self_play" for j in jobs), 3)
        self.assertEqual({(j["white"], j["black"]) for j in jobs}, {(a, b) for a in agents for b in agents})
        with self.assertRaises(ValueError):
            arena.schedule([{"id": "a", "moves": []}, {"id": "b", "moves": []}], agents)

    def test_format_illegality_budget_and_truncation_are_distinct(self):
        for raw, reason in (("{", "output_format"), ('{"move":"e2e5"}', "illegal_move")):
            row = arena.play(job(), Endpoint(lambda m, s: raw), lambda m: 10)
            self.assertEqual((row["status"], row["reason"], row["result"]), ("forfeit", reason, "0-1"))
        row = arena.play(job(), Endpoint(answer), lambda m: 10, max_plies=2)
        self.assertEqual(row["status"], "ply_cap")
        self.assertIsNone(row["result"])
        row = arena.play(job(), Endpoint(answer), lambda m: 10, replace(BUDGET, max_calls=1))
        self.assertEqual(row["status"], "resource_limit")
        self.assertEqual(row["completed_plies"], 2)
        self.assertIsNone(row["result"])

    def test_backend_failure_stops_without_awarding_a_win(self):
        def broken(messages, schema):
            raise OSError("offline fixture failure")
        row = arena.play(job(), Endpoint(broken), lambda m: 10)
        self.assertEqual(row["status"], "infrastructure_error")
        self.assertIsNone(row["result"])
        self.assertEqual(row["players"]["white"]["budget"]["failure"], "backend_error")

    def test_openings_validate_before_any_call_and_replay_as_public_events(self):
        with self.assertRaises(ValueError):
            arena.play({**job(), "moves": ["e2e5"]}, Endpoint(answer), lambda m: 10)
        row = arena.play({**job(), "moves": LINE[:2]}, Endpoint(answer), lambda m: 10, max_plies=2)
        self.assertEqual(row["result"], "0-1")
        self.assertEqual(row["moves"], LINE[2:])
        first = row["players"]["white"]["model_calls"][0]["messages"]
        self.assertIn("COMMIT f2f3\nCOMMIT e7e5", json.dumps(first).replace("\\n", "\n"))

    def test_model_selection_requires_explicit_choice_and_accepts_non_qwen(self):
        with self.assertRaises(ValueError):
            runtime.specification(SimpleNamespace(model=None))
        spec = runtime.specification(SimpleNamespace(model="non-qwen-test", base_url="http://127.0.0.1:9999/v1"))
        self.assertEqual(spec["model"], "non-qwen-test")
        with self.assertRaises(ValueError):
            runtime.specification(SimpleNamespace(model="model", base_url="https://example.com/v1"))
        with self.assertRaises(ValueError):
            runtime.specification(SimpleNamespace(model="model", base_url="http://127.0.0.1:9999/v1", weights=Path("x")))


if __name__ == "__main__":
    unittest.main()
