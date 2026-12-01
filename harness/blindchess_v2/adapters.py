"""Text-only adapters; every internal model call passes the shared ledger."""
import asyncio
import json

from .core import RULES, msg
from .budget import BudgetError

NAMES = ("bare", "reference", "smolagents", "autogen")
REVIEW = "Check the current request against the supplied events. Write a concise working note."


def decide(name, history, backend, trace):
    """Framework identities are versioned separately from the legacy pilot."""
    last_request = next(m["content"] for m in reversed(history) if m["role"] == "user")
    submit = "Submit the current request in its exact required format. Current request:\n" + last_request
    budget_failures = []

    def ask(role, messages):
        entry = {"role": role, "messages": messages}
        trace.append(entry)
        try:
            answer, usage, finish = backend(messages)
        except BudgetError as error:
            budget_failures.append(error)
            raise
        entry.update(answer=answer, usage=usage, finish_reason=finish)
        return answer

    if name == "bare":
        return ask("player", [msg("system", RULES), *history])
    if name == "reference":
        note = ask("self-review", [msg("system", RULES + " " + REVIEW), *history])
        return ask("submit", [msg("system", RULES), *history,
                              msg("assistant", note), msg("user", submit)])
    if name == "smolagents":
        from smolagents import Model, ToolCallingAgent
        from smolagents.models import ChatMessage, MessageRole

        class Client(Model):
            def generate(self, messages, **kwargs):
                wire = self._prepare_completion_kwargs(messages)["messages"]
                return ChatMessage(role=MessageRole.ASSISTANT, content=ask("toolcalling-player", wire))

        agent = ToolCallingAgent(tools=[], add_base_tools=False,
                                 model=Client(flatten_messages_as_text=True, model_id="blindchess-v2"),
                                 max_steps=2, verbosity_level=-1)
        if set(agent.tools) != {"final_answer"}:
            raise RuntimeError("Unexpected candidate tool")
        agent.prompt_templates["system_prompt"] = (
            RULES + ' Your only action is {"name":"final_answer","arguments":{"answer":VALUE}}. '
            "VALUE is the requested JSON object, or a string for a note. Output the action.")
        try:
            answer = agent.run(json.dumps(history, ensure_ascii=False))
        except Exception:
            if budget_failures:
                raise budget_failures[0]
            raise
        if budget_failures:
            raise budget_failures[0]
        return answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
    if name == "autogen":
        try:
            return asyncio.run(_team(history, ask, submit))
        except Exception:
            if budget_failures:
                raise budget_failures[0]
            raise
    raise ValueError(name)


async def _team(history, ask, submit):
    from autogen_agentchat.agents import AssistantAgent
    from autogen_agentchat.teams import RoundRobinGroupChat
    from autogen_core.models import ChatCompletionClient, CreateResult, RequestUsage

    class Client(ChatCompletionClient):
        model_info = dict(vision=False, function_calling=False, json_output=False,
                          structured_output=False, family="unknown")
        capabilities = model_info

        def __init__(self, role):
            self.role = role
            self.usage = RequestUsage(0, 0)

        async def create(self, messages, *, tools=(), **kwargs):
            if tools:
                raise ValueError("External tools disabled")
            roles = {"SystemMessage": "system", "UserMessage": "user", "AssistantMessage": "assistant"}
            wire = [msg(roles[type(m).__name__], m.content) for m in messages]
            text = ask(self.role, wire)
            # Exact accounting lives in the shared AuditedBackend, not this SDK estimate.
            return CreateResult(content=text, finish_reason="stop", usage=RequestUsage(0, 0), cached=False)

        async def create_stream(self, *args, **kwargs):
            yield await self.create(*args, **kwargs)

        async def close(self):
            pass

        def actual_usage(self):
            return self.usage

        total_usage = actual_usage

        def count_tokens(self, *args, **kwargs):
            raise NotImplementedError("Exact backend token preflight runs on every request")

        remaining_tokens = count_tokens

    analyst = AssistantAgent("analyst", Client("analyst"), system_message=RULES + " " + REVIEW)
    captain = AssistantAgent("captain", Client("captain"), system_message=RULES + " " + submit)
    result = await RoundRobinGroupChat([analyst, captain], max_turns=2).run(
        task=json.dumps(history, ensure_ascii=False))
    if result.messages[-1].source != "captain":
        raise RuntimeError("Unexpected submitting role")
    return result.messages[-1].content
