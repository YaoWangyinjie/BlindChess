"""Controller-only, byte-exact transport. No model invocation on import or prepare.

The backend receives PublicRequest, not a case, judge, source path or answer.
Receipts are committed before the referee is advanced. Ambiguous sends stop;
they are never automatically retried against a model.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Protocol

from blindchess_v4.relay import render


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def encoded(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(encoded(value))
    tmp.replace(path)


class TransportError(RuntimeError):
    pass


@dataclass(frozen=True)
class PublicRequest:
    request_key: str
    context: str
    fresh_context: bool
    prompt: str
    schema: dict

    @property
    def prompt_sha256(self):
        return digest(self.prompt.encode("utf-8"))


@dataclass(frozen=True)
class Receipt:
    request_key: str
    session_id: str
    received_prompt: str
    raw: str
    usage: dict
    evidence: dict


class Backend(Protocol):
    def exchange(self, request: PublicRequest, session_id: str | None) -> Receipt: ...


def public_request(packet):
    required = {"episode", "request", "context", "fresh_context", "messages", "delta", "schema"}
    if set(packet) != required:
        raise TransportError("Unexpected public packet fields; refusing possible private data")
    for key in ("episode", "request", "context"):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", packet[key]):
            raise TransportError("Invalid opaque public identifier")
    for messages in (packet["messages"], packet["delta"]):
        for message in messages:
            if set(message) != {"role", "content"} or message["role"] not in {"system", "user", "assistant"}:
                raise TransportError("Messages must be plain public text")
            if not isinstance(message["content"], str):
                raise TransportError("Non-text message")
    return PublicRequest(packet["episode"] + "_" + packet["request"], packet["context"],
                         packet["fresh_context"], render(packet), packet["schema"])


class Delivery:
    def __init__(self, directory, backend: Backend, max_requests=1024, max_response_bytes=16384, max_total_tokens=None):
        self.directory = Path(directory)
        self.backend = backend
        self.max_requests, self.max_response_bytes = max_requests, max_response_bytes
        self.max_total_tokens = max_total_tokens
        self.directory.mkdir(parents=True, exist_ok=True)

    def _sessions(self):
        sessions, reverse = {}, {}
        for path in self.directory.glob("*/receipt.json"):
            receipt = json.loads(path.read_bytes())
            intent = json.loads((path.parent / "intent.json").read_bytes())
            context, session = intent["request"]["context"], receipt["session_id"]
            if context in sessions and sessions[context] != session:
                raise TransportError("Context changed sessions")
            if session in reverse and reverse[session] != context:
                raise TransportError("Session reused across isolated contexts")
            sessions[context], reverse[session] = session, context
        return sessions, reverse

    def deliver(self, packet):
        request = public_request(packet)
        path = self.directory / request.request_key
        identity = {"request": asdict(request), "prompt_sha256": request.prompt_sha256}
        if (path / "intent.json").exists():
            if json.loads((path / "intent.json").read_bytes()) != identity:
                raise TransportError("Same request key has different content")
            if not (path / "receipt.json").exists():
                raise TransportError("Ambiguous prior send: inspect journal; do not silently retry")
            receipt = Receipt(**json.loads((path / "receipt.json").read_bytes()))
            self._check(request, receipt)
            return receipt
        sessions, reverse = self._sessions()
        if any(not (p.parent / "receipt.json").exists() for p in self.directory.glob("*/intent.json")):
            raise TransportError("Unresolved prior attempt: usage/session may be unknown; no new generation")
        old = sessions.get(request.context)
        if request.fresh_context != (old is None):
            raise TransportError("Reset/session continuity mismatch")
        if len(list(self.directory.glob("*/intent.json"))) >= self.max_requests:
            raise TransportError("Request budget exhausted")
        if self.max_total_tokens is not None:
            usages = [json.loads(p.read_bytes())["usage"].get("total_tokens")
                      for p in self.directory.glob("*/receipt.json")]
            if any(x is None for x in usages):
                raise TransportError("Missing usage receipt: cannot authorize another budgeted request")
            if sum(usages) >= self.max_total_tokens:
                raise TransportError("Total token soft stop reached; last turn may have crossed it")
        # Exclusive reservation also prevents concurrent duplicate generation.
        path.mkdir(exist_ok=False)
        save(path / "intent.json", identity)
        (path / "sent_prompt.utf8").write_bytes(request.prompt.encode("utf-8"))
        try:
            receipt = self.backend.exchange(request, old)
            save(path / "received_unchecked.json", asdict(receipt))
            if "cumulative_total_tokens" in receipt.usage:
                cumulative = receipt.usage["cumulative_total_tokens"]
                prior = [json.loads(p.read_bytes()) for p in self.directory.glob("*/receipt.json")]
                baseline = max((r["usage"].get("cumulative_total_tokens", 0) for r in prior
                                if r["session_id"] == receipt.session_id), default=0)
                if type(cumulative) is not int or cumulative < baseline:
                    raise TransportError("Missing or decreasing cumulative usage")
                receipt = replace(receipt, usage={**receipt.usage, "total_tokens": cumulative - baseline})
            self._check(request, receipt)
            if old is not None and receipt.session_id != old:
                raise TransportError("Backend silently changed a persistent session")
            if receipt.session_id in reverse and reverse[receipt.session_id] != request.context:
                raise TransportError("Backend reused another context's session")
            save(path / "receipt.json", asdict(receipt))
            return receipt
        except BaseException as exc:
            save(path / "failure.json", {"type": type(exc).__name__, "message": str(exc),
                                         "automatic_retry": False})
            raise

    def _check(self, request, receipt):
        if receipt.request_key != request.request_key or not receipt.session_id:
            raise TransportError("Receipt identity mismatch")
        if receipt.received_prompt != request.prompt:
            raise TransportError("Receiver text differs from exact public prompt")
        if not isinstance(receipt.raw, str) or len(receipt.raw.encode("utf-8")) > self.max_response_bytes:
            raise TransportError("Output byte budget exceeded or non-text output")
        if receipt.evidence.get("tool_calls") != 0:
            raise TransportError("Tool audit absent or prohibited tool use observed")
        if self.max_total_tokens is not None:
            usage = receipt.usage.get("total_tokens")
            if type(usage) is not int or usage < 0:
                raise TransportError("Missing/invalid usage on this turn, including final turn")


def pump(directory, delivery: Delivery, relay, max_steps):
    """Drive a NEW frozen run, preserving every send and raw answer automatically."""
    submitted = 0
    for _ in range(max_steps):
        jobs = relay.status(directory)
        job = next((j for j in jobs if not j["complete"]), None)
        if job is None:
            return {"complete": True, "submitted": submitted}
        current = relay.state(directory, job["episode"])
        packet = current["pending"]
        receipt = delivery.deliver(packet)
        # After a crash between receipt and submit, deliver returns the receipt
        # without another model call. After submit, relay exposes the NEXT key.
        relay.submit(directory, job["episode"], receipt.raw, receipt.session_id, receipt.received_prompt)
        save(delivery.directory / receipt.request_key / "submitted.json", {"submitted": True})
        submitted += 1
    return {"complete": all(j["complete"] for j in relay.status(directory)), "submitted": submitted}
