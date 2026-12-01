"""Submission constraints must be total over public syntax and independent of truth."""
from copy import deepcopy
import io
import json
import re
import unittest
from unittest.mock import Mock

import chess
from blindchess_v2.foundations import load_cases
from .calibrate import request
from .contract import BOOL, MOVE, PIECE, SchemaEndpoint, object_schema


class ContractTests(unittest.TestCase):
    def test_move_domain_covers_all_source_destination_pairs(self):
        pattern = re.compile(MOVE["pattern"])
        for src in chess.SQUARE_NAMES:
            for dst in chess.SQUARE_NAMES:
                for promotion in ("", "q", "r", "n", "b"):
                    self.assertEqual(bool(pattern.fullmatch(src + dst + promotion)), src != dst)
        for invalid in ("Nf3", "e4xd5", "e2e4z", "e1e1", "e2e4\n"):
            self.assertIsNone(pattern.fullmatch(invalid))

    def test_requests_independent_of_private_fields(self):
        cases, _ = load_cases()
        for case in cases:
            scrubbed = {k: case[k] for k in ("facts", "question", "domain", "public_codes") if k in case}
            self.assertEqual(request(case), request(scrubbed))
            schema = request(scrubbed)[1]
            self.assertFalse(schema["additionalProperties"])
            if case["domain"] == "state":
                for field in schema["properties"]["pieces"]["properties"].values():
                    self.assertEqual(set(field["enum"]), set("KQRBNPkqrbnp."))
            if case["domain"] == "legality":
                self.assertTrue(all(v == BOOL for v in schema["properties"]["legal"]["properties"].values()))

    def test_nested_ledger_schema_scope_preserves_text_prompt(self):
        ep = SchemaEndpoint("http://127.0.0.1:8000/v1", "test")
        seen = []
        def open_request(req, timeout):
            seen.append(json.loads(req.data))
            return io.BytesIO(json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]}).encode())
        ep.opener = Mock(open=open_request)
        public = object_schema({"piece": PIECE})
        messages = [{"role": "user", "content": "submit"}]
        with ep.use_schema(public):
            ep.call_with_limit(messages, 50)
            with ep.use_schema(None):
                ep.call_with_limit(messages, 50)
            ep.call_with_limit(messages, 50)
        ep.call_with_limit(messages, 50)
        control = deepcopy(seen[0])
        spec = control.pop("response_format")
        self.assertEqual(spec["json_schema"]["schema"], public)
        self.assertEqual([seen[0], control, seen[0], control], seen)
        self.assertNotIn("tools", control)


if __name__ == "__main__":
    unittest.main()
