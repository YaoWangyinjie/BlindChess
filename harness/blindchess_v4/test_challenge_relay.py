"""Private fixtures validate external challenge routing; no candidate models."""
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from blindchess_v2.core import gold_answer
from blindchess_v3 import ladder
from . import challenge_relay as relay, curriculum, dialogue
from .test_environments import scripted_player
from .test_orchestration import scripted


class ChallengeRelayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cases, _ = curriculum.load()
        cls.lookup = {c["id"]: c for c in cases}

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="challenge-relay-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source_patch = patch.object(relay, "sources", return_value=relay.sources())
        self.source_patch.start()
        self.addCleanup(self.source_patch.stop)
        self.spec = {"design": "PRIVATE_SENTINEL", "jobs": [
            {"episode": "H01", "case": "new-rebase_proposal-L1-w0", "condition": "summary", "level": 1},
            {"episode": "H02", "case": "plan-l3-queen-block", "condition": "full"},
            {"episode": "H03", "case": "new-cooperation-evidence_routing-00-lost-L2", "condition": "autonomous"},
            {"episode": "H04", "case": "new-rebase_proposal-L1-w0", "condition": "gold"}]}
        with redirect_stdout(io.StringIO()):
            relay.initialize(self.root, self.spec)

    def state(self, episode):
        return relay.state(self.root, episode)

    def step(self, episode, candidate_id=None, raw_override=None):
        current = self.state(episode)
        packet = current["pending"]
        job = next(j for j in self.spec["jobs"] if j["episode"] == episode)
        case = self.lookup[job["case"]]
        if case["domain"] == "planning":
            raw = scripted_player(case)(packet["messages"], packet["schema"])
        elif case["domain"] == "cooperation":
            raw = scripted(case)(packet["messages"], packet["schema"])
        else:
            updates = sum("pieces" in r["packet"]["schema"]["properties"] for r in current["records"])
            properties = packet["schema"]["properties"]
            if "note" in properties:
                raw = json.dumps({"note": "TRANSFER_SENTINEL\n" + dialogue.checkpoint_state(case, updates)})
            elif job["condition"] == "gold" or updates == len(case["events"]):
                raw = json.dumps(gold_answer(case, ladder.boards_at(case)))
            else:
                text = packet["messages"][-1]["content"]
                game = re.search(r"Report the CURRENT position of game (\w+)\.", text)[1]
                query = {"kind": "state", "game": game, "squares": list(properties["pieces"]["properties"]),
                         "fields": [key for key in properties if key != "pieces"]}
                raw = json.dumps(gold_answer({"query": query}, ladder.boards_at(case, updates + 1)))
        raw = raw if raw_override is None else raw_override
        with redirect_stdout(io.StringIO()) as stdout:
            relay.submit(self.root, episode, raw, candidate_id or "fixture-" + packet["context"], relay.render(packet))
        self.assertNotIn('"passed"', stdout.getvalue())
        return packet

    def finish(self, episode):
        while "pending" in self.state(episode):
            self.step(episode)
            self.assertLess(len(self.state(episode)["records"]), 200)

    def test_public_packets_withhold_spec_metadata_and_future_events(self):
        for job in self.spec["jobs"]:
            packet = self.state(job["episode"])["pending"]
            text = relay.render(packet)
            for private in (job["case"], "PRIVATE_SENTINEL", '"source_group"', '"expected"', '"level"'):
                self.assertNotIn(private, text)
        case = self.lookup[self.spec["jobs"][0]["case"]]
        self.assertNotIn(ladder.public_event(case["events"][-1]), relay.render(self.state("H01")["pending"]))
        with self.assertRaisesRegex(ValueError, "Entire frozen batch"):
            relay.report(self.root)

    def test_full_episodes_summary_branch_and_worker_isolation(self):
        for job in self.spec["jobs"]:
            self.finish(job["episode"])
            self.assertTrue(self.state(job["episode"])["result"]["passed"])
        summary_records = self.state("H01")["records"]
        resets = [r for r in summary_records[1:] if r["packet"]["fresh_context"]]
        self.assertEqual(len(resets), 1)
        self.assertIn("TRANSFER_SENTINEL", relay.render(resets[0]["packet"]))
        self.assertNotIn("explicitly supplied initial state", relay.render(resets[0]["packet"]))
        branches = [r for r in self.state("H02")["records"]
                    if "COMMIT opponent" in r["packet"]["messages"][-1]["content"]]
        self.assertEqual(len(branches), 2)
        self.assertNotEqual(branches[0]["candidate_id"], branches[1]["candidate_id"])
        for branch in branches:
            sibling = next(r for r in branches if r is not branch)
            self.assertNotIn(sibling["raw"], relay.render(branch["packet"]))
            self.assertEqual(relay.render(branch["packet"]).count("Game P COMMIT opponent"), 1)
        cooperative = self.state("H03")
        workers = [r for r in cooperative["records"] if "message" in r["packet"]["schema"]["properties"]
                   and "action" not in r["packet"]["schema"]["properties"]]
        self.assertEqual(len(workers), 2)
        self.assertEqual(len({w["candidate_id"] for w in workers}), 2)
        case = self.lookup[self.spec["jobs"][2]["case"]]
        for worker in workers:
            observed = set(re.findall(r"\be\d{5}\b", relay.render(worker["packet"])))
            self.assertTrue(any(observed <= set(ids) for role, ids in case["private_views"].items() if role != "coordinator"))
        result = relay.report(self.root)
        self.assertEqual(result["strict_passed"], 4)
        self.assertEqual(len(relay.status(self.root)), 4)

    def test_delivery_mismatch_and_context_reuse_are_rejected(self):
        packet = self.state("H01")["pending"]
        with self.assertRaisesRegex(ValueError, "Delivered prompt differs"):
            relay.submit(self.root, "H01", "{}", "candidate", relay.render(packet) + "hint")
        self.step("H01", "candidate")
        with self.assertRaisesRegex(ValueError, "Continuous context changed"):
            self.step("H01", "other-candidate")
        with self.assertRaisesRegex(ValueError, "reused across isolated"):
            self.step("H04", "candidate")
        first_context = self.state("H01")["pending"]["context"]
        while self.state("H01")["pending"]["context"] == first_context:
            self.step("H01", "candidate")
        with self.assertRaisesRegex(ValueError, "reused across isolated"):
            self.step("H01", "candidate")

    def test_invalid_routing_is_recorded_without_fixing_raw_answer(self):
        raw = '{"action":"send","recipient":"UNKNOWN","message":"hello"}'
        self.step("H03", raw_override=raw)
        current = self.state("H03")
        self.assertEqual(current["result"]["status"], "agent_protocol_error")
        self.assertFalse(current["result"]["passed"])
        self.assertEqual(current["records"][0]["raw"], raw)
        self.assertNotIn("pending", current)

    def test_frozen_spec_sources_and_raw_hashes_are_checked(self):
        with patch.object(relay, "sources", return_value={"changed": "0"}):
            with self.assertRaisesRegex(ValueError, "Frozen source"):
                relay.load(self.root)
        self.step("H04")
        path = self.root / "private/H04.json"
        data = json.loads(path.read_bytes())
        data["records"][0]["raw"] = "{}"
        relay.save(path, data)
        with self.assertRaisesRegex(ValueError, "response hash"):
            self.step("H01")
        spec_path = self.root / "input.json"
        spec_path.write_text(json.dumps(self.spec), encoding="utf-8")
        another = self.root / "second"
        with redirect_stdout(io.StringIO()):
            relay.initialize(another, spec_path)
        spec_path.write_text(json.dumps({**self.spec, "design": "changed"}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "specification file changed"):
            relay.load(another)


if __name__ == "__main__":
    unittest.main()
