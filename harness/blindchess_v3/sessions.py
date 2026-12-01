"""Persistent candidate sessions, explicit resets, and isolated planning forks.

The factory injects an episode-wide model client and ledger into each agent.
Snapshots contain candidate state only. They never copy or restore the ledger.
"""
from hashlib import sha256
import json
import threading
import time
from typing import Callable, Protocol

from blindchess_v2.budget import BudgetError


class AgentSession(Protocol):
    """An agent owns its private state for the entire session.

    observe receives new public messages. act must retain its own answer in
    whatever conversation representation the agent uses. save/load_state must
    cover every mutable candidate state, including collaborators and RNG state.
    Lifecycle methods perform no model inference; act uses the injected client.
    """

    def observe(self, messages: list[dict]) -> None: ...
    def act(self, schema: dict) -> str: ...
    def reset(self) -> None: ...
    def save_state(self) -> dict: ...
    def load_state(self, state: dict) -> None: ...
    def close(self) -> None: ...


class ProtocolError(RuntimeError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def _copy_json(value):
    """Detach nested mutable state and reject non-JSON snapshot contents."""
    try:
        return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError, OverflowError) as error:
        raise ProtocolError("session_state_not_json", str(error)) from error


def _fingerprint(snapshot):
    encoded = json.dumps(snapshot, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return sha256(encoded).hexdigest(), len(encoded)


def _messages(value):
    if not isinstance(value, list) or any(
        not isinstance(message, dict)
        or message.get("role") not in {"system", "user", "assistant"}
        or not isinstance(message.get("content"), str)
        or set(message) - {"role", "content", "name"}
        or ("name" in message and not isinstance(message["name"], str))
        for message in value
    ):
        raise ProtocolError("session_invalid_messages", "Expected ordinary text chat messages")
    return _copy_json(value)


class SessionGroup:
    """One episode, one factory closure, many isolated candidate sessions."""

    def __init__(self, factory: Callable[[str, str], AgentSession], episode_id: str):
        if not callable(factory) or not isinstance(episode_id, str) or not episode_id:
            raise ValueError("A factory and nonempty episode ID are required")
        self.factory = factory
        self.episode_id = episode_id
        self.events = []
        self.sessions = []
        self._serial = 0
        self._closed = False
        self._lock = threading.RLock()

    def _record(self, session_id, actor, event, **details):
        with self._lock:
            self.events.append(_copy_json({
                "sequence": len(self.events) + 1,
                "episode_id": self.episode_id,
                "session_id": session_id,
                "actor": actor,
                "event": event,
                **details,
            }))

    def _check_open(self):
        if self._closed:
            raise ProtocolError("session_group_closed", "Episode sessions have been closed")

    def open(self, actor: str):
        with self._lock:
            self._check_open()
            if not isinstance(actor, str) or not actor:
                raise ValueError("A nonempty actor is required")
            self._serial += 1
            session_id = f"{self.episode_id}/session-{self._serial}"
            agent = None
            try:
                agent = self.factory(session_id, actor)
                required = ("observe", "act", "reset", "save_state", "load_state", "close")
                if any(not callable(getattr(agent, name, None)) for name in required):
                    raise ProtocolError("session_adapter_incomplete", "Agent lacks a lifecycle method")
                if any(agent is session.agent for session in self.sessions):
                    raise ProtocolError("session_shared_instance", "Factory reused a live agent instance")
            except Exception as error:
                if agent is not None and all(agent is not session.agent for session in self.sessions):
                    cleanup = getattr(agent, "close", None)
                    if callable(cleanup):
                        try:
                            cleanup()
                            self._record(session_id, actor, "close", status="completed", reason="open failed")
                        except Exception as cleanup_error:
                            self._record(session_id, actor, "close", status="failed",
                                         error_code="session_close_failed", error=str(cleanup_error))
                code = getattr(error, "code", "session_open_failed")
                self._record(session_id, actor, "open", status="failed",
                             error_code=code, error=str(error))
                if isinstance(error, (ProtocolError, BudgetError)):
                    raise
                raise ProtocolError(code, str(error)) from error
            responder = SessionResponder(self, session_id, actor, agent)
            self.sessions.append(responder)
            self._record(session_id, actor, "open", status="completed",
                         agent_type=responder.agent_type)
            return responder

    def close(self):
        """Attempt every close even if one adapter fails to release its state."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            sessions = list(self.sessions)
        first_error = None
        for session in sessions:
            try:
                session.close()
            except Exception as error:
                if first_error is None:
                    first_error = error
        if first_error is not None:
            raise first_error


class SessionResponder:
    """Bridge legacy full-history calls to an incrementally observed session."""

    def __init__(self, group, session_id, actor, agent):
        self.group = group
        self.session_id = session_id
        self.actor = actor
        self.agent = agent
        self.agent_type = f"{type(agent).__module__}.{type(agent).__qualname__}"
        self._history = []
        self.failed = None
        self.closed = False
        self._lock = threading.RLock()

    @property
    def public_history(self):
        with self._lock:
            return _copy_json(self._history)

    def _record(self, event, **details):
        self.group._record(self.session_id, self.actor, event, **details)

    def _check_ready(self, allow_failed=False):
        self.group._check_open()
        if self.closed:
            raise ProtocolError("session_closed", "Candidate session is closed")
        if self.failed and not allow_failed:
            raise ProtocolError("session_failed", "Reset the failed session before reusing it")

    def _failure(self, event, error, **details):
        self.failed = getattr(error, "code", f"session_{event}_failed")
        self._record(event, status="failed", error_code=self.failed, error=str(error), **details)
        if isinstance(error, (ProtocolError, BudgetError)):
            raise error
        raise ProtocolError(self.failed, str(error)) from error

    def __call__(self, history, schema):
        with self._lock:
            self._check_ready()
            try:
                incoming = _messages(history)
                if incoming[:len(self._history)] != self._history:
                    raise ProtocolError("session_history_mismatch", "Public history changed without an explicit reset")
                delta = incoming[len(self._history):]
                if not delta:
                    raise ProtocolError("session_missing_observation", "A decision requires a new public message")
                if not isinstance(schema, dict):
                    raise ProtocolError("session_invalid_schema", "A public object schema is required")
                public_schema = _copy_json(schema)
            except Exception as error:
                self._failure("observe", error)
            try:
                self.agent.observe(_copy_json(delta))
                self._record("observe", status="completed", messages=delta)
            except Exception as error:
                self._failure("observe", error, messages=delta)
            start = time.monotonic()
            try:
                answer = self.agent.act(_copy_json(public_schema))
                if not isinstance(answer, str):
                    raise ProtocolError("session_non_text_answer", "Agent must return its complete text submission")
                self._history = incoming + [{"role": "assistant", "content": answer}]
                self._record("act", status="completed", schema=public_schema, answer=answer,
                             seconds=round(time.monotonic() - start, 6))
                return answer
            except Exception as error:
                self._failure("act", error, schema=public_schema,
                              seconds=round(time.monotonic() - start, 6))

    def reset(self, reason):
        with self._lock:
            self._check_ready(allow_failed=True)
            if not isinstance(reason, str) or not reason:
                raise ValueError("Reset requires an audit reason")
            try:
                self.agent.reset()
                self._history = []
                self.failed = None
                self._record("reset", status="completed", reason=reason)
            except Exception as error:
                self._failure("reset", error, reason=reason)

    def snapshot(self):
        with self._lock:
            self._check_ready()
            try:
                state = self.agent.save_state()
                if not isinstance(state, dict):
                    raise ProtocolError("session_invalid_state", "Agent snapshot must be a JSON object")
                snapshot = _copy_json({
                    "version": 1,
                    "episode_id": self.group.episode_id,
                    "source_session": self.session_id,
                    "actor": self.actor,
                    "agent_type": self.agent_type,
                    "public_history": self._history,
                    "agent_state": state,
                })
                digest, size = _fingerprint(snapshot)
                self._record("snapshot", status="completed", bytes=size, sha256=digest)
                return snapshot
            except Exception as error:
                self._failure("snapshot", error)

    def _restore(self, snapshot):
        with self._lock:
            self._check_ready()
            try:
                detached = _copy_json(snapshot)
                if (detached["episode_id"] != self.group.episode_id
                        or detached["actor"] != self.actor
                        or detached["agent_type"] != self.agent_type
                        or detached["version"] != 1):
                    raise ProtocolError("session_snapshot_mismatch", "Snapshot belongs to another episode or adapter")
                history = _messages(detached["public_history"])
                self.agent.load_state(detached["agent_state"])
                self._history = history
                self._record("restore", status="completed", source_session=detached["source_session"],
                             snapshot_sha256=_fingerprint(detached)[0])
            except Exception as error:
                self._failure("restore", error)

    def fork(self, label):
        with self._lock:
            self._check_ready()
            if not isinstance(label, str) or not label:
                raise ValueError("Fork requires an audit label")
            snapshot = self.snapshot()
            child = self.group.open(self.actor)
            try:
                child._restore(snapshot)
            except Exception as error:
                self._record("fork", status="failed", label=label, child_session=child.session_id,
                             error_code=getattr(error, "code", "session_fork_failed"), error=str(error))
                try:
                    child.close()
                except Exception:
                    # close has its own failed audit event; preserve the restore error.
                    pass
                raise
            self._record("fork", status="completed", label=label, child_session=child.session_id,
                         snapshot_sha256=_fingerprint(snapshot)[0])
            return child

    def close(self):
        with self._lock:
            if self.closed:
                return
            self.closed = True
            try:
                self.agent.close()
                self._record("close", status="completed")
            except Exception as error:
                self._failure("close", error)


def reset_session(responder, reason):
    """Explicit lifecycle hook; legacy stateless callbacks remain compatible."""
    reset = getattr(responder, "reset", None)
    if callable(reset):
        reset(reason)


def fork_session(responder, label):
    """Fork candidate state when supported; plain callbacks are stateless."""
    fork = getattr(responder, "fork", None)
    return fork(label) if callable(fork) else responder
