"""Public submit protocol for the local llama.cpp text backend."""
from contextlib import contextmanager
from contextvars import ContextVar
import json
from urllib.error import HTTPError
from urllib.request import Request

from blindchess_pilot.model import Endpoint


def object_schema(fields):
    """Only pass names and domains that every candidate is told in advance."""
    return {"type": "object", "properties": dict(fields), "required": list(fields),
            "additionalProperties": False}


BOOL = {"type": "boolean"}
TURN = {"type": "string", "enum": ["white", "black"]}
PIECE = {"type": "string", "enum": list("KQRBNPkqrbnp.")}


def _uci_pattern():
    # At least one of file/rank must change. All ordered pairs of distinct
    # squares and every promotion suffix are available in every position.
    files, ranks = "abcdefgh", "12345678"
    options = [f"{f}[1-8][{files.replace(f, '')}][1-8]" for f in files]
    options += [f"[a-h]{r}[a-h][{ranks.replace(r, '')}]" for r in ranks]
    return "^(" + "|".join(options) + ")[qrbn]?$"


MOVE = {"type": "string", "pattern": _uci_pattern()}


def response_instruction(schema):
    """Human-readable response rules. Use the same prompt in both decoder arms."""
    lines = ["Submit one JSON object. Use the exact field names below.",
             "Use double quotes for strings and keys. Use true or false without quotes for booleans.",
             "Return the object alone, without prose or Markdown."]

    def describe(name, node):
        if node.get("type") == "object" and "properties" in node:
            lines.append(f"{name} is an object with fields " + ", ".join(node["properties"]) + ".")
            for key, child in node["properties"].items():
                describe(key if name == "Your answer" else name + "." + key, child)
            return
        if node == MOVE:
            label = "a UCI string: two distinct squares followed by an optional lowercase promotion letter q, r, b or n"
        elif "enum" in node:
            label = "one of " + ", ".join(json.dumps(x) for x in node["enum"])
        elif node == BOOL:
            label = "a JSON boolean"
        else:
            label = "a value matching " + json.dumps(node, separators=(",", ":"))
        lines.append(f"{name} must be {label}.")

    describe("Your answer", schema)
    return "\n".join(lines)


class SchemaEndpoint(Endpoint):
    """Local text generation with a per-call public schema, never a chess tool."""
    def __init__(self, base, model, schema=None, timeout=600, max_tokens=512):
        super().__init__(base, model, max_tokens=max_tokens, timeout=timeout)
        if not self.loopback:
            raise ValueError("Expected a local llama.cpp endpoint")
        self._current = ContextVar("response_schema", default=schema)

    @contextmanager
    def use_schema(self, schema):
        token = self._current.set(schema)
        try:
            yield self
        finally:
            self._current.reset(token)

    def call_with_limit(self, messages, max_tokens):
        if type(max_tokens) is not int or max_tokens < 1:
            raise ValueError("max_tokens must be a positive integer")
        payload = {"model": self.model, "messages": messages, "temperature": 0,
                   "max_tokens": max_tokens, "stream": False}
        schema = self._current.get()
        if schema is not None:
            payload["response_format"] = {"type": "json_schema", "json_schema": {
                "name": "blindchess_submit", "strict": True, "schema": schema}}
        request = Request(self.base + "/chat/completions", json.dumps(payload).encode(),
                          {"Content-Type": "application/json"})
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                data = json.load(response)
        except HTTPError as exc:
            raise RuntimeError(f"Local model HTTP {exc.code}: " + exc.read(1000).decode(errors="replace")) from exc
        choice = data["choices"][0]
        reply = choice["message"]
        if reply.get("tool_calls") or not isinstance(reply.get("content"), str):
            raise ValueError("Expected a text-only answer")
        return reply["content"], data.get("usage") or {}, choice.get("finish_reason")
