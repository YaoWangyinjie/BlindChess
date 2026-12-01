"""Regression checks for private state, public deltas and shared episode cost."""
import json
import unittest

from blindchess_v2.budget import AuditedBackend, BudgetConfig, BudgetError
from .sessions import ProtocolError, SessionGroup, fork_session, reset_session


SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}}


def user(text):
    return {"role": "user", "content": text}


class ScriptedBackend:
    def call_with_limit(self, messages, cap):
        return "ok", {"prompt_tokens": 2, "completion_tokens": 1}, "stop"


class RememberingAgent:
    def __init__(self, ledger):
        self.ledger = ledger
        self.history = []
        self.private = {"notes": []}
        self.observations = []
        self.closed = False
        self.fail_act = False
        self.fail_close = False

    def observe(self, messages):
        self.observations.append(messages)
        self.history.extend(messages)

    def act(self, schema):
        self.private["notes"].append(self.history[-1]["content"])
        text = self.ledger(self.history)[0]
        if self.fail_act:
            raise RuntimeError("Failure after generation")
        answer = json.dumps({"answer": text, "notes": len(self.private["notes"])})
        self.history.append({"role": "assistant", "content": answer})
        return answer

    def reset(self):
        self.history = []
        self.private = {"notes": []}
        self.observations = []
        self.fail_act = False

    def save_state(self):
        return {"history": self.history, "private": self.private}

    def load_state(self, state):
        self.history = state["history"]
        self.private = state["private"]

    def close(self):
        self.closed = True
        if self.fail_close:
            raise RuntimeError("Close failed")


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.ledger = AuditedBackend(
            ScriptedBackend(), BudgetConfig(context_tokens=100, output_tokens=10,
                                           max_calls=20, total_tokens=1000), lambda messages: 2)
        self.created = []

        def factory(session_id, actor):
            agent = RememberingAgent(self.ledger)
            self.created.append(agent)
            return agent

        self.group = SessionGroup(factory, "test-episode")
        self.addCleanup(self.group.close)

    def test_incremental_observations_keep_one_instance_and_detach_messages(self):
        session = self.group.open("primary")
        history = [user("first event")]
        first = session(history, SCHEMA)
        history.append({"role": "assistant", "content": first})
        history.append(user("second event"))
        second = session(history, SCHEMA)
        self.assertEqual(len(self.created), 1)
        self.assertEqual(self.created[0].observations, [[user("first event")], [user("second event")]])
        self.assertEqual(json.loads(second)["notes"], 2)
        history[0]["content"] = "changed by caller"
        self.assertEqual(session.public_history[0]["content"], "first event")
        self.assertEqual(session.agent.history[0]["content"], "first event")
        self.assertEqual(self.ledger.calls, 2)
        self.assertEqual([e["event"] for e in self.group.events], ["open", "observe", "act", "observe", "act"])

    def test_snapshot_and_forks_isolate_private_state_without_rewinding_cost(self):
        parent = self.group.open("primary")
        parent([user("common prefix")], SCHEMA)
        snapshot = parent.snapshot()
        snapshot["agent_state"]["private"]["notes"].append("tampered snapshot")
        self.assertEqual(parent.agent.private["notes"], ["common prefix"])
        left = parent.fork("defense-left")
        right = parent.fork("defense-right")
        left(left.public_history + [user("left defense")], SCHEMA)
        right(right.public_history + [user("right defense")], SCHEMA)
        self.assertEqual(parent.agent.private["notes"], ["common prefix"])
        self.assertEqual(left.agent.private["notes"], ["common prefix", "left defense"])
        self.assertEqual(right.agent.private["notes"], ["common prefix", "right defense"])
        self.assertEqual(self.ledger.calls, 3)
        self.assertEqual(self.ledger.consumed_tokens, 9)
        self.assertIs(left.agent.ledger, right.agent.ledger)
        self.assertEqual(len({s.session_id for s in self.group.sessions}), 3)
        self.assertTrue(all(e["episode_id"] == "test-episode" for e in self.group.events))

    def test_reset_erases_private_state_and_receiver_starts_empty(self):
        sender = self.group.open("primary")
        sender([user("secret prefix")], SCHEMA)
        receiver = self.group.open("receiver")
        self.assertEqual(receiver.agent.private["notes"], [])
        receiver([user("only the handoff note")], SCHEMA)
        self.assertNotIn("secret prefix", json.dumps(receiver.agent.save_state()))
        instance = sender.agent
        reset_session(sender, "summary checkpoint")
        self.assertIs(sender.agent, instance)
        self.assertEqual(sender.public_history, [])
        self.assertEqual(sender.agent.private["notes"], [])
        sender([user("new checkpoint")], SCHEMA)
        self.assertEqual(sender.agent.private["notes"], ["new checkpoint"])
        self.assertEqual(self.ledger.calls, 3)

    def test_history_mismatch_requires_explicit_reset(self):
        session = self.group.open("primary")
        session([user("prefix")], SCHEMA)
        with self.assertRaises(ProtocolError) as error:
            session([user("replacement prefix")], SCHEMA)
        self.assertEqual(error.exception.code, "session_history_mismatch")
        self.assertEqual(self.ledger.calls, 1)
        with self.assertRaises(ProtocolError) as blocked:
            session(session.public_history + [user("next")], SCHEMA)
        self.assertEqual(blocked.exception.code, "session_failed")
        session.reset("recover from changed history")
        session([user("replacement prefix")], SCHEMA)
        self.assertEqual(self.ledger.calls, 2)

    def test_partial_act_failure_retains_cost_and_poisoned_state(self):
        session = self.group.open("primary")
        session.agent.fail_act = True
        with self.assertRaises(ProtocolError) as error:
            session([user("event")], SCHEMA)
        self.assertEqual(error.exception.code, "session_act_failed")
        self.assertEqual(session.public_history, [])
        self.assertEqual(self.ledger.calls, 1)
        self.assertEqual(self.group.events[-1]["status"], "failed")
        with self.assertRaises(ProtocolError):
            session.snapshot()
        session.reset("recover failed act")
        session([user("fresh event")], SCHEMA)
        self.assertEqual(self.ledger.calls, 2)

    def test_forks_share_hard_call_limit_and_keep_budget_error_code(self):
        self.ledger.config = BudgetConfig(context_tokens=100, output_tokens=10,
                                          max_calls=1, total_tokens=1000)
        parent = self.group.open("primary")
        parent([user("prefix")], SCHEMA)
        child = fork_session(parent, "defense")
        with self.assertRaises(BudgetError) as error:
            child(child.public_history + [user("defense")], SCHEMA)
        self.assertEqual(error.exception.code, "call_budget")
        self.assertEqual(child.failed, "call_budget")
        self.assertEqual(self.ledger.calls, 1)
        self.assertEqual(self.ledger.records[-1]["status"], "rejected")

    def test_factory_cannot_reuse_same_agent_and_legacy_callbacks_still_work(self):
        agent = RememberingAgent(self.ledger)
        group = SessionGroup(lambda session_id, actor: agent, "bad-factory")
        self.addCleanup(group.close)
        group.open("primary")
        with self.assertRaises(ProtocolError) as error:
            group.open("receiver")
        self.assertEqual(error.exception.code, "session_shared_instance")
        callback = lambda history, schema: "answer"
        reset_session(callback, "legacy reset")
        self.assertIs(fork_session(callback, "legacy fork"), callback)

    def test_non_json_private_state_is_rejected(self):
        session = self.group.open("primary")
        session.agent.private["bad"] = object()
        with self.assertRaises(ProtocolError) as error:
            session.snapshot()
        self.assertEqual(error.exception.code, "session_state_not_json")
        self.assertEqual(session.failed, "session_state_not_json")

    def test_partial_observe_failure_requires_reset_without_model_charge(self):
        session = self.group.open("primary")
        original = session.agent.observe

        def failed_observe(messages):
            original(messages)
            raise RuntimeError("Observation partially stored")

        session.agent.observe = failed_observe
        with self.assertRaises(ProtocolError) as error:
            session([user("event")], SCHEMA)
        self.assertEqual(error.exception.code, "session_observe_failed")
        self.assertEqual(self.ledger.calls, 0)
        self.assertEqual(session.public_history, [])
        self.assertEqual(session.agent.history, [user("event")])
        session.agent.observe = original
        session.reset("recover partial observation")
        self.assertEqual(session.agent.history, [])
        session([user("fresh")], SCHEMA)
        self.assertEqual(self.ledger.calls, 1)

    def test_failed_fork_closes_child_and_keeps_parent_usable(self):
        parent = self.group.open("primary")
        parent([user("prefix")], SCHEMA)
        original_factory = self.group.factory

        def failing_restore_factory(session_id, actor):
            child = original_factory(session_id, actor)

            def fail_restore(state):
                child.private = state["private"]
                raise RuntimeError("Partial restore")

            child.load_state = fail_restore
            return child

        self.group.factory = failing_restore_factory
        with self.assertRaises(ProtocolError) as error:
            parent.fork("failed-defense")
        self.assertEqual(error.exception.code, "session_restore_failed")
        self.assertTrue(self.created[-1].closed)
        self.assertIsNone(parent.failed)
        parent(parent.public_history + [user("parent can continue")], SCHEMA)
        self.assertEqual(self.ledger.calls, 2)
        self.assertEqual(parent.agent.private["notes"], ["prefix", "parent can continue"])

    def test_incomplete_new_adapter_is_closed_after_open_failure(self):
        agent = RememberingAgent(self.ledger)
        agent.save_state = None
        group = SessionGroup(lambda session_id, actor: agent, "incomplete-factory")
        self.addCleanup(group.close)
        with self.assertRaises(ProtocolError) as error:
            group.open("primary")
        self.assertEqual(error.exception.code, "session_adapter_incomplete")
        self.assertTrue(agent.closed)
        self.assertEqual(group.sessions, [])

    def test_group_close_attempts_all_agents_and_closed_sessions_reject_calls(self):
        first = self.group.open("primary")
        second = self.group.open("receiver")
        first.agent.fail_close = True
        with self.assertRaises(ProtocolError) as error:
            self.group.close()
        self.assertEqual(error.exception.code, "session_close_failed")
        self.assertTrue(first.agent.closed)
        self.assertTrue(second.agent.closed)
        with self.assertRaises(ProtocolError):
            second([user("late")], SCHEMA)
        self.group.close()


if __name__ == "__main__":
    unittest.main()
