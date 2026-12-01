"""Post-hoc, read-only audit of experiment-specific Codex runtime metadata.

Reads only the named root/controller and participant rollouts. Encrypted message
payloads are never decoded. Output does not copy unrelated messages or settings.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import subprocess


def rows(path):
    for line in path.read_text(encoding="utf-8").splitlines():
        yield json.loads(line)


def spawned(path):
    calls, starts = {}, {}
    for row in rows(path):
        item = row.get("payload", {})
        if row["type"] == "response_item" and item.get("type") == "function_call" and item.get("name") == "spawn_agent":
            args = json.loads(item["arguments"])
            calls[item["call_id"]] = {k: args.get(k) for k in ("task_name", "fork_turns", "model", "reasoning_effort")}
        if row["type"] == "event_msg" and item.get("type") == "item_completed":
            event = item.get("item", {})
            if event.get("type") == "SubAgentActivity" and event.get("kind") == "started":
                starts[event["agent_path"]] = {
                    "thread_id": event["agent_thread_id"], "call_id": event["id"],
                    "runtime_model": event.get("model"), "runtime_reasoning_effort": event.get("reasoning_effort")}
    return {name: {**data, "spawn_options": calls.get(data["call_id"])} for name, data in starts.items()}


def audit(study, recovery, root_log, sessions, destination):
    expected = defaultdict(list)
    for directory in (study, recovery):
        for path in sorted((directory / "private").glob("*.json")):
            saved = json.loads(path.read_bytes())
            for record in saved.get("records", []):
                expected[record["candidate_id"]].append(record["raw"])
    for path in sorted((study / "delivery_errors").glob("*.json")):
        entry = json.loads(path.read_bytes())
        expected[entry["candidate_id"]].append(entry["raw"])
    for path in sorted((study / "recovered_runtime_responses").glob("*.json")):
        entry = json.loads(path.read_bytes())
        expected[entry["candidate_id"]].append(entry["raw"])
    files = subprocess.run(["rg", "--files", str(sessions), "-g", "*.jsonl"],
                           capture_output=True, text=True, encoding="utf-8", check=True).stdout.splitlines()
    by_id = {Path(p).stem[-36:]: Path(p) for p in files}
    metadata = spawned(root_log)
    controller = metadata["/root/hard_relay_controller"]
    controller_log = by_id[controller["thread_id"]]
    metadata.update(spawned(controller_log))
    reports = []
    for candidate, received in sorted(expected.items()):
        info = metadata.get(candidate)
        if info is None:
            reports.append({"candidate_id": candidate, "status": "runtime_metadata_missing"})
            continue
        path = by_id.get(info["thread_id"])
        if path is None:
            reports.append({"candidate_id": candidate, **info, "status": "runtime_log_missing"})
            continue
        calls, outputs, telemetry, settings, message_roles = [], [], [], [], Counter()
        compaction_markers = Counter()
        tasks_started = tasks_complete = 0
        incoming = 0
        for row in rows(path):
            value = row.get("payload", {})
            kind = value.get("type")
            if "compact" in row["type"].lower() or "compact" in str(kind).lower():
                compaction_markers[f"{row['type']}:{kind}"] += 1
            if row["type"] == "response_item":
                if kind in ("function_call", "custom_tool_call"):
                    calls.append({k: value.get(k) for k in ("type", "name", "namespace", "call_id")})
                if kind == "agent_message":
                    incoming += 1
                if kind == "message":
                    message_roles[value.get("role")] += 1
                    if value.get("role") == "assistant":
                        parts = [p["text"] for p in value.get("content", []) if p.get("type") == "output_text"]
                        if parts:
                            outputs.append("".join(parts))
            if row["type"] == "event_msg":
                tasks_started += kind == "task_started"
                tasks_complete += kind == "task_complete"
                if kind == "token_count" and value.get("info") is not None:
                    telemetry.append(value["info"])
                if kind == "thread_settings_applied":
                    settings.append({k: value.get(k) for k in ("model", "reasoning_effort") if k in value})
        usage = telemetry[-1].get("total_token_usage") if telemetry else None
        unique_telemetry = []
        observed_totals = set()
        for entry in telemetry:
            key = json.dumps(entry.get("total_token_usage"), sort_keys=True)
            if key not in observed_totals:
                unique_telemetry.append(entry)
                observed_totals.add(key)
        last_sum = Counter()
        for entry in unique_telemetry:
            last_sum.update(entry.get("last_token_usage", {}))
        reports.append({"candidate_id": candidate, **info, "status": "audited",
                        "log_path": str(path), "log_sha256": sha256(path.read_bytes()).hexdigest(),
                        "received_responses": len(received), "runtime_outputs": len(outputs),
                        "raw_outputs_exactly_match_received": outputs == received,
                        "received_is_runtime_output_prefix": outputs[:len(received)] == received,
                        "tool_calls": calls, "incoming_agent_messages": incoming,
                        "message_role_counts": dict(message_roles), "tasks_started": tasks_started,
                        "tasks_complete": tasks_complete, "token_events": len(telemetry),
                        "unique_token_total_snapshots": len(unique_telemetry),
                        "platform_total_token_usage": usage,
                        "largest_reported_request_input_tokens": max(
                            (t.get("last_token_usage", {}).get("input_tokens", 0) for t in telemetry), default=None),
                        "largest_reported_request_output_tokens": max(
                            (t.get("last_token_usage", {}).get("output_tokens", 0) for t in telemetry), default=None),
                        "recorded_compaction_markers": dict(compaction_markers),
                        "total_matches_sum_of_reported_last_usage": dict(last_sum) == usage if usage else None,
                        "last_usage_includes_reasoning": sorted({str(t.get("last_usage_includes_reasoning")) for t in telemetry}),
                        "reported_context_windows": sorted({t["model_context_window"] for t in telemetry if t.get("model_context_window")}),
                        "settings_metadata": settings})
    totals = Counter()
    for entry in reports:
        if entry.get("platform_total_token_usage"):
            totals.update(entry["platform_total_token_usage"])
    summary = {"candidate_instances": len(reports),
               "audited_instances": sum(r["status"] == "audited" for r in reports),
               "recorded_tool_calls": sum(len(r.get("tool_calls", [])) for r in reports),
               "recorded_compaction_markers": sum(sum(r.get("recorded_compaction_markers", {}).values()) for r in reports),
               "exact_response_matches": sum(r.get("raw_outputs_exactly_match_received", False) for r in reports),
               "all_spawned_without_parent_history": all((r.get("spawn_options") or {}).get("fork_turns") == "none" for r in reports),
               "platform_token_totals": dict(totals),
               "runtime_model_aliases": sorted({r["runtime_model"] for r in reports if r.get("runtime_model")}),
               "runtime_reasoning_efforts": sorted({r["runtime_reasoning_effort"] for r in reports if r.get("runtime_reasoning_effort")})}
    result = {"recorded_utc": datetime.now(timezone.utc).isoformat(), "summary": summary, "participants": reports,
              "scope": "Received responses in canonical, interrupted and erroneous-delivery journals; snapshots may include active partial episodes.",
              "limits": ["Encrypted incoming payloads were not decoded; exact delivered input remains unverified.",
                         "No OS-level revocation of participant tools; this is an audit of recorded runtime tool calls.",
                         "Model names are runtime aliases, not immutable provider snapshots.",
                         "Platform token telemetry includes Codex system/tool context and caching; it is not a matched local-run budget.",
                         "Token totals cover participant instances only; controller/development/analysis model usage is excluded, so this is not the whole interactive-run cost.",
                         "Reasoning output tokens are a subset of output tokens where the telemetry marks them included; do not double count.",
                         "Currency charges and provider-enforced output limits remain unknown."],
              "script_sha256": sha256(Path(__file__).read_bytes()).hexdigest()}
    with destination.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--study", type=Path, required=True)
    p.add_argument("--recovery", type=Path, required=True)
    p.add_argument("--root-log", type=Path, required=True)
    p.add_argument("--sessions", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    audit(a.study, a.recovery, a.root_log, a.sessions, a.output)
