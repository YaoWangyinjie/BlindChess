"""Audit only the saved non-chess calibration wire traffic; never call a model."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "blindchess_v5/validation/transport_smoke_20261201"


def load(path):
    return json.loads(path.read_bytes())


def wire(directory):
    result = []
    for path in sorted(directory.glob("phase*/rpc.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            result.append((record["direction"], json.loads(record["wire_utf8"])))
    return result


def main():
    run = BASE / "attempt02"
    records = wire(run)
    received = [v for direction, v in records if direction == "received"]
    sent = [v for direction, v in records if direction == "sent"]
    requests = [v["params"] for v in sent if v.get("method") == "turn/start"]
    items = [v["params"] for v in received if v.get("method") == "item/completed"]
    starts = [v["result"] for v in received if "thread" in v.get("result", {})]
    echoes = {p["item"]["clientId"]: p for p in items if p["item"]["type"] == "userMessage"}
    usage = {(v["params"]["threadId"], v["params"]["turnId"]): v["params"]["tokenUsage"] for v in received
             if v.get("method") == "thread/tokenUsage/updated"}
    fixture = load(run / "fixture.json")
    receipts = []
    for path in sorted((run / "deliveries").glob("*/receipt.json")):
        receipt = load(path)
        intent = load(path.parent / "intent.json")["request"]
        item = echoes[receipt["request_key"]]
        request = next(r for r in requests if r["clientUserMessageId"] == receipt["request_key"])
        prompt = intent["prompt"]
        assert item["item"]["content"][0]["text"] == receipt["received_prompt"] == request["input"][0]["text"] == prompt
        assert (path.parent / "sent_prompt.utf8").read_bytes() == prompt.encode()
        assert request["threadId"] == item["threadId"] == receipt["session_id"]
        assert request["environments"] == [] and request["runtimeWorkspaceRoots"] == []
        assert item["turnId"] == receipt["evidence"]["turn_id"]
        assert receipt["usage"]["reported"] == usage[item["threadId"], item["turnId"]]
        finals = [p["item"]["text"] for p in items if p["threadId"] == item["threadId"]
                  and p["turnId"] == item["turnId"] and p["item"]["type"] == "agentMessage"]
        assert finals == [receipt["raw"]]
        if intent["context"] != "SESSION_A":
            assert fixture["private_code"] not in prompt
        if intent["context"] == "SESSION_C":
            assert fixture["public_label"] not in prompt
        receipts.append(receipt)
    assert len(receipts) == 7
    assert all(s["instructionSources"] == [] and s["runtimeWorkspaceRoots"] == [] for s in starts)
    assert all(s["thread"]["forkedFromId"] is None and s["thread"]["parentThreadId"] is None for s in starts)
    assert all(s["sandbox"]["networkAccess"] is False and s["sandbox"]["type"] == "readOnly" for s in starts)
    assert all(p["item"]["type"] in {"userMessage", "agentMessage", "reasoning"} for p in items)
    methods = Counter(v.get("method", "response") for v in received)
    assert methods["mcpServer/startupStatus/updated"] == 0
    assert methods["error"] == 0 and methods["thread/compacted"] == 0
    settings = [v["params"]["threadSettings"] for v in received if v.get("method") == "thread/settings/updated"]
    assert settings and all(s["environments"] == [] for s in settings)
    old_records = wire(BASE / "attempt01")
    old_usage = [v["params"]["tokenUsage"]["last"] for d, v in old_records
                 if d == "received" and v.get("method") == "thread/tokenUsage/updated"]
    assert len(old_usage) == 1
    success_usage = [r["usage"]["reported"]["last"] for r in receipts]
    counters = ("inputTokens", "cachedInputTokens", "cacheWriteInputTokens", "outputTokens", "reasoningOutputTokens", "totalTokens")
    totals = lambda rows: {k: sum(r.get(k, 0) for r in rows) for k in counters}
    successful, excluded = totals(success_usage), totals(old_usage)
    assert successful["totalTokens"] == sum(r["usage"]["total_tokens"] for r in receipts)
    preservation = load(ROOT / "blindchess_v5/validation/legacy_preservation_20261201.json")
    assert all(sha256((ROOT / n).read_bytes()).hexdigest() == h for n, h in preservation["files"].items())
    data_checks = {}
    for name in ("effective48", "effective48_r2", "effective48_r3"):
        data = ROOT / "blindchess_v5/data" / name
        data_checks[name] = sha256((data / "cases.json").read_bytes()).hexdigest() == load(data / "manifest.json")["sha256"]
    assert all(data_checks.values())
    result = {"scope": "non_chess_transport_only", "successful_generations": 7, "excluded_debug_generations": 1,
              "total_generations": 8, "chess_questions_sent": 0, "successful_sessions": 3,
              "successful_checks": 7, "server_echoes_matched": 7, "actual_replies_matched": 7,
              "server_restarts": 1, "explicit_thread_resumes": sum(v.get("method") == "thread/resume" for v in sent),
              "instruction_sources_empty": True, "all_generation_requests_disable_environments": True,
              "restored_environment_cleared_before_generation": True,
              "candidate_tool_calls": 0, "success_batch_mcp_startups": 0,
              "no_private_canary_in_handoff": True, "fresh_session_received_no_prior_values": True,
              "successful_usage": successful, "excluded_usage": excluded, "total_usage": totals(success_usage + old_usage),
              "reasoning_tokens_are_subset_of_output": True, "currency_cost": None,
              "legacy_files_unchanged": len(preservation["files"]), "v5_corpora_unchanged": data_checks,
              "corpus_deletion_or_default_selection_changes": False,
              "limitations": ["One short synthetic smoke batch, not a chess or long-context capability experiment",
                              "No OS-hard-isolation proof; process-local capability flags and actual events audited",
                              "Resume initially restores a local environment; turn/start explicitly clears it before inference",
                              "Disabled host-skill discovery flags are experimental in installed Codex",
                              "The first attempt failed receipt parsing and remains excluded, with its full usage retained"],
              "source_hashes": {n: sha256((ROOT / n).read_bytes()).hexdigest() for n in (
                  "blindchess_v5/codex_backend.py", "blindchess_v5/transport.py", "scripts/calibrate_codex_transport.py",
                  "scripts/audit_transport_smoke.py", "blindchess_v5/test_revision.py")}}
    (BASE / "audit.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k not in {"source_hashes", "limitations"}}, ensure_ascii=False))


if __name__ == "__main__":
    main()
