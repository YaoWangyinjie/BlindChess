"""Per-case diagnostic analysis and preregistered gates for two local Qwen runs.

This analyzes submitted text and public actions, not hidden model reasoning.
No LLM judge, semantic repair, model inference, or automatic causal attribution.
"""
from blindchess_paths import REPO, dataset
import argparse
from collections import Counter, defaultdict
import csv
from hashlib import sha256
import json
from pathlib import Path
import re

import chess

from .core import diagnostic_object, gold_answer, replay, strict_object
from .planning import grade_plan, solve_mate_in_two

ROOT = Path(__file__).resolve().parent
CONDITIONS = ("gold", "short", "full")
LABELS = {"q3": "Qwen3-4B-Instruct-2507 Q4_K_M", "q25": "Qwen2.5-7B-Instruct Q4_K_M"}


def read_jsonl(path):
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def submission(record):
    return next((turn.get("answer", "") for turn in record.get("turns", []) if turn["phase"] == "submit"), "")


def differences(actual, expected, prefix=""):
    """Preserve wrong fields and types; never coerce 0/1 into booleans."""
    if isinstance(expected, dict) and isinstance(actual, dict):
        result = []
        for key in sorted(set(actual) | set(expected)):
            path = f"{prefix}.{key}" if prefix else key
            if key not in actual:
                result.append({"field": path, "actual": "<missing>", "expected": expected[key], "issue": "missing_key"})
            elif key not in expected:
                result.append({"field": path, "actual": actual[key], "expected": "<absent>", "issue": "extra_key"})
            else:
                result.extend(differences(actual[key], expected[key], path))
        return result
    if type(actual) is not type(expected) or actual != expected:
        return [{"field": prefix, "actual": actual, "expected": expected,
                 "issue": "type_mismatch" if type(actual) is not type(expected) else "value_mismatch"}]
    return []


def interpretable_state_field(field, value):
    """Invalid placeholders are format evidence, not asserted board contents."""
    if field.startswith("pieces."):
        return isinstance(value, str) and len(value) == 1 and value in "KQRBNPkqrbnp."
    if field.startswith("legal."):
        return type(value) is bool
    if field == "turn":
        return value in ("white", "black")
    if field == "castling":
        return isinstance(value, str) and (value == "-" or bool(value) and re.fullmatch(r"K?Q?k?q?", value) is not None)
    if field == "ep_square":
        return isinstance(value, str) and value in {*chess.SQUARE_NAMES, "-"}
    return False


def last_authoritative_updates(case):
    """Which formal event last changed a queried fact, not when model forgot it."""
    if case["query"]["kind"] != "state":
        return {}
    game = case["query"]["game"]
    board = chess.Board(case["initial_fens"][game])
    last = {}
    for event in case["events"]:
        if event["game"] != game or event["kind"] != "COMMIT":
            continue
        for uci in event["moves"]:
            before = board.copy()
            board.push_uci(uci)
            for square in chess.SQUARES:
                if before.piece_at(square) != board.piece_at(square):
                    last["pieces." + chess.square_name(square)] = event["id"]
            last["turn"] = event["id"]
            if before.castling_xfen() != board.castling_xfen():
                last["castling"] = event["id"]
            if before.ep_square != board.ep_square:
                last["ep_square"] = event["id"]
    return last


def requested_field_scores(case, value, parse_mode="strict"):
    """Report-only partial credit on requested keys, never repairing strict scores.

    A unique object with missing keys is assessable: absent requested fields get
    zero. Invalid/duplicate JSON is unassessable and excluded with coverage shown.
    Extra keys remain format errors but cannot enlarge the requested denominator.
    """
    truth = gold_answer(case)
    assessable = isinstance(value, dict)
    groups = {"pieces": truth.get("pieces", {}), "legal": truth.get("legal", {}),
              "metadata": {key: val for key, val in truth.items() if key not in {"pieces", "legal"}}}
    result = {"assessable": assessable, "parse_mode": parse_mode if assessable else "unassessable"}
    for group, expected in groups.items():
        actual = value if group == "metadata" else value.get(group, {}) if assessable else {}
        if not isinstance(actual, dict):
            actual = {}
        correct = sum(key in actual and type(actual[key]) is type(wanted) and actual[key] == wanted
                      for key, wanted in expected.items()) if assessable else None
        result[group] = {"correct": correct, "expected": len(expected)}
    return result


def inspect_record(case, record):
    if record is None:
        return {"available": False, "passed": False, "labels": ["missing"], "explanation": "尚无记录"}
    grade = record.get("grade", {})
    budget = record.get("budget", {})
    calls = budget.get("records", [])
    raw = submission(record)
    result = {"available": True, "status": record.get("status"), "passed": bool(record.get("passed")),
              "format_valid": grade.get("format_valid"), "probe_passed": grade.get("passed"),
              "raw_submission": raw, "excerpt": raw[:240], "labels": [], "field_errors": [],
              "first_observable_failure": None, "protocol_error": record.get("error_code"),
              "length_exhausted_calls": sum(bool(c.get("length_exhausted")) for c in calls),
              "calls": budget.get("calls", 0), "tokens": budget.get("consumed_tokens", 0),
              "usage_complete": bool(budget.get("usage_complete", False))}
    if record.get("status") == "runtime_error":
        result["labels"].append("runtime")
    if record.get("status") == "protocol_failure":
        result["labels"].append("protocol_or_budget")
    if not result["usage_complete"]:
        result["labels"].append("accounting_incomplete")
    if result["length_exhausted_calls"]:
        result["labels"].append("output_cap_reached")
    obj = None
    try:
        obj = strict_object(raw)
    except (ValueError, TypeError):
        try:
            obj = diagnostic_object(raw)
            result["fence_removed"] = True
        except (ValueError, TypeError):
            pass
    if grade and not grade.get("format_valid"):
        result["labels"].append("format")
        result["first_observable_failure"] = "submit"
    if case["query"]["kind"] == "state":
        result["content_diagnostic_passed"] = grade.get("content_passed", False)
        result["requested_field_scores"] = requested_field_scores(
            case, obj, "outer_fence" if result.get("fence_removed") else "strict")
        if obj is not None:
            updates = last_authoritative_updates(case)
            result["field_errors"] = differences(obj, gold_answer(case))
            for error in result["field_errors"]:
                error["last_authoritative_event"] = updates.get(error["field"], "initial_state_or_derived_rule")
                error["semantic_error_observable"] = (error["issue"] == "value_mismatch"
                                                        and interpretable_state_field(error["field"], error["actual"]))
            fields = [e["field"] for e in result["field_errors"] if e["semantic_error_observable"]]
            if any(f.startswith("pieces.") or f in {"turn", "castling", "ep_square"} for f in fields):
                result["labels"].append("state_output_error")
            if any(f.startswith("legal.") for f in fields):
                result["labels"].append("move_legality_error")
            if result["field_errors"]:
                result["first_observable_failure"] = "submit"
    elif case["query"]["kind"] == "plan":
        result["planning"] = {key: grade.get(key) for key in
                              ("first", "first_legal", "first_winning", "correct_defenses", "total_defenses",
                               "missing_defenses", "extra_defenses", "branch_correct")}
        result["execution_coverage"] = record.get("execution_coverage", 0)
        result["execution_total"] = record.get("execution_total_branches", 0)
        result["execution_failed_defenses"] = [b["defense"] for b in record.get("branches", []) if not b["grade"]["passed"]]
        if obj is not None:
            board = replay(case)[case["query"]["game"]]
            diagnostic = grade_plan(board, obj)
            result["content_diagnostic_passed"] = diagnostic["passed"]
            # A uniquely parsed first action is observable even if its replies
            # object has a schema error. Do not recover actions from invalid JSON.
            try:
                move = chess.Move.from_uci(obj.get("first", ""))
                legal = move in board.legal_moves
                winning = move.uci() in solve_mate_in_two(board) if legal else False
                result["first_action_diagnostic"] = {"first": move.uci(), "legal": legal, "winning": winning}
                if not grade.get("format_valid") and not winning:
                    result["labels"].append("nonwinning_first_move" if legal else "illegal_first_move")
            except (ValueError, TypeError, AttributeError):
                pass
        else:
            result["content_diagnostic_passed"] = False
        if grade.get("format_valid"):
            if not grade.get("first_legal"):
                result["labels"].append("illegal_first_move")
            elif not grade.get("first_winning"):
                result["labels"].append("nonwinning_first_move")
            elif not grade.get("passed"):
                result["labels"].append("conditional_plan_error")
            if not grade.get("passed"):
                result["first_observable_failure"] = "submit"
        if result["execution_failed_defenses"]:
            result["labels"].append("execution_error")
            result["first_observable_failure"] = result["first_observable_failure"] or "execute-" + result["execution_failed_defenses"][0]
    if result["passed"]:
        result["explanation"] = "严格通过"
    elif not result["available"]:
        result["explanation"] = "尚无结果"
    else:
        words = []
        if record.get("error_code"):
            words.append("协议/预算：" + record["error_code"])
        if record.get("error"):
            words.append(record["error"][:180])
        if "format" in result["labels"]:
            words.append("提交格式不合规" + ("，去外层围栏后内容正确" if result.get("content_diagnostic_passed") else ""))
            if grade.get("format_error"):
                words.append("格式判据：" + grade["format_error"])
        for error in result["field_errors"]:
            if error["issue"] == "extra_key":
                words.append(f"额外字段 {error['field']}（题目未请求；不据此判定棋子错误）")
            elif error["issue"] == "missing_key":
                words.append(f"缺少要求字段 {error['field']}")
            else:
                prefix = "字段值错误" if error["semantic_error_observable"] else "字段格式错误"
                words.append(f"{prefix}：{error['field']}={json.dumps(error['actual'], ensure_ascii=False)}，应为{json.dumps(error['expected'], ensure_ascii=False)}")
        plan = result.get("planning")
        if result.get("first_action_diagnostic") and not grade.get("format_valid"):
            first = result["first_action_diagnostic"]
            words.append(f"独立首着诊断（不修复格式/主分）：{first['first']}，合法={first['legal']}，达成强制目标={first['winning']}")
        if plan and grade.get("format_valid"):
            words.append(f"首着 {plan['first']}：合法={plan['first_legal']}，达成强制目标={plan['first_winning']}")
            if plan["first_winning"]:
                words.append(f"正确防守续着 {plan['correct_defenses']}/{plan['total_defenses']}，缺失={plan['missing_defenses']}，额外={plan['extra_defenses']}")
        if result.get("execution_failed_defenses"):
            words.append("实际执行失败防守：" + ",".join(result["execution_failed_defenses"]))
        if result["length_exhausted_calls"]:
            words.append(f"{result['length_exhausted_calls']} 次调用达到输出上限；不能仅据此认定上限是错误原因")
        result["explanation"] = "；".join(words) or "未严格通过，检查原始轨迹"
    return result


def metrics(records):
    graded = [r for r in records if "grade" in r]
    valid = [r for r in graded if r["grade"].get("format_valid")]
    return {"n": len(records), "passed": sum(bool(r.get("passed")) for r in records),
            "format_valid": len(valid), "format_attempted": len(graded),
            "semantic_correct_given_valid": sum(r["grade"].get("passed", False) for r in valid),
            "protocol_failures": dict(Counter(r.get("error_code") for r in records if r.get("status") == "protocol_failure")),
            "runtime_errors": sum(r.get("status") == "runtime_error" for r in records),
            "calls": sum(r.get("budget", {}).get("calls", 0) for r in records),
            "tokens": sum(r.get("budget", {}).get("consumed_tokens", 0) for r in records),
            "incomplete_accounting": sum(not r.get("budget", {}).get("usage_complete", False) for r in records),
            "length_exhausted_calls": sum(sum(bool(c.get("length_exhausted")) for c in r.get("budget", {}).get("records", [])) for r in records)}


def analyze_model(cases, calibration, baseline, expected_hash=None):
    expected = {c["id"] for c in cases}
    indexed = defaultdict(list)
    for r in baseline:
        indexed[(r["case"], r["condition"])].append(r)
    duplicates = [list(k) for k, v in indexed.items() if len(v) != 1]
    missing = [[case, condition] for case in sorted(expected) for condition in CONDITIONS if (case, condition) not in indexed]
    unexpected = [list(k) for k in indexed if k[0] not in expected or k[1] not in CONDITIONS]
    configuration_errors = []
    if expected_hash:
        if any(r.get("config", {}).get("cases_sha256") != expected_hash for r in baseline):
            configuration_errors.append("corpus_hash_mismatch")
        if any(r.get("agent") != "bare" for r in baseline + calibration):
            configuration_errors.append("not_bare_model")
        keys = ("protocol", "model", "weights", "budgets", "seed", "temperature", "compression_count",
                "live_plies", "communication_rounds", "packages", "source_hashes")
        signatures = {json.dumps({k: r.get("config", {}).get(k) for k in keys}, sort_keys=True) for r in baseline}
        if len(signatures) > 1:
            configuration_errors.append("mixed_baseline_configurations")
    complete = not duplicates and not missing and not unexpected and not configuration_errors and len(baseline) == len(cases) * 3
    calibration_ids = {r["case"] for r in calibration}
    cal_complete = len(calibration) == 20 and calibration_ids == {f"format-{i:02d}" for i in range(20)}
    cal_metrics = metrics(calibration)
    cal_gate = cal_complete and cal_metrics["passed"] >= 19 and not (
        cal_metrics["incomplete_accounting"] or cal_metrics["runtime_errors"] or cal_metrics["protocol_failures"])
    groups = {condition: metrics([r for r in baseline if r["condition"] == condition]) for condition in CONDITIONS}
    gates = {}
    for domain, selected in (("state", [c for c in cases if c["query"]["kind"] == "state"]),
                             ("planning", [c for c in cases if c["query"]["kind"] == "plan"])):
        ids = {c["id"] for c in selected}
        gold = [r for r in baseline if r["condition"] == "gold" and r["case"] in ids]
        counts = metrics(gold)
        counts["expected"] = len(ids)
        counts["threshold"] = .8
        counts["eligible"] = bool(complete and cal_gate and len(ids) >= 5 and len(gold) == len(ids)
                                   and counts["passed"] / len(ids) >= .8
                                   and not counts["incomplete_accounting"] and not counts["runtime_errors"]
                                   and not counts["protocol_failures"])
        gates[domain] = counts
    rows = []
    for case in cases:
        detail = {condition: inspect_record(case, indexed.get((case["id"], condition), [None])[0])
                  for condition in CONDITIONS}
        interpretation = []
        gold, short, full = (detail[c] for c in CONDITIONS)
        if gold["available"] and not gold["passed"]:
            semantic_labels = {"state_output_error", "move_legality_error", "illegal_first_move", "nonwinning_first_move"}.intersection(gold["labels"])
            if semantic_labels:
                interpretation.append("正确状态下已请求字段或可解析首着存在实质错误；即使同时有格式错误，也不是纯格式问题，不能把长历史失败直接归因于记忆")
            elif gold.get("format_valid") and not gold.get("protocol_error"):
                interpretation.append("正确状态条件仍失败：存在状态读取/棋规/战术或目标推理困难；不能把长历史失败直接归因于记忆")
            else:
                interpretation.append("正确状态条件受格式或运行问题影响，当前不足以判定棋力")
        if gold["passed"] and full["available"] and not full["passed"]:
            if {"state_output_error", "move_legality_error"}.intersection(full["labels"]):
                interpretation.append("正确状态通过，长历史存在已请求字段实质错误：存在历史敏感性，格式问题可能并存；需额外状态探针/干预才能确认记忆机制")
            elif full.get("format_valid") and not full.get("protocol_error"):
                interpretation.append("正确状态通过、长历史失败：存在历史敏感性；需额外状态探针/干预才能确认记忆机制")
            else:
                interpretation.append("正确状态通过、长历史提交失败，但格式/预算因素妨碍记忆归因")
        if gold["passed"] and short["passed"] and full["passed"]:
            interpretation.append("本次三条件均通过")
        if not complete:
            interpretation.append("运行尚未完整，不作最终能力或门槛结论")
        rows.append({"case": case["id"], "family_id": case["family_id"], "domain": case["domain"],
                     "kind": case["query"]["kind"], "subtype": case["subtype"], "conditions": detail,
                     "interpretation": interpretation,
                     "observability_limit": "最早可观察错误是模型的提交/执行阶段；末次正式事实更新不等于模型遗忘发生时刻"})
    partial = {}
    for condition in CONDITIONS:
        state_rows = [row for row in rows if row["kind"] == "state"]
        scores = [row["conditions"][condition].get("requested_field_scores") for row in state_rows]
        assessable = [score for score in scores if score and score["assessable"]]
        partial[condition] = {
            "total_state_cases": len(state_rows),
            "observed_state_cases": sum(row["conditions"][condition]["available"] for row in state_rows),
            "assessable_state_cases": len(assessable),
            "strict_json_cases": sum(score["parse_mode"] == "strict" for score in assessable),
            "outer_fence_cases": sum(score["parse_mode"] == "outer_fence" for score in assessable),
            "unassessable_or_missing_cases": len(state_rows) - len(assessable),
            **{group: {"correct": sum(score[group]["correct"] for score in assessable),
                       "expected_on_assessable_cases": sum(score[group]["expected"] for score in assessable)}
               for group in ("pieces", "legal", "metadata")},
        }
    gold_passed = {r["case"] for r in baseline if r["condition"] == "gold" and r.get("passed")}
    paired = {condition: {"gold_passed_coverage": len(gold_passed),
                          "target_observed": sum((case, condition) in indexed for case in gold_passed),
                          "target_passed": sum(indexed[(case, condition)][0].get("passed", False)
                                               for case in gold_passed if (case, condition) in indexed)}
              for condition in ("short", "full")}
    return {"complete": complete, "integrity": {"duplicates": duplicates, "missing": missing, "unexpected": unexpected,
                                                "configuration_errors": configuration_errors},
            "calibration": {**cal_metrics, "complete": cal_complete, "eligible": cal_gate},
            "conditions": groups, "domain_gates": gates, "gold_passed_subset": paired,
            "requested_field_partial_scores": partial, "cases": rows}


def write_report(directory, results):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "summary.json").write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    fields = ["model", "case", "family_id", "domain", "subtype", "gold_passed", "short_passed", "full_passed",
              "gold_format", "short_format", "full_format", "gold_errors", "short_errors", "full_errors", "interpretation"]
    fields += [f"{condition}_partial_{group}" for condition in CONDITIONS for group in ("pieces", "legal", "metadata")]
    with (directory / "per_case.csv").open("w", encoding="utf-8-sig", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=fields)
        writer.writeheader()
        for model, result in results["models"].items():
            for case in result["cases"]:
                row = {k: case[k] for k in ("case", "family_id", "domain", "subtype")}
                row.update(model=model, interpretation="；".join(case["interpretation"]))
                for condition in CONDITIONS:
                    detail = case["conditions"][condition]
                    row.update({condition + "_passed": detail["passed"], condition + "_format": detail.get("format_valid"),
                                condition + "_errors": detail["explanation"]})
                    score = detail.get("requested_field_scores")
                    for group in ("pieces", "legal", "metadata"):
                        row[f"{condition}_partial_{group}"] = (
                            f"{score[group]['correct']}/{score[group]['expected']}" if score and score["assessable"]
                            else "unassessable" if case["kind"] == "state" else "not_applicable")
                writer.writerow(row)
    lines = ["# Qwen 开发集逐题诊断", "", "本报告分析实际提交与执行轨迹，不推断不可观察的内部推理。",
             "原始分数不做语义修复；去除完整外层代码围栏的结果仅作为格式诊断。门槛在看结果前定义：接口校准至少19/20严格正确且无运行/记账故障；状态题与规划题各自在正确状态条件下至少80%严格通过，且该域至少5题。", "",
             "状态题的占位错误、候选着合法性错误可以共存。正确状态通过而长历史失败只表明历史敏感性；未通过正确状态基线的题，不据长历史失败声称记忆不足。", ""]
    for model, result in results["models"].items():
        lines.extend([f"## {LABELS.get(model, model)}", "", f"数据状态：{'完整' if result['complete'] else '未完整，门槛保持关闭'}。",
                      f"接口校准：{result['calibration']['passed']}/{result['calibration']['n']}；门槛{'通过' if result['calibration']['eligible'] else '未通过'}。", "",
                      "| 条件 | 严格通过 | 格式有效/已判格式 | 达输出上限调用 | 协议失败 |",
                      "|---|---:|---:|---:|---:|"])
        for condition, values in result["conditions"].items():
            lines.append(f"| {condition} | {values['passed']}/{values['n']} | {values['format_valid']}/{values['format_attempted']} | {values['length_exhausted_calls']} | {sum(values['protocol_failures'].values())} |")
        lines.append("")
        lines.extend(["已请求字段的部分正确率仅作诊断，不改变严格分数或 agent 门槛。缺失字段记错，额外字段不进入分母；重复键/无效 JSON 不猜测解析。下面分母只含可唯一解析的状态题，同时列出覆盖率；外层围栏按既定诊断规则剥除，并单独记录数量。", "",
                      "| 条件 | 可评估状态题/全部状态题 | 其中去围栏题 | 占位正确字段 | 合法性正确字段 | 元数据正确字段 |",
                      "|---|---:|---:|---:|---:|---:|"])
        for condition, score in result["requested_field_partial_scores"].items():
            values = [f"{score[group]['correct']}/{score[group]['expected_on_assessable_cases']}"
                      for group in ("pieces", "legal", "metadata")]
            lines.append(f"| {condition} | {score['assessable_state_cases']}/{score['total_state_cases']} | {score['outer_fence_cases']} | " + " | ".join(values) + " |")
        lines.append("")
        for domain, gate in result["domain_gates"].items():
            lines.append(f"- {domain} 正确状态基线：{gate['passed']}/{gate['expected']}；agent 阶段{'可进入' if gate['eligible'] else '暂不进入'}。")
        for condition, pair in result["gold_passed_subset"].items():
            lines.append(f"- 在 gold 通过的 {pair['gold_passed_coverage']} 题中，{condition} 已观察 {pair['target_observed']} 题，通过 {pair['target_passed']} 题；同时保留以上总体结果。")
        lines.append("")
        for case in result["cases"]:
            lines.extend([f"### {case['case']}（{case['subtype']}）", "", "；".join(case["interpretation"]) or "观察结果如下。", ""])
            for condition, detail in case["conditions"].items():
                lines.append(f"- **{condition}**：{detail['explanation']}")
                score = detail.get("requested_field_scores")
                if score and score["assessable"]:
                    values = [f"{label} {score[group]['correct']}/{score[group]['expected']}"
                              for group, label in (("pieces", "占位"), ("legal", "合法性"), ("metadata", "元数据"))]
                    lines.append("  已请求字段部分正确：" + "，".join(values) + "（不修改严格分数）。")
                elif case["kind"] == "state":
                    lines.append("  字段部分正确率不可评估：无唯一可解析对象或尚无记录。")
                if detail.get("excerpt") and not detail["passed"]:
                    excerpt = detail["excerpt"].replace("\n", " ").replace("`", "'")
                    lines.append(f"  原始提交节选：`{excerpt}`")
                if detail.get("first_observable_failure"):
                    lines.append(f"  最早可观察错误：{detail['first_observable_failure']}。")
            lines.append("")
    lines.extend(["## 单列后验诊断", "", "以下是观察失败后选出的有限开发诊断，不合并主分、不改变准入门槛。格式澄清不增加棋局事实；输出扩展保持原提示，只将上限从2048改为4096。", ""])
    for model, result in results["models"].items():
        for diagnostic in result.get("diagnostics", []):
            detail = diagnostic["analysis"]
            lines.extend([f"- **{model} / {diagnostic['case']} / {diagnostic['intervention']}**："
                          f"严格通过={detail['passed']}，格式有效={detail['format_valid']}，"
                          f"触及输出上限={detail['length_exhausted_calls']}。{detail['explanation']}"])
    lines.extend(["", "## 解释边界", "", "一次温度零运行只提供该配置下的先导证据。20道开发题含关联家族，不是20个独立研究样本。阈值用于判断是否适合继续测agent，不是棋力等级认证。长历史、状态表示和上下文干扰同时变化，记忆机制的因果解释还需额外干预。预算达到上限也不自动证明增加预算会修复答案。", ""])
    (directory / "report.md").write_text("\n".join(lines), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--cases", type=Path, default=dataset("v2") / "cases.jsonl")
    args = parser.parse_args()
    cases = [c for c in read_jsonl(args.cases) if c["split"] == "development"]
    result = {"cases_sha256": sha256(args.cases.read_bytes()).hexdigest(),
              "gate_protocol": {"calibration": "19/20 strict; no runtime/accounting/protocol failures",
                                "domain": "gold strict>=80%; at least5 tasks; complete baseline required"},
              "models": {}, "input_files": {}}
    for model in LABELS:
        paths = [args.runs / (model + "-calibration.jsonl"), args.runs / (model + "-bare.jsonl")]
        result["models"][model] = analyze_model(cases, *[read_jsonl(path) for path in paths], expected_hash=result["cases_sha256"])
        for path in paths:
            result["input_files"][str(path)] = sha256(path.read_bytes()).hexdigest() if path.exists() else None
        diagnostic_path = args.runs / (model + "-diagnostics.jsonl")
        by_id = {case["id"]: case for case in cases}
        result["models"][model]["diagnostics"] = [
            {"case": r["case"], "intervention": r["diagnostic"]["intervention"],
             "analysis": inspect_record(by_id[r["case"]], r), "selection": r["diagnostic"]["selection"]}
            for r in read_jsonl(diagnostic_path)]
        result["input_files"][str(diagnostic_path)] = sha256(diagnostic_path.read_bytes()).hexdigest() if diagnostic_path.exists() else None
    write_report(args.out or args.runs / "analysis", result)
    print(json.dumps({m: {"complete": r["complete"], "calibration": r["calibration"], "domain_gates": r["domain_gates"]}
                      for m, r in result["models"].items()}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
