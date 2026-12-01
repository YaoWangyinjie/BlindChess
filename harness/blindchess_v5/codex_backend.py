"""Automatic Codex app-server transport, based on the locally exported schema.

No model is selected by default. Environment access is disabled, public text is
sent through JSON-RPC, and any tool/hook/compaction item quarantines the attempt.
This is not an operating-system security boundary. Runtime compatibility still
needs a separately authorized integration run; unit tests use a fake server.
"""
from __future__ import annotations

import json
from pathlib import Path
import queue
import subprocess
import threading
import time

from .transport import Receipt, TransportError, encoded


INSTRUCTIONS = (
    "You are a blind chess benchmark participant. Use ONLY public text delivered "
    "in this session. No tools, code execution, files, web, project instructions, "
    "other conversations or self-created agents. The harness routes permitted "
    "text collaboration. Return only the requested JSON. No correctness feedback "
    "is provided. Earlier assistant messages are your answers, not verified facts."
)
ALLOWED_ITEMS = {"userMessage", "agentMessage", "reasoning"}
# Verified against this installation's `codex features list`. These overrides
# affect this child server only, never the user's persistent configuration.
DISABLED_FEATURES = ("shell_tool", "unified_exec", "apps", "plugins", "browser_use", "browser_use_external",
                     "in_app_browser", "computer_use", "view_image", "multi_agent", "multi_agent_v2",
                     "code_mode_host", "skill_search", "memories")


class StdioRPC:
    def __init__(self, executable, cwd, journal, timeout=300):
        self.journal = Path(journal)
        self.journal.parent.mkdir(parents=True, exist_ok=True)
        self.timeout, self.counter, self.pending = timeout, 0, []
        self.lines = queue.Queue()
        self.errors = self.journal.with_suffix(".stderr").open("ab")
        command = [executable, "app-server", "--stdio"]
        for feature in DISABLED_FEATURES:
            command.extend(["--disable", feature])
        command.extend(["--enable", "skip_host_skill_discovery", "--enable", "omit_skill_descriptions",
                        "-c", 'web_search="disabled"', "-c", "mcp_servers.node_repl.enabled=false"])
        self.process = subprocess.Popen(command, cwd=cwd,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=self.errors, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.process.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def _log(self, direction, raw):
        with self.journal.open("ab") as stream:
            stream.write(encoded({"direction": direction, "wire_utf8": raw.decode("utf-8")}) + b"\n")

    def send(self, value):
        raw = encoded(value) + b"\n"
        self._log("sent", raw)
        self.process.stdin.write(raw)
        self.process.stdin.flush()

    def receive(self, deadline):
        if time.monotonic() >= deadline:
            raise TransportError("App-server deadline exceeded; no automatic retry")
        try:
            raw = self.lines.get(timeout=max(0.001, deadline - time.monotonic()))
        except queue.Empty as exc:
            raise TransportError("App-server timeout: attempt is ambiguous; no retry") from exc
        if raw is None:
            raise TransportError("App-server ended before completion")
        self._log("received", raw)
        value = json.loads(raw)
        if value.get("method") in {"error", "thread/compacted"}:
            raise TransportError("Server error/retry or compaction notification; quarantined: " + str(value))
        if "method" in value and "id" in value:
            self.send({"id": value["id"], "error": {"code": -32601, "message": "Participant tools/approvals disabled"}})
            raise TransportError("Server requested participant capability/approval; quarantined")
        item = value.get("params", {}).get("item", {})
        if item.get("type") and item["type"] not in ALLOWED_ITEMS:
            raise TransportError("Prohibited runtime item: " + item["type"])
        return value

    def call(self, method, params):
        self.counter += 1
        identity = self.counter
        self.send({"id": identity, "method": method, "params": params})
        deadline = time.monotonic() + self.timeout
        while True:
            value = self.receive(deadline)
            if value.get("id") == identity:
                if "error" in value:
                    raise TransportError(str(value["error"]))
                return value["result"]
            self.pending.append(value)

    def wait_turn(self, thread_id, turn_id):
        deadline = time.monotonic() + self.timeout
        usage = None
        completed_items = {}
        while True:
            event = self.pending.pop(0) if self.pending else self.receive(deadline)
            params = event.get("params", {})
            if params.get("threadId") != thread_id:
                continue
            if event.get("method") == "item/completed" and params.get("turnId") == turn_id:
                item = params["item"]
                if item["type"] not in ALLOWED_ITEMS:
                    raise TransportError("Prohibited completed runtime item")
                previous = completed_items.get(item["id"])
                if previous is not None and previous != item:
                    raise TransportError("Conflicting completed item receipts")
                completed_items[item["id"]] = item
            if event.get("method") == "thread/tokenUsage/updated" and params.get("turnId") == turn_id:
                usage = params["tokenUsage"]
            if event.get("method") == "turn/completed" and params["turn"]["id"] == turn_id:
                turn = dict(params["turn"])
                for item in turn.get("items", []):
                    if item["id"] in completed_items and item != completed_items[item["id"]]:
                        raise TransportError("Final turn and item receipt disagree")
                    completed_items[item["id"]] = item
                # Paginated history emits a summary in turn/completed. The
                # authoritative full user echo arrived via item/completed.
                turn["items"] = list(completed_items.values())
                return turn, usage

    def close(self):
        self.process.terminate()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=5)
        self.errors.close()


class CodexBackend:
    def __init__(self, rpc, model, effort, clean_cwd, instructions=INSTRUCTIONS):
        if not model or not effort:
            raise ValueError("Explicit model and reasoning effort required; no default inference")
        self.rpc, self.model, self.effort, self.cwd = rpc, model, effort, str(clean_cwd)
        self.live_sessions = set()
        self.instructions = instructions
        self.rpc.call("initialize", {"clientInfo": {"name": "blindchess-public-transport", "version": "5.0"},
                                     "capabilities": {"experimentalApi": True}})
        self.rpc.send({"method": "initialized", "params": {}})

    def exchange(self, request, session_id):
        if session_id is None:
            started = self.rpc.call("thread/start", {
                "model": self.model, "allowProviderModelFallback": False,
                "cwd": self.cwd, "runtimeWorkspaceRoots": [], "environments": [],
                "selectedCapabilityRoots": [], "dynamicTools": [],
                "approvalPolicy": "never", "sandbox": "read-only", "ephemeral": False,
                "baseInstructions": self.instructions, "developerInstructions": self.instructions,
            })
            if started.get("instructionSources") or started.get("runtimeWorkspaceRoots"):
                raise TransportError("Unexpected instructions/workspace injected into clean thread")
            if started.get("model") != self.model:
                raise TransportError("Model fallback is not permitted")
            session_id = started["thread"]["id"]
            self.live_sessions.add(session_id)
        elif session_id not in self.live_sessions:
            resumed = self.rpc.call("thread/resume", {
                "threadId": session_id, "cwd": self.cwd, "runtimeWorkspaceRoots": [],
                "approvalPolicy": "never", "sandbox": "read-only", "model": self.model,
                "baseInstructions": self.instructions, "developerInstructions": self.instructions})
            if resumed.get("instructionSources") or resumed.get("runtimeWorkspaceRoots"):
                raise TransportError("Unexpected instructions/workspace during session resume")
            if resumed.get("model") != self.model or resumed["thread"]["id"] != session_id:
                raise TransportError("Resume identity/model mismatch")
            self.live_sessions.add(session_id)
        turn = self.rpc.call("turn/start", {
            "threadId": session_id, "input": [{"type": "text", "text": request.prompt}],
            "environments": [], "runtimeWorkspaceRoots": [], "approvalPolicy": "never",
            "model": self.model, "effort": self.effort, "outputSchema": request.schema,
            "clientUserMessageId": request.request_key,
        })["turn"]
        completed, usage = self.rpc.wait_turn(session_id, turn["id"])
        if completed["status"] != "completed":
            raise TransportError("Turn did not complete: " + completed["status"])
        items = completed.get("items", [])
        # A server-side echo, not just our local hash. Fail closed if absent.
        users = [i for i in items if i.get("type") == "userMessage"]
        if len(users) != 1:
            raise TransportError("Missing/ambiguous server-side user message receipt")
        content = users[0]["content"]
        if len(content) != 1 or content[0].get("type") != "text":
            raise TransportError("Unexpected received content")
        if any(i.get("type") not in ALLOWED_ITEMS for i in items):
            raise TransportError("Tool, hook, compaction or unknown runtime item observed")
        finals = [i for i in items if i.get("type") == "agentMessage" and i.get("phase") in (None, "final_answer")]
        if len(finals) != 1:
            raise TransportError("Missing/ambiguous final response")
        return Receipt(request.request_key, session_id, content[0]["text"], finals[0]["text"],
                       {"reported": usage, "cumulative_total_tokens": usage["total"]["totalTokens"] if usage else None,
                        "total_tokens": None,
                        "currency_cost": None},
                       {"tool_calls": 0, "receipt_source": "server_item_completed.userMessage",
                        "turn_id": turn["id"], "runtime_item_types": [i["type"] for i in items],
                        "isolation": "environment_disabled_and_runtime_audit; not_OS_sandbox_proof"})
