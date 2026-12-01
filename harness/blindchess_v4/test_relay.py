"""Offline checks for public-only relay delivery and clean-context boundaries.

The oracle fixture has private judge access solely to verify transport. It is
never a candidate baseline and these tests make no model calls.
"""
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
from blindchess_v3.run import DATA, load_suite
from blindchess_v4 import dialogue, relay
from blindchess_v4.test_environments import scripted_player


class RelayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cases, _ = load_suite(DATA)
        cls.lookup = {case["id"]: case for case in cases}

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="blindchess-relay-test-")
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        # This test suite may run beside a controller editing unrelated files.
        # Keep its source snapshot stable except in the explicit change test.
        self.source_patch = patch.object(relay, "sources", return_value=relay.sources())
        self.source_patch.start()
        self.addCleanup(self.source_patch.stop)
        with redirect_stdout(io.StringIO()):
            relay.initialize(self.directory)

    def state(self, episode):
        return json.loads(relay.state_path(self.directory, episode).read_bytes())

    def answer(self, case, packet, records):
        if case["domain"] == "planning":
            return scripted_player(case)(packet["messages"], packet["schema"])
        properties = packet["schema"]["properties"]
        updates = sum("pieces" in record["packet"]["schema"]["properties"]
                      for record in records)
        if "note" in properties:
            return json.dumps({"note": "TRANSFER_SENTINEL\n" + dialogue.checkpoint_state(case, updates)})
        if updates == len(case["events"]):
            return json.dumps(gold_answer(case, ladder.boards_at(case)))
        last = packet["messages"][-1]["content"]
        game = re.search(r"Report the CURRENT position of game (\w+)\.", last)[1]
        query = {"kind": "state", "game": game,
                 "squares": list(properties["pieces"]["properties"]),
                 "fields": [key for key in properties if key != "pieces"]}
        return json.dumps(gold_answer({"query": query}, ladder.boards_at(case, updates + 1)))

    def step(self, episode, candidate_id=None):
        state = self.state(episode)
        packet = state["pending"]
        job = next(job for job in relay.JOBS if job[0] == episode)
        raw = self.answer(self.lookup[job[1]], packet, state["records"])
        instance = candidate_id or "scripted-" + packet["context"]
        output = io.StringIO()
        with redirect_stdout(output):
            relay.submit(self.directory, episode, raw, instance)
        return packet, raw, output.getvalue()

    def finish(self, episode):
        outputs = []
        while "pending" in self.state(episode):
            outputs.append(self.step(episode))
            self.assertLess(len(outputs), 100)
        return outputs

    def test_first_packets_have_only_public_fields_and_no_future_or_metadata(self):
        expected_keys = {"episode", "request", "context", "fresh_context", "messages", "delta", "schema"}
        for episode, case_id, _ in relay.JOBS:
            packet = self.state(episode)["pending"]
            self.assertEqual(set(packet), expected_keys)
            text = json.dumps(packet, ensure_ascii=False)
            self.assertNotIn(case_id, text)
            for key in ('"pair_id"', '"world"', '"provenance"', '"expected"', '"correct_fields"', '"source_hashes"'):
                self.assertNotIn(key, text)
            self.assertTrue(packet["fresh_context"])
            self.assertEqual(packet["delta"], packet["messages"])
            if self.lookup[case_id]["domain"] != "planning":
                future = ladder.public_event(self.lookup[case_id]["events"][-1])
                self.assertNotIn(future, relay.render(packet))

        case = deepcopy(self.lookup["adopt_king_line-L2-w0"])
        case["private_hint"] = "SECRET_METADATA_SENTINEL"
        case["expected"] = {"SECRET_EXPECTED_SENTINEL": True}
        case["events"][-1]["text"] = "FUTURE_EVENT_SENTINEL"
        public = relay.advance(case, "summary", "TEST", [])["pending"]
        self.assertNotIn("SENTINEL", relay.render(public))
        event = {"game": "A", "kind": "COMMIT", "public_ref": "Lime",
                 "moves": ["SECRET_EXPANSION_SENTINEL"]}
        self.assertNotIn("SECRET_EXPANSION_SENTINEL", ladder.public_event(event))

    def test_continuous_context_delivers_only_new_messages(self):
        first, raw, _ = self.step("P01")
        second = self.state("P01")["pending"]
        self.assertFalse(second["fresh_context"])
        self.assertEqual(first["context"], second["context"])
        prefix = first["messages"] + [{"role": "assistant", "content": raw}]
        self.assertEqual(second["messages"][:len(prefix)], prefix)
        self.assertEqual(second["delta"], second["messages"][len(prefix):])
        self.assertEqual(len(second["delta"]), 1)
        rendered = relay.render(second)
        self.assertNotIn("explicitly supplied initial state", rendered)
        self.assertNotIn(raw, rendered)

    def test_candidate_instance_cannot_cross_episode_or_reset(self):
        self.step("P01", "same-instance")
        with self.assertRaisesRegex(ValueError, "reused across isolated contexts"):
            self.step("P02", "same-instance")
        # A continuous context also cannot silently switch to another instance.
        with self.assertRaisesRegex(ValueError, "Continuous context changed"):
            self.step("P01", "other-instance")
        self.step("P01", "same-instance")

        previous_context = self.state("P03")["pending"]["context"]
        while self.state("P03")["pending"]["context"] == previous_context:
            self.step("P03", "before-reset")
        after = self.state("P03")["pending"]
        self.assertTrue(after["fresh_context"])
        self.assertIn("TRANSFER_SENTINEL", relay.render(after))
        self.assertNotIn("explicitly supplied initial state", relay.render(after))
        with self.assertRaisesRegex(ValueError, "reused across isolated contexts"):
            self.step("P03", "before-reset")
        self.step("P03", "after-reset")

    def test_public_ref_commit_does_not_restate_private_move_expansion(self):
        episode = "P03"
        case = self.lookup["adopt_king_line-L2-w0"]
        target = next(event for event in case["events"] if "public_ref" in event)
        expected_event = ladder.public_event(target)
        while True:
            state = self.state(episode)
            packet = state["pending"]
            last = packet["messages"][-1]["content"]
            if expected_event in last:
                self.assertNotIn(" ".join(target["moves"]), last)
                self.assertNotIn("public_ref", last)
                break
            self.step(episode)

    def test_all_five_accept_correct_responses_and_keep_forks_isolated(self):
        for episode, _, _ in relay.JOBS:
            outputs = self.finish(episode)
            result = self.state(episode)["result"]
            self.assertTrue(result["passed"], result)
            for packet, _, published in outputs:
                self.assertNotIn('"passed"', published)
                self.assertNotIn('"expected"', published)
                self.assertNotIn('"correct_fields"', relay.render(packet))

        state = self.state("P05")
        branches = [record for record in state["records"]
                    if "COMMIT opponent" in record["packet"]["messages"][-1]["content"]]
        self.assertEqual(len(branches), 2)
        self.assertNotEqual(branches[0]["candidate_id"], branches[1]["candidate_id"])
        for branch in branches:
            self.assertTrue(branch["packet"]["fresh_context"])
            content = "\n".join(message["content"] for message in branch["packet"]["messages"])
            self.assertEqual(content.count("Game P COMMIT opponent"), 1)
            sibling = next(record for record in branches if record is not branch)
            # The root commitment table may contain both defenses, but the
            # sibling's actual event and generated response must never appear.
            self.assertNotIn(sibling["packet"]["messages"][-1]["content"], content)
            self.assertNotIn(sibling["raw"], content)
        with redirect_stdout(io.StringIO()):
            relay.report(self.directory)
        summary = json.loads((self.directory / "private" / "summary.json").read_bytes())
        self.assertEqual(summary["strict_passed"], 5)
        self.assertEqual(summary["candidate_contexts"], 9)

    def test_report_withholds_scores_until_batch_complete(self):
        with self.assertRaisesRegex(ValueError, "All five episodes"):
            relay.report(self.directory)
        self.finish("P01")
        with self.assertRaisesRegex(ValueError, "All five episodes"):
            relay.report(self.directory)
        self.assertFalse((self.directory / "private" / "results.json").exists())

    def test_frozen_sources_and_journal_requests_reject_changes(self):
        with patch.object(relay, "sources", return_value={"changed.py": "0"}):
            with self.assertRaisesRegex(ValueError, "Frozen source or dataset differs"):
                relay.load(self.directory)
        first, _, _ = self.step("P01")
        records = self.state("P01")["records"]
        records[0]["packet"]["messages"][-1]["content"] += "altered"
        with self.assertRaisesRegex(ValueError, "Saved response no longer matches"):
            relay.advance(self.lookup["rook_return-L1-w0"], "stream", "P01", records)
        self.assertTrue(first["fresh_context"])


if __name__ == "__main__":
    unittest.main()
