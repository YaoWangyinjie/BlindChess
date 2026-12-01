"""Candidate side: text only. Framework objects are fresh per public decision."""
import asyncio
import json
from blindchess_pilot.model import RULES, msg

NAMES = ("bare", "reference", "smolagents", "autogen")
REVIEW = "Check the public moves and the requested output. Write a short working note for the decision."
SUBMIT = "Review the working note against the official events. Submit the requested answer."


def transcript(history):
    return json.dumps(history, ensure_ascii=False)


def decide(system, history, calls):
    if system == "bare":
        return calls.ask("player", [msg("system", RULES), *history])
    if system == "reference":
        note = calls.ask("self-review", [msg("system", RULES + " " + REVIEW), *history])
        return calls.ask("submit", [msg("system", RULES), *history, msg("assistant", note), msg("user", SUBMIT)])
    if system == "smolagents":
        return smol(history, calls)
    if system == "autogen":
        return asyncio.run(team(history, calls))
    raise ValueError(system)


def smol(history, calls):
    from smolagents import Model, ToolCallingAgent
    from smolagents.models import ChatMessage, MessageRole

    class TextClient(Model):
        def generate(self, messages, **kwargs):
            wire = self._prepare_completion_kwargs(messages)["messages"]
            text = calls.ask("toolcalling-player", wire)
            return ChatMessage(role=MessageRole.ASSISTANT, content=text)

    agent = ToolCallingAgent(tools=[], add_base_tools=False,
                             model=TextClient(flatten_messages_as_text=True, model_id="bench-text"),
                             max_steps=2, verbosity_level=-1)
    if set(agent.tools) != {"final_answer"}:
        raise RuntimeError("Unexpected tool enabled")
    # Use the framework's text-to-tool parser. final_answer only returns its argument.
    agent.prompt_templates["system_prompt"] = (
        RULES + ' Your only action is {"name":"final_answer","arguments":{"answer":VALUE}}. '
        "Replace VALUE with the requested JSON object or a string for a note. Output the action."
    )
    output = agent.run(transcript(history))
    return output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)


async def team(history, calls):
    from autogen_agentchat.agents import AssistantAgent
    from autogen_agentchat.teams import RoundRobinGroupChat
    from autogen_core.models import ChatCompletionClient, CreateResult, RequestUsage

    class TextClient(ChatCompletionClient):
        model_info = dict(vision=False, function_calling=False, json_output=False,
                          structured_output=False, family="unknown")
        capabilities = model_info

        def __init__(self, role):
            self.role = role
            self.usage = RequestUsage(0, 0)

        async def create(self, messages, *, tools=(), **kwargs):
            if tools:
                raise ValueError("Tools disabled")
            roles = {"SystemMessage":"system","UserMessage":"user","AssistantMessage":"assistant"}
            wire = [msg(roles[type(m).__name__], m.content) for m in messages]
            text = calls.ask(self.role, wire)
            usage = calls.log[-1]["usage"]
            last = RequestUsage(usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0))
            self.usage.prompt_tokens += last.prompt_tokens
            self.usage.completion_tokens += last.completion_tokens
            return CreateResult(content=text, finish_reason="stop", usage=last, cached=False)

        async def create_stream(self, *args, **kwargs):
            yield await self.create(*args, **kwargs)

        async def close(self):
            pass

        def actual_usage(self):
            return self.usage

        total_usage = actual_usage

        def count_tokens(self, *args, **kwargs):
            raise NotImplementedError("Only unbounded message context is configured")

        remaining_tokens = count_tokens

    analyst = AssistantAgent("analyst", TextClient("analyst"), system_message=RULES + " " + REVIEW)
    captain = AssistantAgent("captain", TextClient("captain"), system_message=RULES + " " + SUBMIT)
    result = await RoundRobinGroupChat([analyst, captain], max_turns=2).run(task=transcript(history))
    if result.messages[-1].source != "captain":
        raise RuntimeError("Expected final submission from captain")
    return result.messages[-1].content
