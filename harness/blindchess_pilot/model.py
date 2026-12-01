"""Text-only model boundary shared by the bare baseline and every agent."""
import json
import os
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, ProxyHandler, build_opener

RULES = (
    "Play standard blindfold chess from the normal start using only the conversation. "
    "COMMIT updates the named game in order (SAN or UCI). ANALYSIS and ADVICE never move a piece. "
    "Use text only. No code, external tools, engines or board queries. "
    "For a scored question output only its requested JSON. A note is plain text."
)


def msg(role, content):
    return {"role": role, "content": content}


class Endpoint:
    def __init__(self, base, model, max_tokens=160, json_mode=False, timeout=120):
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
            raise ValueError("timeout must be positive")
        self.base = base.rstrip("/")
        self.model = model
        self.max_tokens = max_tokens
        self.json_mode = json_mode
        self.timeout = timeout
        self.loopback = urlsplit(self.base).hostname in {"localhost", "127.0.0.1", "::1"}
        self.opener = build_opener(ProxyHandler({})) if self.loopback else build_opener()

    def __call__(self, messages):
        return self.call_with_limit(messages, self.max_tokens)

    def call_with_limit(self, messages, max_tokens):
        """Use a caller-owned output cap without mutating a shared endpoint."""
        if type(max_tokens) is not int or max_tokens < 1:
            raise ValueError("max_tokens must be a positive integer")
        payload = dict(model=self.model, messages=messages, temperature=0,
                       max_tokens=max_tokens, stream=False)
        if self.json_mode:
            payload["response_format"] = {"type": "json_object"}
        headers = {"Content-Type": "application/json"}
        if key := os.getenv("BLINDCHESS_API_KEY"):
            headers["Authorization"] = "Bearer " + key
        req = Request(self.base + "/chat/completions", json.dumps(payload).encode(), headers)
        try:
            with self.opener.open(req, timeout=self.timeout) as response:
                data = json.load(response)
        except HTTPError as error:
            raise RuntimeError(f"Model endpoint returned HTTP {error.code}") from error
        choice = data["choices"][0]
        reply = choice["message"]
        if reply.get("tool_calls") or not isinstance(reply.get("content"), str):
            raise ValueError("Endpoint returned a non-text response")
        return reply["content"], data.get("usage") or {}, choice.get("finish_reason")


class Calls:
    """One decision's budget, including every internal framework call."""
    def __init__(self, backend, limit=3):
        self.backend = backend
        self.limit = limit
        self.log = []
        self.failure = None

    def ask(self, role, messages):
        if len(self.log) >= self.limit:
            self.failure = "call_budget"
            raise RuntimeError("Decision call budget exhausted")
        record = {"role": role, "messages": messages}
        self.log.append(record)
        start = time.monotonic()
        try:
            answer, usage, finish = self.backend(messages)
            record.update(text=answer, usage=usage, finish=finish)
            return answer
        except Exception as error:
            self.failure = type(error).__name__
            record["error"] = str(error)
            raise
        finally:
            record["seconds"] = round(time.monotonic() - start, 3)
