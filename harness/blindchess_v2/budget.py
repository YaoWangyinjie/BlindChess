"""Audited text-only budgets. No chess state or oracle is exposed here.

Every admitted generation reserves its full prompt plus maximum output first.
Actual, uncached prompt token counts and completion token counts are charged.
Unknown usage poisons the ledger and retains a conservative reservation, rather
than reporting zero. A budget rejection is a protocol outcome, not a chess error.
"""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import threading
import time
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener


class BudgetError(RuntimeError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class BudgetConfig:
    context_tokens: int = 16384
    output_tokens: int = 1024
    max_calls: int = 24
    total_tokens: int = 131072
    note_bytes: int = 2048
    note_retries: int = 1

    def __post_init__(self):
        for key in ("context_tokens", "output_tokens", "max_calls", "total_tokens", "note_bytes"):
            if type(getattr(self, key)) is not int or getattr(self, key) < 1:
                raise ValueError(f"{key} must be a positive integer")
        if type(self.note_retries) is not int or self.note_retries < 0:
            raise ValueError("note_retries must be a nonnegative integer")
        if self.output_tokens >= self.context_tokens:
            raise ValueError("Output cap must leave room for a prompt")


def note_feedback(text, config, attempt=0):
    """Inspect a complete note without truncating it; caller owns any rewrite.

    attempt=0 is the first submission. A rewrite consumes an ordinary model call
    and is inspected again with attempt=1. Never deliver an unaccepted note.
    """
    if not isinstance(text, str):
        raise BudgetError("note_type", "A memory note must be text")
    if type(attempt) is not int or attempt < 0:
        raise ValueError("attempt must be a nonnegative integer")
    size = len(text.encode("utf-8"))
    accepted = size <= config.note_bytes
    retry = not accepted and attempt < config.note_retries
    return {
        "accepted": accepted, "bytes": size, "limit_bytes": config.note_bytes,
        "attempt": attempt, "retry_allowed": retry, "truncated": False,
        "feedback": (None if accepted else
                     f"Your note is {size} UTF-8 bytes; the limit is {config.note_bytes}. "
                     "Rewrite the complete note within the limit. No factual feedback is supplied."),
    }


class AuditedBackend:
    """One episode ledger, shared by all roles, notes, repairs and decisions.

    `count_prompt_tokens` must count the backend's exact rendered chat prompt,
    including its generation prefix. `backend.call_with_limit(messages, cap)` is
    preferred; a callable with a verified fixed `max_tokens` is also supported.
    This object is callable through the legacy agents' Calls adapter.
    """
    def __init__(self, backend, config, count_prompt_tokens):
        if not callable(count_prompt_tokens):
            raise ValueError("An exact prompt token counter is required")
        self.backend = backend
        self.config = config
        self.count_prompt_tokens = count_prompt_tokens
        self.records = []
        self.consumed_tokens = 0
        self.reserved_tokens = 0
        self.calls = 0
        self.failure = None
        self._lock = threading.RLock()

    def _reject(self, record, code, message):
        record.update(status="rejected", error_code=code, error=message)
        raise BudgetError(code, message)

    def __call__(self, messages):
        # Serial calls make ledger reservations atomic, including adapters that
        # use worker threads. Parallel independent episodes use separate ledgers.
        with self._lock:
            record = {"attempt": len(self.records) + 1, "dispatched": False}
            self.records.append(record)
            start = time.monotonic()
            try:
                if self.failure:
                    self._reject(record, "ledger_invalid", f"Earlier accounting failure: {self.failure}")
                if self.calls >= self.config.max_calls:
                    self._reject(record, "call_budget", "Episode generation call limit exhausted")
                if not isinstance(messages, list) or not messages or any(
                    not isinstance(m, dict) or not isinstance(m.get("content"), str)
                    or m.get("role") not in {"system", "user", "assistant"}
                    or set(m) - {"role", "content", "name"} for m in messages
                ):
                    self._reject(record, "non_text_input", "Only ordinary text chat messages are allowed")
                try:
                    prompt_tokens = self.count_prompt_tokens(messages)
                except Exception as exc:
                    self._reject(record, "tokenization_failed", str(exc))
                if type(prompt_tokens) is not int or prompt_tokens < 1:
                    self._reject(record, "tokenization_failed", "Prompt counter returned no exact positive count")
                cap = self.config.output_tokens
                dynamic = callable(getattr(self.backend, "call_with_limit", None))
                if not dynamic:
                    fixed = getattr(self.backend, "max_tokens", None)
                    if type(fixed) is not int or not 1 <= fixed <= cap:
                        self._reject(record, "output_cap_unverified", "Backend cannot enforce the configured output cap")
                    cap = fixed
                reservation = prompt_tokens + cap
                record.update(prompt_tokens_preflight=prompt_tokens, requested_output_tokens=cap,
                              reservation_tokens=reservation, context_tokens=self.config.context_tokens)
                if reservation > self.config.context_tokens:
                    self._reject(record, "context_budget", "Prompt plus full output reservation exceeds context capacity")
                if self.consumed_tokens + self.reserved_tokens + reservation > self.config.total_tokens:
                    self._reject(record, "token_budget", "Insufficient episode tokens for this complete request")
                self.calls += 1
                self.reserved_tokens += reservation
                record.update(dispatched=True, generation_call=self.calls)
                try:
                    answer, usage, finish = (self.backend.call_with_limit(messages, cap) if dynamic
                                             else self.backend(messages))
                except Exception as exc:
                    self.failure = "backend_error"
                    record.update(status="accounting_unknown", error_code=self.failure, error=str(exc),
                                  charged_tokens=None, retained_reservation=reservation)
                    raise BudgetError(self.failure, "Generation failed; token use is unknown and the ledger is stopped") from exc
                record.update(usage=usage, finish_reason=finish, length_exhausted=(finish == "length"),
                              text=answer)
                if not isinstance(usage, dict) or any(
                    type(usage.get(k)) is not int or usage[k] < 0
                    for k in ("prompt_tokens", "completion_tokens")
                ):
                    self.failure = "missing_usage"
                    record.update(status="accounting_unknown", error_code=self.failure,
                                  charged_tokens=None, retained_reservation=reservation)
                    raise BudgetError(self.failure, "Exact prompt/completion usage is missing; ledger stopped")
                actual = usage["prompt_tokens"] + usage["completion_tokens"]
                self.reserved_tokens -= reservation
                self.consumed_tokens += actual
                record.update(charged_tokens=actual, cumulative_tokens=self.consumed_tokens)
                if "total_tokens" in usage and usage["total_tokens"] != actual:
                    self.failure = "usage_inconsistent"
                elif usage["prompt_tokens"] != prompt_tokens:
                    self.failure = "prompt_count_mismatch"
                elif usage["completion_tokens"] > cap:
                    self.failure = "output_cap_exceeded"
                elif actual > self.config.context_tokens or self.consumed_tokens > self.config.total_tokens:
                    self.failure = "backend_budget_exceeded"
                elif not isinstance(answer, str):
                    self.failure = "non_text_output"
                elif finish not in {"stop", "length"}:
                    self.failure = "unrecognized_finish_reason"
                if self.failure:
                    record.update(status="accounting_invalid", error_code=self.failure)
                    raise BudgetError(self.failure, "Backend response violates the audited generation contract")
                record["status"] = "completed"
                return answer, usage, finish
            finally:
                record["seconds"] = round(time.monotonic() - start, 4)

    def snapshot(self):
        return {
            "config": asdict(self.config), "calls": self.calls,
            "consumed_tokens": self.consumed_tokens,
            "reserved_tokens": self.reserved_tokens,
            "usage_complete": self.reserved_tokens == 0 and self.failure is None,
            "failure": self.failure, "records": list(self.records),
        }


class LlamaInspector:
    """Read runtime properties and tokenize prompts, without model inference.

    API: https://github.com/ggml-org/llama.cpp/tree/master/tools/server
    /apply-template applies the actual server chat template; /tokenize includes
    model-defined BOS and recognizes template special tokens. Every measured
    generation additionally verifies this preflight count against reported usage.
    """
    def __init__(self, base_url, opener=None):
        base = base_url.rstrip("/")
        self.base = base[:-3] if base.endswith("/v1") else base
        if urlsplit(self.base).hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise BudgetError("runtime_unverified", "This inspector supports loopback llama.cpp only")
        self.opener = opener or build_opener(ProxyHandler({}))
        self._counts = {}

    def _json(self, path, data=None):
        request = Request(self.base + path,
                          None if data is None else json.dumps(data, ensure_ascii=False).encode("utf-8"),
                          headers={"Content-Type": "application/json"})
        with self.opener.open(request, timeout=30) as response:
            return json.load(response)

    def properties(self):
        props = self._json("/props")
        capacity = props.get("default_generation_settings", {}).get("n_ctx")
        slots = props.get("total_slots")
        if type(capacity) is not int or capacity < 1 or type(slots) is not int or slots < 1:
            raise BudgetError("runtime_unverified", "Server did not report per-slot context and slot count")
        return {
            "context_per_slot": capacity, "slots": slots,
            "build_info": props.get("build_info"),
            "chat_template_sha256": sha256(str(props.get("chat_template", "")).encode()).hexdigest(),
            "source": "GET /props default_generation_settings.n_ctx",
        }

    def context_capacity(self):
        return self.properties()["context_per_slot"]

    def verify_context(self, expected, expected_slots=None):
        props = self.properties()
        if props["context_per_slot"] != expected:
            raise BudgetError("context_capacity_mismatch",
                              f"Requested {expected} tokens per slot, server reports {props['context_per_slot']}")
        if expected_slots is not None and props["slots"] != expected_slots:
            raise BudgetError("slot_count_mismatch", "Requested and reported concurrency differ")
        return props

    def count_prompt_tokens(self, messages):
        key = sha256(json.dumps(messages, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        if key not in self._counts:
            rendered = self._json("/apply-template", {"messages": messages})
            prompt = rendered.get("prompt")
            if not isinstance(prompt, str):
                raise BudgetError("tokenization_failed", "Server did not return a rendered chat prompt")
            tokenized = self._json("/tokenize", {"content": prompt, "add_special": True,
                                                "parse_special": True, "with_pieces": False})
            tokens = tokenized.get("tokens")
            if not isinstance(tokens, list) or not tokens or any(type(t) is not int for t in tokens):
                raise BudgetError("tokenization_failed", "Server did not return token IDs")
            self._counts[key] = len(tokens)
        return self._counts[key]
