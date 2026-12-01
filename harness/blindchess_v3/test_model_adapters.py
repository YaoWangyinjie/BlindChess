"""Exercise the v3 submission contract through each installed adapter."""
from contextlib import contextmanager
import json
import unittest

from blindchess_v2.budget import AuditedBackend
from .contract import MOVE, object_schema
from .run import BUDGET, model_callback


class ScriptedBackend:
    @contextmanager
    def use_schema(self, schema):
        self.schema = schema
        yield

    def call_with_limit(self, messages, cap):
        if self.schema is None:
            answer = "Check the question again."
        elif "name" in self.schema["properties"]:
            answer = json.dumps({"name": "final_answer", "arguments": {"answer": {"move": "a1a2"}}})
        else:
            answer = json.dumps({"move": "a1a2"})
        return answer, {"prompt_tokens": 10, "completion_tokens": 10}, "stop"


class AdapterTests(unittest.TestCase):
    def test_submission_contract_and_charged_intermediate_calls(self):
        schema = object_schema({"move": MOVE})
        for adapter, roles in (("bare", ["submit"]), ("reference", ["review", "submit"]),
                               ("smolagents", ["toolcalling-player"]), ("autogen", ["analyst", "captain"])):
            with self.subTest(adapter=adapter):
                backend, calls = ScriptedBackend(), []
                ledger = AuditedBackend(backend, BUDGET, lambda messages: 10)
                ask = model_callback(adapter, backend, ledger, calls, "receiver")
                raw = ask([{"role": "system", "content": "Use text only."},
                           {"role": "user", "content": "Submit a JSON move field."}], schema)
                self.assertEqual(json.loads(raw), {"move": "a1a2"})
                self.assertEqual([c["role"] for c in calls], roles)
                self.assertEqual(ledger.calls, len(roles))
                self.assertTrue(all(c["actor"] == "receiver" for c in calls))
                if adapter == "smolagents":
                    envelope = calls[-1]["schema"]["properties"]
                    self.assertEqual(envelope["arguments"]["properties"]["answer"], schema)
                else:
                    self.assertEqual(calls[-1]["schema"], schema)
