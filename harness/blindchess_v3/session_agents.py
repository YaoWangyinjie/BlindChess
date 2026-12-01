"""Persistent text-only agent adapters. Every generation uses the injected ledger."""
import asyncio
from dataclasses import fields, is_dataclass
from enum import Enum
from importlib.metadata import version
import json

from blindchess_v2.core import msg, strict_object
from .contract import object_schema, response_instruction


RULES = (
    "Use only the supplied text and your own notes. Execute no code and use no chess "
    "engine or external tools. Distinguish formal game events from hypothetical discussion. "
    "Follow the latest request and its current answer schema."
)
VERSION = 1


def adapter_versions():
    return {package: version(package) for package in ("smolagents", "autogen-agentchat", "autogen-core")}


def clone(value):
    return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))


class TextSession:
    """The public transcript and pending observations are private to this session."""
    name = "bare"

    def __init__(self, generate):
        self.generate = generate
        self.closed = False
        self.history = []
        self.pending = []

    def _check_open(self):
        if self.closed:
            raise RuntimeError("Agent session is closed")

    def observe(self, messages):
        self._check_open()
        copied = clone(messages)
        self.history.extend(copied)
        self.pending.extend(clone(copied))

    def _finish(self, raw):
        if not isinstance(raw, str):
            raise TypeError("An agent answer must be text")
        self.history.append(msg("assistant", raw))
        self.pending = []
        return raw

    def act(self, schema):
        self._check_open()
        return self._finish(self.generate(clone(self.history), schema, "submit"))

    def reset(self):
        self._check_open()
        self.history = []
        self.pending = []

    def save_state(self):
        self._check_open()
        return clone({"adapter": self.name, "version": VERSION,
                      "history": self.history, "pending": self.pending})

    def load_state(self, state):
        self._check_open()
        value = clone(state)
        if value.get("adapter") != self.name or value.get("version") != VERSION:
            raise ValueError("Agent snapshot configuration mismatch")
        self.history = value["history"]
        self.pending = value["pending"]

    def close(self):
        self.closed = True


class ReferenceSession(TextSession):
    """Update a text state record, propose, review, and submit on every request."""
    name = "reference"
    workflow_version = 2
    record_schema = object_schema({"record": {"type": "string"}})
    review_schema = object_schema({"review": {"type": "string"}})

    def __init__(self, generate):
        super().__init__(generate)
        self.note = ""
        self.candidate = ""
        self.review = ""

    @staticmethod
    def _text_result(raw, field):
        value = strict_object(raw)
        if set(value) != {field} or not isinstance(value[field], str):
            raise ValueError(f"Reference {field} must be one text field")
        return value[field]

    def act(self, schema):
        self._check_open()
        update = clone(self.history)
        if self.note:
            update.append(msg("assistant", "Your previous private state record\n" + self.note))
        update.append(msg("user", "Update a concise text record from the supplied events. "
                          "Keep game identities, relevant pieces, side to move, historical rights, "
                          "valid proposal versions, and any outstanding plan commitments. "
                          "Only formal events change a position. Preserve uncertainty where needed. "
                          "Use the current request to select relevant facts.\n"
                          + response_instruction(self.record_schema)))
        raw_record = self.generate(update, clone(self.record_schema), "state_record")
        self.note = self._text_result(raw_record, "record")

        working = clone(self.history) + [msg("assistant", "Your updated private state record\n" + self.note)]
        candidate_request = msg("user", "Propose a candidate answer to the current request using the events "
                                "and state record. Check the record against the events if they conflict.\n"
                                + response_instruction(schema))
        self.candidate = self.generate(working + [candidate_request], clone(schema), "candidate")

        reviewed = working + [candidate_request, msg("assistant", self.candidate)]
        review_request = msg("user", "Review the candidate against the supplied events and the current request. "
                             "Check relevant piece identities, turn, historical rights, move legality, "
                             "and conditional responses when the task asks for them. "
                             "Record concrete corrections or confirm the candidate in a concise review.\n"
                             + response_instruction(self.review_schema))
        raw_review = self.generate(reviewed + [review_request], clone(self.review_schema), "review")
        self.review = self._text_result(raw_review, "review")

        submission = reviewed + [review_request,
                                 msg("assistant", "Your review of the candidate\n" + self.review),
                                 msg("user", "Submit the final answer for the current request, applying any "
                                     "supported corrections from the review.\n" + response_instruction(schema))]
        return self._finish(self.generate(submission, schema, "submit"))

    def reset(self):
        super().reset()
        self.note = ""
        self.candidate = ""
        self.review = ""

    def save_state(self):
        return {**super().save_state(), "workflow_version": self.workflow_version,
                "note": self.note, "candidate": self.candidate, "review": self.review}

    def load_state(self, state):
        source_version = state.get("workflow_version", 1)
        if source_version not in (1, self.workflow_version):
            raise ValueError("Reference workflow snapshot version mismatch")
        # Earlier snapshots stored only the private note. Reuse that text as the
        # initial record and leave the newly introduced stages empty.
        candidate = state.get("candidate", "") if source_version == 1 else state.get("candidate")
        review = state.get("review", "") if source_version == 1 else state.get("review")
        if any(not isinstance(value, str) for value in (state.get("note"), candidate, review)):
            raise ValueError("Reference snapshot lacks text workflow state")
        super().load_state(state)
        self.note = state["note"]
        self.candidate = candidate
        self.review = review


def _smol_types():
    from smolagents.memory import ActionStep, PlanningStep, SystemPromptStep, TaskStep, ToolCall
    from smolagents.models import ChatMessage, ChatMessageToolCall, ChatMessageToolCallFunction
    from smolagents.monitoring import Timing, TokenUsage
    return {kind.__name__: kind for kind in (
        ActionStep, PlanningStep, SystemPromptStep, TaskStep, ToolCall, ChatMessage,
        ChatMessageToolCall, ChatMessageToolCallFunction, Timing, TokenUsage)}


def _pack_smol(value):
    """Encode the text-only SDK memory without pickles or executable objects."""
    from smolagents.utils import AgentError
    if isinstance(value, AgentError):
        return {"kind": "error", "type": type(value).__name__, "message": str(value)}
    if isinstance(value, Enum):
        return {"kind": "role", "value": value.value}
    if is_dataclass(value):
        if type(value).__name__ not in _smol_types():
            raise TypeError("Unsupported SDK state class")
        return {"kind": "dataclass", "type": type(value).__name__,
                "fields": {f.name: _pack_smol(getattr(value, f.name)) for f in fields(value)}}
    if isinstance(value, list):
        return {"kind": "list", "items": [_pack_smol(v) for v in value]}
    if isinstance(value, dict):
        return {"kind": "dict", "items": {k: _pack_smol(v) for k, v in value.items()}}
    if value is None or type(value) in {str, bool, int, float}:
        return {"kind": "scalar", "value": value}
    raise TypeError("Unsupported object in text-only SDK memory")


def _unpack_smol(value, logger):
    from smolagents.models import MessageRole
    from smolagents import utils
    kind = value["kind"]
    if kind == "scalar":
        return value["value"]
    if kind == "list":
        return [_unpack_smol(item, logger) for item in value["items"]]
    if kind == "dict":
        return {k: _unpack_smol(v, logger) for k, v in value["items"].items()}
    if kind == "role":
        return MessageRole(value["value"])
    if kind == "error":
        error_type = getattr(utils, value["type"], None)
        if not isinstance(error_type, type) or not issubclass(error_type, utils.AgentError):
            raise ValueError("Unsupported SDK error class")
        return error_type(value["message"], logger)
    if kind == "dataclass":
        state_type = _smol_types()[value["type"]]
        return state_type(**{k: _unpack_smol(v, logger) for k, v in value["fields"].items()})
    raise ValueError("Unsupported SDK snapshot entry")


class SmolSession(TextSession):
    name = "smolagents"

    def __init__(self, generate):
        super().__init__(generate)
        from smolagents import Model, ToolCallingAgent
        from smolagents.models import ChatMessage, MessageRole
        owner = self

        class Client(Model):
            def generate(self, messages, **kwargs):
                wire = self._prepare_completion_kwargs(messages)["messages"]
                try:
                    raw = owner.generate(wire, owner.schema, "toolcalling-player")
                except Exception as exc:
                    owner.call_error = exc
                    raise
                return ChatMessage(role=MessageRole.ASSISTANT, content=raw)

        self.agent = ToolCallingAgent(
            tools=[], add_base_tools=False,
            model=Client(flatten_messages_as_text=True, model_id="blindchess-session-v1"),
            max_steps=2, verbosity_level=-1, planning_interval=None)
        if set(self.agent.tools) != {"final_answer"}:
            raise RuntimeError("Unexpected candidate tool")
        self.agent.prompt_templates["system_prompt"] = (
            RULES + ' Your only action is {"name":"final_answer","arguments":{"answer":VALUE}}. '
            "VALUE is the JSON object requested by the current task. Output one action.")
        self.schema = None
        self.call_error = None

    def act(self, schema):
        self._check_open()
        self.schema = object_schema({
            "name": {"type": "string", "enum": ["final_answer"]},
            "arguments": object_schema({"answer": clone(schema)})})
        self.call_error = None
        task = json.dumps(self.pending, ensure_ascii=False) + "\nCurrent answer contract:\n" + response_instruction(schema)
        try:
            answer = self.agent.run(task, reset=False)
        except Exception:
            if self.call_error is not None:
                raise self.call_error
            raise
        if self.call_error is not None:
            raise self.call_error
        raw = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
        return self._finish(raw)

    def reset(self):
        super().reset()
        self.agent.memory.reset()
        self.agent.monitor.reset()
        self.agent.state.clear()
        self.agent.task = ""
        self.schema = None
        self.call_error = None

    def save_state(self):
        state = super().save_state()
        state["sdk_version"] = version("smolagents")
        state["sdk"] = _pack_smol({
            "system_prompt": self.agent.memory.system_prompt,
            "steps": self.agent.memory.steps, "state": self.agent.state,
            "task": getattr(self.agent, "task", ""),
            "step_number": getattr(self.agent, "step_number", 0),
            "step_durations": self.agent.monitor.step_durations,
            "monitor_input": self.agent.monitor.total_input_token_count,
            "monitor_output": self.agent.monitor.total_output_token_count})
        return clone(state)

    def load_state(self, state):
        if state.get("sdk_version") != version("smolagents"):
            raise ValueError("smolagents snapshot version mismatch")
        restored = _unpack_smol(clone(state["sdk"]), self.agent.logger)
        super().load_state(state)
        self.agent.memory.system_prompt = restored["system_prompt"]
        self.agent.memory.steps = restored["steps"]
        self.agent.state = restored["state"]
        self.agent.task = restored["task"]
        self.agent.step_number = restored["step_number"]
        self.agent.monitor.step_durations = restored["step_durations"]
        self.agent.monitor.total_input_token_count = restored["monitor_input"]
        self.agent.monitor.total_output_token_count = restored["monitor_output"]
        self.schema = None
        self.call_error = None


class AutoGenSession(TextSession):
    name = "autogen"

    def __init__(self, generate):
        super().__init__(generate)
        from autogen_agentchat.agents import AssistantAgent
        from autogen_agentchat.teams import RoundRobinGroupChat
        from autogen_core.models import ChatCompletionClient, CreateResult, RequestUsage
        owner = self

        class Client(ChatCompletionClient):
            model_info = dict(vision=False, function_calling=False, json_output=False,
                              structured_output=False, family="unknown")
            capabilities = model_info

            def __init__(self, role):
                self.role = role

            async def create(self, messages, *, tools=(), **kwargs):
                if tools:
                    raise ValueError("External tools disabled")
                roles = {"SystemMessage": "system", "UserMessage": "user", "AssistantMessage": "assistant"}
                wire = [msg(roles[type(m).__name__], m.content) for m in messages]
                try:
                    raw = owner.generate(wire, owner.schema if self.role == "captain" else None, self.role)
                except Exception as exc:
                    owner.call_error = exc
                    raise
                return CreateResult(content=raw, finish_reason="stop", usage=RequestUsage(0, 0), cached=False)

            async def create_stream(self, *args, **kwargs):
                yield await self.create(*args, **kwargs)

            async def close(self):
                pass

            def actual_usage(self):
                return RequestUsage(0, 0)

            total_usage = actual_usage

            def count_tokens(self, *args, **kwargs):
                raise NotImplementedError("Exact accounting uses the shared backend ledger")

            remaining_tokens = count_tokens

        self.analyst = AssistantAgent("analyst", Client("analyst"),
                                      system_message=RULES + " Review the current request and relevant prior facts.")
        self.captain = AssistantAgent("captain", Client("captain"),
                                      system_message=RULES + " Submit the current requested JSON after the analyst.")
        self.team = RoundRobinGroupChat([self.analyst, self.captain], max_turns=2)
        self.runner = asyncio.Runner()
        self.schema = None
        self.call_error = None

    def act(self, schema):
        self._check_open()
        self.schema = clone(schema)
        self.call_error = None
        task = json.dumps(self.pending, ensure_ascii=False) + "\nCurrent answer contract:\n" + response_instruction(schema)
        try:
            result = self.runner.run(self.team.run(task=task))
        except Exception:
            if self.call_error is not None:
                raise self.call_error
            raise
        if result.messages[-1].source != "captain":
            raise RuntimeError("Unexpected submitting role")
        return self._finish(result.messages[-1].content)

    def reset(self):
        self._check_open()
        # AgentChat 0.7.5 can retain queued errors after team.reset(). An explicit
        # session reset starts a fresh owned runtime while retaining this wrapper.
        generate = self.generate
        self.close()
        self.__init__(generate)

    def save_state(self):
        return {**super().save_state(), "sdk_version": version("autogen-agentchat"),
                "core_version": version("autogen-core"),
                "sdk": clone(self.runner.run(self.team.save_state()))}

    def load_state(self, state):
        self._check_open()
        value = clone(state)
        if value.get("adapter") != self.name or value.get("version") != VERSION:
            raise ValueError("Agent snapshot configuration mismatch")
        if value.get("sdk_version") != version("autogen-agentchat"):
            raise ValueError("AutoGen snapshot version mismatch")
        if value.get("core_version") != version("autogen-core"):
            raise ValueError("AutoGen runtime snapshot version mismatch")
        self.runner.run(self.team.load_state(value["sdk"]))
        super().load_state(value)
        self.schema = None
        self.call_error = None

    def close(self):
        if not self.closed:
            try:
                # AgentChat 0.7.5 has no public team close method; its owned
                # runtime closes participant agents before the event loop closes.
                self.runner.run(self.team._runtime.close())
            finally:
                self.runner.close()
                super().close()


def make_agent(name, generate):
    adapters = {"bare": TextSession, "reference": ReferenceSession,
                "smolagents": SmolSession, "autogen": AutoGenSession}
    return adapters[name](generate)
