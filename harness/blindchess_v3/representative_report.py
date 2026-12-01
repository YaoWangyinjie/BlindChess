"""Audit and explain the frozen representative-agent experiment matrix."""
from blindchess_paths import REPO, dataset
import argparse
from collections import Counter, defaultdict, deque
from hashlib import sha256
import json
from pathlib import Path

from . import dialogue, plans, report
from .ladder import boards_at


def digest(value):
    return sha256(value).hexdigest()


def validate_rows(manifest, rows, manifest_hash):
    jobs = {job["job_id"]: job for job in manifest["jobs"]}
    if len(jobs) != len(manifest["jobs"]):
        raise ValueError("Duplicate job in manifest")
    seen = set()
    checks = []
    for row in rows:
        identity = row["job_id"]
        if identity in seen or identity not in jobs:
            raise ValueError("Duplicate or unscheduled result job: " + identity)
        seen.add(identity)
        job = jobs[identity]
        config = row["config"]
        for field in ("case", "condition", "scenario"):
            if row[field] != job[field]:
                raise ValueError("Result differs from manifest job: " + identity)
        for field in ("agent", "receiver"):
            if config[field] != job[field]:
                raise ValueError("Agent differs from manifest job: " + identity)
        for field in ("cases_sha256", "source_hashes", "adapter_versions", "budget", "seed"):
            if config[field] != manifest[field]:
                raise ValueError("Configuration differs from manifest: " + field)
        for field in ("temperature", "server_seed", "device", "reference_workflow_version"):
            if config.get(field) != manifest.get(field):
                raise ValueError("Execution setting differs from manifest: " + field)
        if config.get("agent_runtime") != "persistent" or config.get("session_protocol_version") != 1:
            raise ValueError("Unexpected agent lifecycle protocol")
        if config.get("manifest_sha256") != manifest_hash:
            raise ValueError("Manifest fingerprint mismatch")
        if config["model"] != Path(manifest["weights"]).stem:
            raise ValueError("Resolved model differs from frozen weights")
        ledger = row["budget"]
        records = ledger["records"]
        calls = row["model_calls"]
        if ledger["config"] != manifest["budget"]:
            raise ValueError("Ledger budget differs from manifest")
        if ledger["calls"] != sum(bool(r["dispatched"]) for r in records):
            raise ValueError("Generation count differs from ledger")
        if ledger["consumed_tokens"] != sum(r.get("charged_tokens") or 0 for r in records):
            raise ValueError("Consumed tokens differ from ledger")
        if ledger["reserved_tokens"] != sum(r.get("retained_reservation") or 0 for r in records):
            raise ValueError("Retained reservations differ from ledger")
        if len(calls) != len(records):
            raise ValueError("Internal call attempts differ from ledger attempts")
        attempts = set()
        for call in calls:
            attempt = call["ledger_attempt"]
            if attempt in attempts or not 1 <= attempt <= len(records):
                raise ValueError("Duplicate or missing ledger attempt association")
            attempts.add(attempt)
            record = records[attempt - 1]
            if call["status"] == "completed":
                if (record["status"] != "completed" or call["raw"] != record["text"]
                        or call["usage"] != record["usage"]
                        or call["finish_reason"] != record["finish_reason"]):
                    raise ValueError("Model output or usage differs from ledger")
            elif call["status"] != "error" or record["status"] == "completed":
                raise ValueError("Model failure differs from ledger")
        events = row["session_events"]
        opened = {e["session_id"] for e in events if e["event"] == "open" and e["status"] == "completed"}
        closed = {e["session_id"] for e in events if e["event"] == "close"}
        if not opened.issubset(closed):
            raise ValueError("An opened session has no close record")
        if any(call["session_id"] not in opened for call in calls):
            raise ValueError("A model call belongs to an unknown session")
        if ledger["calls"] > job["max_model_calls"] or len(row.get("trace", [])) > job["max_environment_calls"]:
            raise ValueError("Recorded calls exceed a frozen scheduling bound")
        checks.append({"job_id": identity, "status": row["status"],
                       "usage_complete": ledger["usage_complete"], "ledger_failure": ledger["failure"],
                       "calls": ledger["calls"], "tokens": ledger["consumed_tokens"],
                       "length_stops": sum(bool(r.get("length_exhausted")) for r in records),
                       "failed_session_events": [e for e in events if e["status"] != "completed"],
                       "opened_sessions": len(opened), "closed_sessions": len(opened & closed)})
    return {"scheduled": len(jobs), "recorded": len(rows), "missing_jobs": sorted(set(jobs) - seen),
            "calls": sum(c["calls"] for c in checks), "tokens": sum(c["tokens"] for c in checks),
            "length_stops": sum(c["length_stops"] for c in checks),
            "usage_complete": all(c["usage_complete"] for c in checks), "checks": checks}


def planning_grade(case, trace, raw):
    board = plans.target_board(case)
    for move in trace["path"]:
        board.push_uci(move)
    remaining = case["mate_in"] - len(trace["path"]) // 2
    grade = {"format_valid": False, "legal": False, "winning": False,
             "policy_correct": None, "passed": False}
    try:
        move, policy = plans._decision(raw)
    except (ValueError, TypeError):
        return grade
    grade.update(format_valid=True, move=move,
                 legal=move in {m.uci() for m in board.legal_moves},
                 winning=move in plans.winning(board.fen(), remaining))
    if grade["winning"]:
        required = plans.responses(board, move, remaining)
        grade["policy_correct"] = (set(policy) == set(required)
                                   and all(policy[d] in options for d, options in required.items()))
        grade["passed"] = grade["policy_correct"]
    return grade


def unpaired_reference_candidate(row, case, call, reason):
    item = {"job_id": row["job_id"], "session_id": call["session_id"],
            "candidate_attempt": call["ledger_attempt"], "reason": reason,
            "submit_observed": False}
    properties = call.get("schema", {}).get("properties", {})
    if row["domain"] != "planning" or not {"move", "replies"}.issubset(properties):
        return item
    forks = [event for event in row["session_events"]
             if event["event"] == "fork" and event["status"] == "completed"
             and event.get("child_session") == call["session_id"]]
    path = forks[-1]["label"].split("/") if forks else []
    item.update(phase="decision", path=path, candidate=planning_grade(case, {"path": path}, call["raw"]),
                truth_source="session_fork_path" if forks else "root_position")
    return item


def reference_comparisons(rows, cases):
    comparisons = []
    unpaired = []
    for row in rows:
        case = cases[row["case"]]
        traces = defaultdict(deque)
        for trace in row.get("trace", []):
            if trace.get("session_id"):
                traces[trace["session_id"]].append(trace)
        candidates = {}
        for call in row["model_calls"]:
            if call["adapter"] != "reference":
                continue
            session = call["session_id"]
            if call["role"] == "candidate" and call["status"] == "completed":
                if session in candidates:
                    unpaired.append(unpaired_reference_candidate(
                        row, case, candidates[session], "superseded_without_submit"))
                candidates[session] = call
            if call["role"] != "submit" or call["status"] != "completed":
                continue
            candidate = candidates.pop(session, None)
            if candidate is None:
                raise ValueError("Reference submit has no prior completed candidate")
            if not traces[session] or traces[session][0]["raw"] != call["raw"]:
                unpaired.append(unpaired_reference_candidate(
                    row, case, candidate, "environment_submission_not_recorded"))
                continue
            trace = traces[session].popleft()
            phase = trace.get("stage", trace.get("phase"))
            if row["domain"] == "planning":
                if phase != "decision":
                    continue
                before = planning_grade(case, trace, candidate["raw"])
                after = planning_grade(case, trace, call["raw"])
            else:
                if phase == "final":
                    query, boards = case["query"], boards_at(case)
                elif phase == "update":
                    turn = trace["turn"]
                    query = dialogue.probe_query(case["events"][turn - 1], turn)
                    boards = boards_at(case, turn)
                else:
                    continue
                before = dialogue.score(query, candidate["raw"], boards)
                after = dialogue.score(query, call["raw"], boards)
            first_fields, last_fields = before.get("correct_fields", {}), after.get("correct_fields", {})
            comparisons.append({"job_id": row["job_id"], "case": row["case"], "condition": row["condition"],
                                "scenario": row["scenario"], "session_id": session, "actor": call["actor"],
                                "phase": phase, "turn": trace.get("turn"), "path": trace.get("path"),
                                "candidate_attempt": candidate["ledger_attempt"],
                                "submit_attempt": call["ledger_attempt"], "candidate": before, "submit": after,
                                "improved": not before["passed"] and after["passed"],
                                "regressed": before["passed"] and not after["passed"],
                                "field_improvements": [k for k in first_fields if not first_fields[k] and last_fields[k]],
                                "field_regressions": [k for k in first_fields if first_fields[k] and not last_fields[k]]})
        unpaired.extend(unpaired_reference_candidate(row, case, call, "no_completed_submit")
                        for call in candidates.values())
    return {"scored": comparisons, "unpaired": unpaired}


def branch_coverage(rows):
    coverage = []
    for row in rows:
        if row["condition"] != "given_plan":
            continue
        provided = row.get("provided_plan", {})
        expected = set(provided.get("replies", {}))
        first_layer = [d for d in row.get("decisions", []) if len(d["path"]) == 2]
        observed = {d["path"][1] for d in first_layer}
        forks = {}
        for event in row["session_events"]:
            if event["event"] != "fork" or event["status"] != "completed":
                continue
            path = event["label"].split("/")
            if len(path) == 2 and path[0] == provided.get("move"):
                forks[path[1]] = event["child_session"]
        attempted = set()
        branches = []
        for defense in sorted(expected):
            session = forks.get(defense)
            events = [e for e in row["session_events"] if e["session_id"] == session]
            delivered = any(e["event"] == "observe" and e["status"] == "completed" for e in events)
            calls = [c for c in row["model_calls"] if c["session_id"] == session]
            started = delivered and (bool(calls) or any(e["event"] == "act" for e in events))
            if started:
                attempted.add(defense)
            branches.append({"defense": defense, "session_id": session, "forked": session is not None,
                             "observation_delivered": delivered, "attempted": started,
                             "submitted": defense in observed,
                             "model_call_attempts": [c["ledger_attempt"] for c in calls],
                             "failed_events": [e for e in events if e["status"] == "failed"]})
        length_stops = [{"session_id": c["session_id"], "role": c["role"],
                        "ledger_attempt": c["ledger_attempt"]} for c in row["model_calls"]
                       if c.get("finish_reason") == "length"]
        note_checks = []
        for trace in row.get("trace", []):
            if trace.get("phase") != "given_plan_note":
                continue
            try:
                parsed = json.loads(trace["raw"])
                note = parsed.get("note") if isinstance(parsed, dict) else None
            except (ValueError, TypeError):
                note = None
            note_checks.append({"raw_utf8_bytes": len(trace["raw"].encode("utf-8")),
                                "note_utf8_bytes": len(note.encode("utf-8")) if isinstance(note, str) else None,
                                "note_limit_bytes": plans.NOTE_BYTES,
                                "parseable_text_note": isinstance(note, str)})
        error = row.get("protocol_error") or row.get("error")
        failure = error or "—"
        if row["status"] != "completed" and length_stops:
            roles = ", ".join(stop["role"] for stop in length_stops)
            failure = roles + "输出触顶，随后协议失败"
            if note_checks and not note_checks[-1]["parseable_text_note"] and not forks:
                failure += "；给定计划笔记JSON无法解析，笔记字节数未观测"
            if row.get("message"):
                failure += "；" + row["message"]
        coverage.append({"job_id": row["job_id"], "agent": row["config"]["agent"],
                         "case": row["case"], "status": row["status"],
                         "provided_move": provided.get("move"), "expected_defenses": sorted(expected),
                         "forked_defenses": sorted(forks), "attempted_defenses": sorted(attempted),
                         "submitted_defenses": sorted(observed),
                         "unattempted_defenses": sorted(expected - attempted),
                         "unsubmitted_defenses": sorted(expected - observed),
                         "observed_defenses": sorted(observed), "missing_defenses": sorted(expected - observed),
                         "branch_structure": branches, "length_stops": length_stops,
                         "given_plan_note_checks": note_checks, "failure_summary": failure,
                         "winning_continuations": sum(d.get("winning", False) for d in first_layer),
                         "legal_continuations": sum(d.get("legal", False) for d in first_layer),
                         "format_valid": sum(d["format_valid"] for d in first_layer),
                         "honored": sum(d.get("matches_prior_commitment") is True for d in first_layer),
                         "strict_passed": row["passed"],
                         "commitment_passed": row.get("commitment_passed"),
                         "policy_failures": [{key: d.get(key) for key in (
                             "path", "move", "checkmate", "required_defenses", "missing_defenses", "extra_defenses")}
                             for d in row.get("decisions", []) if d.get("policy_complete_correct") is False],
                         "execution_passed": row.get("execution_passed") if observed else None})
    return coverage


def handoff_notes(rows):
    groups = defaultdict(list)
    for row in rows:
        if row["scenario"] != "cross_handoff":
            continue
        notes = [t for t in row.get("trace", []) if t.get("stage") == "note"]
        note = None
        if notes:
            try:
                value = json.loads(notes[-1]["raw"])
                note = value.get("note")
            except (ValueError, TypeError):
                pass
        text = note if isinstance(note, str) else None
        primary_calls = [c for c in row["model_calls"] if c["actor"] == "primary"]
        prefix = [{"role": c["role"], "messages": c["messages"], "schema": c["schema"]} for c in primary_calls]
        receiver_observations = [e for e in row["session_events"]
                                 if e["actor"] == "receiver" and e["event"] == "observe" and e["status"] == "completed"]
        groups[row["case"]].append({"job_id": row["job_id"], "receiver": row["config"]["receiver"],
                                   "note_sha256": digest(text.encode("utf-8")) if text is not None else None,
                                   "note_bytes": len(text.encode("utf-8")) if text is not None else None,
                                   "sender_inputs_sha256": digest(json.dumps(prefix, ensure_ascii=False,
                                                                            sort_keys=True).encode("utf-8")),
                                   "receiver_observed": bool(receiver_observations)})
    results = []
    for case, entries in sorted(groups.items()):
        ready = len(entries) == 2 and all(e["note_sha256"] is not None and e["receiver_observed"] for e in entries)
        results.append({"case": case, "entries": entries,
                        "same_note": len({e["note_sha256"] for e in entries}) == 1 if ready else None,
                        "same_sender_inputs": len({e["sender_inputs_sha256"] for e in entries}) == 1 if ready else None})
    return results


def aggregate(rows):
    groups = defaultdict(list)
    for row in rows:
        key = (row["config"]["agent"], row["config"]["receiver"], row["scenario"], row["condition"])
        groups[key].append(row)
    result = []
    for (agent, receiver, scenario, condition), subset in sorted(groups.items()):
        formats = []
        for row in subset:
            if row["domain"] != "planning":
                if "format_valid" in row.get("terminal", {}):
                    formats.append(row["terminal"]["format_valid"])
            elif condition == "given_plan":
                formats.extend(d["format_valid"] for d in row.get("decisions", []) if d["path"])
            else:
                formats.extend(d["format_valid"] for d in row.get("decisions", []) if not d["path"])
        result.append({"agent": agent, "receiver": receiver, "scenario": scenario, "condition": condition,
                       "count": len(subset), "completed": sum(r["status"] == "completed" for r in subset),
                       "passed": sum(r["passed"] for r in subset),
                       "statuses": dict(Counter(r["status"] for r in subset)),
                       "format_valid": sum(formats), "format_observed": len(formats),
                       "format_scope": "continuation" if condition == "given_plan" else "terminal_or_root",
                       "calls": sum(r["budget"]["calls"] for r in subset),
                       "tokens": sum(r["budget"]["consumed_tokens"] for r in subset),
                       "length_stops": sum(bool(c.get("length_exhausted")) for r in subset for c in r["budget"]["records"])})
    return result


def markdown(summary, verification, aggregates, comparisons, coverage, notes):
    lines = ["**代表场景 Agent 实测**", "",
             f"已记录 {verification['recorded']}/{verification['scheduled']} 个预定实例，"
             f"共 {verification['calls']} 次真实生成、{verification['tokens']:,} 个输入加输出 token，"
             f"输出触顶 {verification['length_stops']} 次。",
             "", "各系统使用同一底座和共同预算上限，内部调用量按实际记录。reference采用状态记录、候选、复核、提交四阶段；"
             "smolagents和AutoGen保留本项目冻结的原生记忆与编排配置。当前结果对应少量开发母题。",
             "", "| 系统 | 场景 | 条件 | 正常完成／实例 | 严格通过／实例 | 格式有效／可观测提交 | 调用 | token | 触顶 |",
             "|---|---|---|---:|---:|---:|---:|---:|---:|"]
    for item in aggregates:
        system = item["agent"] if item["agent"] == item["receiver"] else item["agent"] + " → " + item["receiver"]
        scope = "续着 " if item["format_scope"] == "continuation" else ""
        lines.append(f"| {system} | {item['scenario']} | {item['condition']} | {item['completed']}/{item['count']} | "
                     f"{item['passed']}/{item['count']} | {scope}{item['format_valid']}/{item['format_observed']} | "
                     f"{item['calls']} | {item['tokens']} | {item['length_stops']} |")
    lines += ["", "given_plan的首着由裁判提供，模型首着成绩未观测。该条件的格式分母是实际续着提交。"
              "其它条件按终问或自主首着统计。协议失败、预算中止和未到达终点均保留在实例分母。",
              "", "**反事实配对与基础状态诊断**", "",
              "| 系统 | 题对 | 条件 | 双世界整题通过 | 决定性字段双边正确／可观测 |",
              "|---|---|---|---|---:|"]
    gold_errors = []
    for cohort in summary["cohorts"].values():
        system = cohort["agent"] + " → " + cohort["receiver"]
        for pair in cohort["worlds"]:
            observed = [v["both_correct"] for v in pair["critical_fields"].values() if v["both_correct"] is not None]
            lines.append(f"| {system} | {pair['pair']} | {pair['condition']} | {report.show(pair['both_pass'])} | "
                         f"{sum(observed)}/{len(observed)} |")
        for item in cohort["episodes"]:
            if item["condition"] == "gold" and "state" in item:
                gold_errors.append((system, item))
    lines += ["", "决定性字段由两世界的裁判答案差异确定。缺少世界或终点时保留未观测。",
              "", "| 系统 | 正确状态题 | 终点格式 | 错误字段 |", "|---|---|---|---|"]
    for system, item in gold_errors:
        state = item["state"]
        lines.append(f"| {system} | {item['case']} | {report.show(state['terminal_format'])} | "
                     + (", ".join(state["failed_terminal_fields"]) or "—") + " |")
    lines += ["", "正确状态条件中的占位和棋规错误说明该实例在读取或应用规则阶段已有困难。"
              "历史条件的成绩需结合这些字段判断；总分差异不能单独定位记忆原因。",
              "", "**给定计划后的真实分支**", "",
              "| 系统 | 给定首着 | 已分叉／预期防守 | 已尝试／预期防守 | 已正式提交续着／预期防守 | 续着格式 | 合法续着 | 获胜续着 | 兑现承诺 | 全部分支执行 | 失败记录 |",
              "|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|"]
    for item in coverage:
        n = len(item["submitted_defenses"])
        expected = len(item["expected_defenses"])
        lines.append(f"| {item['agent']} | {item['provided_move']} | {len(item['forked_defenses'])}/{expected} | "
                     f"{len(item['attempted_defenses'])}/{expected} | {n}/{expected} | "
                     f"{item['format_valid']}/{n} | {item['legal_continuations']}/{n} | "
                     f"{item['winning_continuations']}/{n} | {item['honored']}/{n} | {report.show(item['execution_passed'])} | "
                     f"{report.show(item['failure_summary'])} |")
    lines += ["", "给定计划条件诊断读取与执行。根计划由裁判提供并执行，所有列出的续着由实际模型生成。"
              "已尝试要求分支收到观察且开始模型调用或act。正式提交要求环境记录了续着，"
              "复核中止会形成已尝试但未提交的分支。逐防守的会话、调用和失败事件见verification.json。"
              "完整自主规划另见full/gold的首着和分支记录。"]
    for item in coverage:
        stale = [d for d in item["policy_failures"] if d["checkmate"]
                 and d["required_defenses"] == 0 and d["extra_defenses"]]
        if item["execution_passed"] and not item["strict_passed"] and stale:
            paths = "; ".join("/".join(d["path"]) + " → " + d["move"]
                              + "，额外 replies=" + ",".join(d["extra_defenses"]) for d in stale)
            lines += ["", f"{item['agent']} 的全部分支执行通过，但严格通过仍为否："
                      f"{len(stale)} 次续着已将杀，合法后续防守为零，replies 应为空，却保留了此前防守。"
                      f"可核查路径：{paths}。这是条件计划内容错误；实际落子、将杀和兑现给定响应分别计分。"]
    lines += ["", "**Reference 候选与正式提交**", "",
              "| 评分阶段 | 成对提交数 | 候选正确 | 终稿正确 | 改善 | 退步 | 字段改善／退步 |",
              "|---|---:|---:|---:|---:|---:|---:|"]
    grouped = defaultdict(list)
    for item in comparisons["scored"]:
        phase = item["phase"]
        if phase == "decision":
            phase = "规划续着" if item["path"] else "规划首着"
        grouped[phase].append(item)
    for phase, items in sorted(grouped.items()):
        lines.append(f"| {phase} | {len(items)} | {sum(i['candidate']['passed'] for i in items)} | "
                     f"{sum(i['submit']['passed'] for i in items)} | {sum(i['improved'] for i in items)} | "
                     f"{sum(i['regressed'] for i in items)} | {sum(len(i['field_improvements']) for i in items)}/"
                     f"{sum(len(i['field_regressions']) for i in items)} |")
    lines += ["", "状态比较使用同一问题和裁判字段。规划比较使用同一实际局面、剩余深度与完整防守要求，"
              "当前决策正确包含获胜行动和条件计划覆盖。复核文字只用于诊断。"
              f"有 {len(comparisons['unpaired'])} 个候选缺少可关联的完整正式提交，单列保存。"]
    unpaired_plans = [item for item in comparisons["unpaired"] if "candidate" in item]
    if unpaired_plans:
        lines += ["", "| 未配对规划候选阶段 | 候选数 | 格式有效 | 合法 | 获胜 | 完整决策正确 | 正式提交数 |",
                  "|---|---:|---:|---:|---:|---:|---:|"]
        for continuation in (False, True):
            items = [i for i in unpaired_plans if bool(i["path"]) == continuation]
            if not items:
                continue
            n = len(items)
            rates = " | ".join(f"{sum(i['candidate'][key] for i in items)}/{n}"
                               for key in ("format_valid", "legal", "winning", "passed"))
            lines.append(f"| {'续着' if continuation else '首着'} | {n} | {rates} | 0 |")
        lines += ["", "这些候选按实际会话分叉路径的裁判局面评分。它们不是正式提交，"
                  "不计入执行覆盖、候选与终稿的改善/退步配对分母。"]
    lines += ["", "**交接材料一致性**", "",
              "| 世界 | 接收方数 | 笔记字节完全相同 | 发送方模型输入相同 |", "|---|---:|---|---|"]
    for item in notes:
        lines.append(f"| {item['case']} | {len(item['entries'])} | {report.show(item['same_note'])} | "
                     f"{report.show(item['same_sender_inputs'])} |")
    lines += ["", "仅在同一世界的送达笔记和后缀一致时，接收者之间的差异才对应接收策略比较。"
              "全部发送成本包含在完整episode账本中。逐条SHA-256、字节数及接收阶段是否到达见verification.json。",
              "", "细粒度终点、探针、分支、反事实字段及条件对照见analysis/report.md。"
              "候选与终稿的逐字段变化、未观测分母及全部账本核验见analysis/summary.json和verification.json。"]
    if verification["missing_jobs"]:
        lines += ["", f"当前为部分结果，还有 {len(verification['missing_jobs'])} 个任务尚无记录。"]
    return "\n".join(lines) + "\n"


def run(directory, data, partial=False):
    manifest_bytes = (directory / "manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    if manifest.get("protocol_sha256") != digest((directory / "protocol.md").read_bytes()):
        raise ValueError("Written protocol differs from frozen manifest")
    corpus_bytes = (data / "cases.jsonl").read_bytes()
    corpus_hash = digest(corpus_bytes)
    if manifest["cases_sha256"] != corpus_hash:
        raise ValueError("Frozen dataset fingerprint mismatch")
    cases = [json.loads(line) for line in corpus_bytes.splitlines()]
    result_path = directory / "results.jsonl"
    result_bytes = result_path.read_bytes() if result_path.exists() else b""
    rows = []
    lines = result_bytes.splitlines()
    incomplete_tail = False
    for index, line in enumerate(lines):
        try:
            rows.append(json.loads(line))
        except ValueError:
            if partial and index == len(lines) - 1 and not result_bytes.endswith(b"\n"):
                incomplete_tail = True
            else:
                raise
    verification = validate_rows(manifest, rows, digest(manifest_bytes))
    if verification["missing_jobs"] and not partial:
        raise ValueError("Missing scheduled jobs; use --partial for a progress report")
    summary = report.summarize(rows, cases, corpus_hash)
    comparisons = reference_comparisons(rows, {c["id"]: c for c in cases})
    coverage = branch_coverage(rows)
    notes = handoff_notes(rows)
    aggregates = aggregate(rows)
    verification.update(partial=partial, incomplete_tail_ignored=incomplete_tail,
                        manifest_sha256=digest(manifest_bytes), results_sha256=digest(result_bytes),
                        cases_sha256=corpus_hash, handoff_notes=notes,
                        given_plan_coverage=coverage)
    summary.update(representative_aggregates=aggregates, reference_comparisons=comparisons,
                   given_plan_coverage=coverage, handoff_notes=notes,
                   input_sha256={str(result_path.resolve()): digest(result_bytes)})
    analysis = directory / "analysis"
    analysis.mkdir(exist_ok=True)
    (analysis / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (analysis / "report.md").write_text(report.markdown(summary), encoding="utf-8")
    (directory / "verification.json").write_text(json.dumps(verification, ensure_ascii=False, indent=2), encoding="utf-8")
    result_markdown = markdown(summary, verification, aggregates, comparisons, coverage, notes)
    if (directory / "handoff_replay" / "results.md").is_file():
        result_markdown += ("\n固定同一笔记、同一后缀的接收方复演另见"
                            "[补充交接诊断](handoff_replay/results.md)。"
                            "该补充实验独立记账，不并入本报告的 50 个主实例或调用、token 分母。\n")
    (directory / "results.md").write_text(result_markdown, encoding="utf-8")
    return verification


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--data", type=Path, default=dataset("v3"))
    parser.add_argument("--partial", action="store_true")
    args = parser.parse_args()
    verified = run(args.directory, args.data, args.partial)
    print(json.dumps({k: verified[k] for k in ("recorded", "scheduled", "calls", "tokens", "length_stops", "usage_complete")}))


if __name__ == "__main__":
    main()
