"""Freeze, replay and analyze matched-note receiver-only handoff diagnostics."""
import argparse
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import sys


WORKSPACE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKSPACE))

from blindchess_pilot.local_runtime import local_endpoint
from blindchess_v2.budget import AuditedBackend, BudgetError, LlamaInspector
from blindchess_v2.core import msg, strict_object
from blindchess_v3 import dialogue, ladder
from blindchess_v3.calibrate import WEIGHTS
from blindchess_v3.contract import SchemaEndpoint
from blindchess_v3.representative import source_hashes
from blindchess_v3.run import BUDGET, DATA, SEED, freeze, load_suite, persistent_group
from blindchess_v3.session_agents import adapter_versions
from blindchess_v3.sessions import ProtocolError


DEFAULT_SOURCE = WORKSPACE / "blindchess_v3/validation/agent_representative/results.jsonl"
DEFAULT_OUT = DEFAULT_SOURCE.parent / "handoff_replay"
RECEIVERS = ("smolagents", "autogen")


def digest(value):
    return sha256(value).hexdigest()


def first_messages(case, note):
    cut = case["checkpoints"][0]
    event = case["events"][cut]
    query = dialogue.probe_query(event, cut + 1)
    return [msg("system", dialogue.RULES + "\nCheckpoint note:\n" + note),
            msg("user", ladder.public_event(event) + "\n" + dialogue.query_request(query))]


def manifest_for(directory, source):
    cases, corpus = load_suite(DATA)
    lookup = {case["id"]: case for case in cases}
    raw = source.read_bytes()
    entries = [(index, line, json.loads(line)) for index, line in enumerate(raw.splitlines(), 1)]
    notes = []
    jobs = []
    for world in (0, 1):
        case = lookup[f"adopt_king_line-L2-w{world}"]
        selected = [(index, line, row) for index, line, row in entries
                    if row["case"] == case["id"] and row["condition"] == "handoff"
                    and row["config"]["agent"] == "reference"
                    and row["config"]["receiver"] == "autogen"]
        if len(selected) != 1:
            raise ValueError(f"Expected one reference-to-AutoGen source row for {case['id']}")
        index, line, row = selected[0]
        submitted = [stage for stage in row["trace"] if stage.get("stage") == "note"]
        if len(submitted) != 1 or submitted[0]["turn"] != case["checkpoints"][0]:
            raise ValueError("Source checkpoint note is missing or ambiguous")
        value = strict_object(submitted[0]["raw"])
        if set(value) != {"note"} or not isinstance(value["note"], str):
            raise ValueError("Source note violates the frozen handoff protocol")
        note = value["note"]
        if len(note.encode("utf-8")) > BUDGET.note_bytes:
            raise ValueError("Source note exceeds the handoff memory allowance")
        observations = [event for event in row["session_events"]
                        if event["event"] == "observe" and event["actor"] == "receiver"]
        if not observations or observations[0]["messages"] != first_messages(case, note):
            raise ValueError("Reconstructed receiver opening differs from the actual source observation")
        sender_calls = [call for call in row["model_calls"] if call["actor"] == "primary"]
        sender_records = [row["budget"]["records"][call["ledger_attempt"] - 1] for call in sender_calls]
        if any(record.get("charged_tokens") is None for record in sender_records):
            raise ValueError("Source sender accounting is incomplete")
        source_note = {
            "case": case["id"], "world": world, "checkpoint": case["checkpoints"][0],
            "source_job_id": row["job_id"], "source_line": index, "source_row_sha256": digest(line),
            "note": note, "note_sha256": digest(note.encode("utf-8")),
            "first_receiver_messages": observations[0]["messages"],
            "source_sender_cost": {"calls": len(sender_calls),
                                   "tokens": sum(record["charged_tokens"] for record in sender_records),
                                   "already_counted_in_main_experiment": True},
            "source_autogen_terminal": row["terminal"],
        }
        notes.append(source_note)
        environment_calls = len(case["events"]) - source_note["checkpoint"] + 1
        for receiver in RECEIVERS:
            jobs.append({"job_id": f"matched_note:{case['id']}:{receiver}", "case": case["id"],
                         "world": world, "receiver": receiver, "note_sha256": source_note["note_sha256"],
                         "max_environment_calls": environment_calls,
                         "max_model_calls": environment_calls * (3 if receiver == "smolagents" else 2)})
    sources = source_hashes()
    sources[Path(__file__).relative_to(WORKSPACE).as_posix()] = digest(Path(__file__).read_bytes())
    return {"version": 1, "scope": "posthoc_matched_note_receiver_replay", "model": "q3",
            "weights": WEIGHTS["q3"], "source_file": str(source.resolve()), "source_file_sha256": digest(raw),
            "source_hashes": sources, "cases_sha256": corpus["sha256"], "budget": asdict(BUDGET),
            "adapter_versions": adapter_versions(), "seed": SEED, "server_seed": 42,
            "temperature": 0, "device": "Vulkan1", "candidate_tools": [],
            "protocol_sha256": digest((directory / "protocol.md").read_bytes()),
            "notes": notes, "jobs": jobs, "max_model_calls": sum(job["max_model_calls"] for job in jobs)}


def load_manifest(directory):
    manifest = json.loads((directory / "manifest.json").read_bytes())
    if manifest != manifest_for(directory, Path(manifest["source_file"])):
        raise ValueError("Frozen source notes, code, corpus, protocol or environment have changed")
    return manifest


def replay_episode(case, source_note, receiver, endpoint, ledger):
    calls = []
    group = persistent_group(f"matched_note:{case['id']}:{receiver}", receiver, receiver,
                             endpoint, ledger, calls)
    trace = []
    history = [msg("system", dialogue.RULES + "\nCheckpoint note:\n" + source_note["note"])]
    result = {"status": "completed", "passed": False, "trace": trace}
    try:
        session = group.open("receiver")
        session.reset("matched_note_handoff_replay")

        def reply(query, text, stage, turn):
            history.append(msg("user", text))
            raw = session(history.copy(), dialogue.query_schema(query))
            grade = dialogue.score(query, raw, ladder.boards_at(case, turn))
            trace.append({"stage": stage, "turn": turn, "role": "receiver", "raw": raw,
                          "session_id": session.session_id, "grade": grade})
            history.append(msg("assistant", raw))
            return grade

        cut = source_note["checkpoint"]
        for index, event in enumerate(case["events"][cut:], cut + 1):
            query = dialogue.probe_query(event, index)
            request = ladder.public_event(event) + "\n" + dialogue.query_request(query)
            reply(query, request, "update", index)
        terminal = reply(case["query"], dialogue.query_request(case["query"]), "final", len(case["events"]))
        result.update(terminal=terminal, passed=terminal["passed"],
                      first_observed_probe_error=next((step["turn"] for step in trace
                          if step["stage"] == "update" and not step["grade"]["passed"]), None))
    except (BudgetError, ProtocolError) as exc:
        result.update(status="budget_or_protocol_error", error=exc.code, message=str(exc))
    except Exception as exc:
        result.update(status="agent_runtime_error", error=type(exc).__name__, message=str(exc))
    finally:
        try:
            group.close()
        except Exception as exc:
            result.update(passed=False, cleanup_error=str(exc))
            if result["status"] == "completed":
                result["status"] = "agent_runtime_error"
    result.update(model_calls=calls, session_events=group.events)
    return result


def run(directory, manifest, dry_run=False):
    if dry_run:
        print(json.dumps({"jobs": manifest["jobs"], "max_model_calls": manifest["max_model_calls"],
                          "first_observations_match_source": True, "candidate_generations": 0}, indent=2))
        return
    cases, _ = load_suite(DATA)
    lookup = {case["id"]: case for case in cases}
    notes = {note["case"]: note for note in manifest["notes"]}
    manifest_sha256 = digest((directory / "manifest.json").read_bytes())
    output = directory / "results.jsonl"
    completed = {}
    if output.exists():
        for line in output.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row["job_id"] in completed or row["manifest_sha256"] != manifest_sha256:
                raise ValueError("Duplicate or incompatible saved replay")
            completed[row["job_id"]] = row
    scheduled = {job["job_id"] for job in manifest["jobs"]}
    if set(completed) - scheduled:
        raise ValueError("Replay contains an unscheduled job")
    pending = [job for job in manifest["jobs"] if job["job_id"] not in completed]
    if not pending:
        print("All four matched-note receiver replays are already recorded.")
        return
    with local_endpoint(manifest["weights"], True, 1, manifest["device"], BUDGET.context_tokens) as (base, model):
        inspector = LlamaInspector(base)
        runtime = inspector.verify_context(BUDGET.context_tokens, 1)
        endpoint = SchemaEndpoint(base, model)
        with output.open("a", encoding="utf-8") as out:
            for job in pending:
                case, note = lookup[job["case"]], notes[job["case"]]
                ledger = AuditedBackend(endpoint, BUDGET, inspector.count_prompt_tokens)
                row = replay_episode(case, note, job["receiver"], endpoint, ledger)
                row.update(job_id=job["job_id"], case=case["id"], world=job["world"],
                           receiver=job["receiver"], scope=manifest["scope"], same_materials=True,
                           source_job_id=note["source_job_id"], source_file_sha256=manifest["source_file_sha256"],
                           source_row_sha256=note["source_row_sha256"], note_sha256=note["note_sha256"],
                           source_sender_cost=note["source_sender_cost"], budget=ledger.snapshot(),
                           manifest_sha256=manifest_sha256, model=model, runtime=runtime)
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
                out.flush()
                print(job["job_id"], row["status"], row["passed"], ledger.calls, ledger.consumed_tokens, flush=True)
                if ledger.failure or row["status"] == "agent_runtime_error" or row.get("cleanup_error"):
                    raise RuntimeError("Recorded replay infrastructure failure")
                if ledger.calls > job["max_model_calls"]:
                    raise RuntimeError("Replay calls exceeded the frozen scheduling bound")


def analyze(directory, manifest):
    rows = [json.loads(line) for line in (directory / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    expected_jobs = {job["job_id"] for job in manifest["jobs"]}
    if len(rows) != 4 or {row["job_id"] for row in rows} != expected_jobs:
        raise ValueError("Analysis requires the four distinct frozen receiver replays")
    notes = {note["case"]: note for note in manifest["notes"]}
    details = []
    for row in rows:
        note = notes[row["case"]]
        budget = row["budget"]
        if row["manifest_sha256"] != digest((directory / "manifest.json").read_bytes()):
            raise ValueError("Saved replay uses another manifest")
        if row["note_sha256"] != note["note_sha256"] or row["source_job_id"] != note["source_job_id"]:
            raise ValueError("Saved replay does not use the frozen note source")
        observations = [event for event in row["session_events"] if event["event"] == "observe"]
        if observations and observations[0]["messages"] != note["first_receiver_messages"]:
            raise ValueError("Replay first observation differs from source receiver input")
        if budget["consumed_tokens"] != sum(record.get("charged_tokens") or 0 for record in budget["records"]):
            raise ValueError("Replay token accounting mismatch")
        if budget["calls"] != sum(bool(record["dispatched"]) for record in budget["records"]):
            raise ValueError("Replay call accounting mismatch")
        for call in row["model_calls"]:
            record = budget["records"][call["ledger_attempt"] - 1]
            if call["actor"] != "receiver":
                raise ValueError("Sender generation found in receiver-only replay")
            if call["status"] == "completed" and (call["raw"] != record["text"] or call["usage"] != record["usage"]):
                raise ValueError("Replay generation and budget records disagree")
        terminal = row.get("terminal", {})
        details.append({"case": row["case"], "world": row["world"], "receiver": row["receiver"],
                        "status": row["status"], "passed": row["passed"],
                        "format_valid": terminal.get("format_valid"),
                        "correct_fields": terminal.get("correct_fields", {}),
                        "wrong_fields": [key for key, value in terminal.get("correct_fields", {}).items() if not value],
                        "calls": budget["calls"], "tokens": budget["consumed_tokens"],
                        "usage_complete": budget["usage_complete"],
                        "length_stops": sum(bool(record.get("length_exhausted")) for record in budget["records"]),
                        "source_sender_cost": note["source_sender_cost"],
                        "source_autogen_correct_fields": note["source_autogen_terminal"]["correct_fields"]})
    paired = []
    for receiver in RECEIVERS:
        worlds = [row for row in details if row["receiver"] == receiver]
        paired.append({"receiver": receiver, "passed": sum(row["passed"] for row in worlds),
                       "both_worlds_pass": all(row["passed"] for row in worlds),
                       "both_worlds_correct_fields": {field: all(row["correct_fields"].get(field, False) for row in worlds)
                           for field in sorted(set().union(*(row["correct_fields"] for row in worlds)))},
                       "calls": sum(row["calls"] for row in worlds), "tokens": sum(row["tokens"] for row in worlds)})
    summary = {"scope": manifest["scope"], "episodes": 4, "source_file_sha256": manifest["source_file_sha256"],
               "calls": sum(row["calls"] for row in details), "tokens": sum(row["tokens"] for row in details),
               "source_sender_costs_already_in_main": [note["source_sender_cost"] for note in manifest["notes"]],
               "paired": paired, "details": details}
    (directory / "verification.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["**相同交接笔记的接收阶段复演**", "",
             "这组事后诊断固定主实验reference→AutoGen产生的两个世界笔记，分别交给smolagents和AutoGen。"
             "每世界的首轮公开消息已逐字核对，之后仅递交相同的后缀事件和原终问。", "",
             "| 世界 | 接收方 | 运行状态 | 终答格式 | 严格通过 | 错误字段 | 调用 | token |", "|---|---|---|---|---|---|---:|---:|"]
    for row in sorted(details, key=lambda item: (item["world"], item["receiver"])):
        lines.append(f"| {row['world']} | {row['receiver']} | {row['status']} | {row['format_valid']} | {row['passed']} | "
                     f"{', '.join(row['wrong_fields']) or '—'} | {row['calls']} | {row['tokens']} |")
    lines += ["", f"本次接收阶段共{summary['calls']}次生成、{summary['tokens']:,}个输入加输出token。"
              "原发送方的成本已计入主50实例，保存在verification.json供查阅，本次新增成本只累计接收方。", "",
              "两种接收策略拿到相同笔记和后续环境事件，但内部生成量、消息组织和自身回答可以不同。"
              "每个配置单次运行，结果用于定位接收行为和复现差异，两个世界的完整通过与逐字段双边结果见verification.json。", "",
              "该诊断在发现主实验的发送笔记不一致后增加，独立于主50实例统计。"]
    (directory / "results.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({key: summary[key] for key in ("episodes", "calls", "tokens", "paired")}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("freeze", "run", "analyze"))
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.action == "freeze":
        args.out.mkdir(parents=True, exist_ok=True)
        manifest = manifest_for(args.out, args.source)
        freeze(args.out / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
        print(json.dumps({"episodes": len(manifest["jobs"]), "max_model_calls": manifest["max_model_calls"],
                          "first_observations_match_source": True}))
    elif args.action == "run":
        run(args.out, load_manifest(args.out), args.dry_run)
    else:
        analyze(args.out, load_manifest(args.out))


if __name__ == "__main__":
    main()
