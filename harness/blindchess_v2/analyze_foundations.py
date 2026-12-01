"""Auditable paired analysis of the separate fact-filling/basic-chess diagnostic.

No model calls, LLM judge, output repair, or changes to complex benchmark gates.
Requested-field diagnostics are reported with their recovery denominator.
"""
import argparse
from collections import Counter
import csv
from hashlib import sha256
import json
from pathlib import Path

from .foundations import MODES, PROTOCOL, grade, load_cases, messages


LABELS = {"q3": "Qwen3-4B-Instruct-2507 Q4_K_M", "q25": "Qwen2.5-7B-Instruct Q4_K_M"}
DOMAINS = ("facts", "state", "legality", "planning")
DOMAIN_LABELS = {"facts": "非棋事实填字段", "state": "单局当前状态读取", "legality": "单步合法性", "planning": "一步将杀"}
COMPARISONS = (("compact_json", "explicit_json"), ("explicit_json", "explicit_text"))
# A model's tokenizer, model identity, timestamps and actual prompt token counts
# legitimately differ. All other configuration parameters must match.
MODEL_SPECIFIC_CONFIG = {"model", "weights", "weights_sha256", "runtime", "utc", "preflight"}


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def inspect_record(case, record):
    """Separate uninterpretable outputs from observable, well-typed wrong values."""
    budget = record.get("budget", {})
    calls = budget.get("records", [])
    completed = record.get("status") == "completed"
    scoring = record.get("grade", {})
    if completed:
        rescored = grade(case, record["raw"], record["mode"])
        if rescored != scoring:
            raise ValueError("Stored grade differs from raw-output regrading: " + case["id"])
    input_tokens = sum(c.get("usage", {}).get("prompt_tokens", 0) for c in calls)
    output_tokens = sum(c.get("usage", {}).get("completion_tokens", 0) for c in calls)
    length = any(c.get("length_exhausted", False) for c in calls)
    errors = []
    for key, field in scoring.get("fields", {}).items():
        if not field["correct"]:
            issue = ("missing" if not field["present"] else
                     "invalid_type_or_value" if not field["valid"] else "wrong_value")
            errors.append({"field": key, "issue": issue, "predicted": field["predicted"],
                           "expected": case["accepted_moves"] if key == "move" else field["expected"]})
    tags = []
    if not completed:
        tags.append("runtime_error")
    if not budget.get("usage_complete"):
        tags.append("accounting_incomplete")
    if length:
        tags.append("output_cap_reached")
    if completed and not scoring.get("format_valid"):
        tags.append("format")
    if any(e["issue"] == "wrong_value" for e in errors):
        tags.append({"facts": "fact_mapping", "state": "state_reading",
                     "legality": "rule_judgment", "planning": "tactical_choice"}[case["domain"]])
    planning = None
    if case["domain"] == "planning" and completed:
        move_field = scoring["fields"]["move"]
        if not move_field["present"]:
            planning = "no_identifiable_move"
        elif not move_field["valid"]:
            planning = "invalid_uci"
        elif not scoring.get("move_legal"):
            planning = "illegal_move"
        elif not scoring.get("move_mates"):
            planning = "legal_nonmate"
        else:
            planning = "mate"
    return {"status": record.get("status"), "passed": bool(scoring.get("passed")),
            "format_valid": bool(scoring.get("format_valid")),
            "content_correct": bool(scoring.get("content_correct")),
            "fields_total": scoring.get("fields_total", len_fields(case)),
            "fields_recovered": scoring.get("fields_recovered", 0),
            "fields_correct": scoring.get("fields_correct", 0),
            "field_errors": errors, "parse_error": scoring.get("parse_error"),
            "planning_outcome": planning, "tags": tags, "length_exhausted": length,
            "usage_complete": bool(budget.get("usage_complete")),
            "calls": budget.get("calls", 0), "input_tokens": input_tokens,
            "output_tokens": output_tokens, "total_tokens": budget.get("consumed_tokens", 0),
            "seconds": round(sum(c.get("seconds", 0) for c in calls), 4),
            "raw": record.get("raw", "")}


def len_fields(case):
    from .foundations import flatten
    return len(flatten(case["expected"]))


def aggregate(details):
    return {"cases": len(details),
            **{key: sum(d[key] for d in details) for key in (
                "passed", "format_valid", "content_correct", "fields_total", "fields_recovered",
                "fields_correct", "length_exhausted", "calls", "input_tokens", "output_tokens", "total_tokens")},
            "runtime_errors": sum(d["status"] != "completed" for d in details),
            "accounting_incomplete": sum(not d["usage_complete"] for d in details),
            "seconds": round(sum(d["seconds"] for d in details), 4),
            "planning_outcomes": dict(Counter(d["planning_outcome"] for d in details if d["planning_outcome"])),
            "error_tags": dict(Counter(tag for d in details for tag in d["tags"]))}


def paired(case_details, before, after):
    output = {"before": before, "after": after, "pairs": len(case_details)}
    for metric in ("passed", "format_valid", "content_correct"):
        cells = {"gain": [], "loss": [], "both_correct": [], "both_incorrect": []}
        for case in case_details:
            a, b = case["modes"][before][metric], case["modes"][after][metric]
            cell = "both_correct" if a and b else "loss" if a else "gain" if b else "both_incorrect"
            cells[cell].append(case["id"])
        output[metric] = {**{key: len(value) for key, value in cells.items()}, "case_ids": cells}
    return output


def validate_records(cases, records, expected_hash=None, expected_config=None):
    expected = {(c["id"], mode) for c in cases for mode in MODES}
    actual = [(r["case"], r["mode"]) for r in records]
    if len(actual) != len(set(actual)):
        raise ValueError("Duplicate case/mode records")
    if set(actual) != expected:
        raise ValueError(f"Incomplete or unexpected matrix: expected {len(expected)}, received {len(actual)}")
    config = records[0]["config"]
    if any(r.get("config") != config for r in records):
        raise ValueError("Mixed configuration/source hashes within a model run")
    if expected_hash and config.get("cases_sha256") != expected_hash:
        raise ValueError("Frozen corpus hash mismatch")
    shared = {k: v for k, v in config.items() if k not in MODEL_SPECIFIC_CONFIG}
    if expected_config is not None and shared != expected_config:
        raise ValueError("Cross-model shared configuration/prompt/source/budget mismatch")
    by_id = {c["id"]: c for c in cases}
    for record in records:
        case = by_id[record["case"]]
        if record["domain"] != case["domain"]:
            raise ValueError("Domain mismatch")
        if record.get("messages") != messages(case, record["mode"]):
            raise ValueError("Recorded public prompt differs from frozen renderer")
        budget = record.get("budget", {})
        if record.get("status") == "completed":
            if not budget.get("usage_complete"):
                raise ValueError("Completed response has incomplete accounting")
            calls = budget.get("records", [])
            if budget.get("calls") != 1 or len(calls) != 1:
                raise ValueError("Each basic diagnostic must contain exactly one generation")
            call = calls[0]
            usage = call.get("usage", {})
            if any(type(usage.get(k)) is not int or usage[k] < 0 for k in ("prompt_tokens", "completion_tokens")):
                raise ValueError("Missing exact token usage")
            if usage["prompt_tokens"] + usage["completion_tokens"] != budget.get("consumed_tokens"):
                raise ValueError("Inconsistent token ledger")
            if usage["prompt_tokens"] != call.get("prompt_tokens_preflight"):
                raise ValueError("Input token count differs from preflight")
            if usage["completion_tokens"] > config["budgets"]["output_tokens"]:
                raise ValueError("Output budget exceeded")
    return config, shared


def analyze_model(cases, records, expected_hash=None, expected_config=None):
    config, shared = validate_records(cases, records, expected_hash, expected_config)
    index = {(r["case"], r["mode"]): r for r in records}
    details = [{"id": case["id"], "domain": case["domain"], "expected": case["expected"],
                "accepted_moves": case.get("accepted_moves"), "provenance": case.get("provenance", {}),
                "modes": {mode: inspect_record(case, index[case["id"], mode]) for mode in MODES}}
               for case in cases]
    groups = {}
    pairs = {}
    for domain in (*DOMAINS, "all"):
        subset = [c for c in details if domain == "all" or c["domain"] == domain]
        groups[domain] = {mode: aggregate([c["modes"][mode] for c in subset]) for mode in MODES}
        pairs[domain] = {before + "__to__" + after: paired(subset, before, after) for before, after in COMPARISONS}
    return {"config": config, "shared_config": shared, "cases": details, "groups": groups,
            "paired": pairs, "totals": aggregate([d for c in details for d in c["modes"].values()])}


def cell(value):
    return str(value).replace("|", "\\|").replace("\n", " ").replace("\r", "")


def describe(detail, maximum=3):
    if detail["passed"]:
        return "通过"
    labels = []
    if detail["status"] != "completed":
        labels.append("接口/运行错误")
    if detail["length_exhausted"]:
        labels.append("512 token触顶")
    if not detail["format_valid"]:
        labels.append("格式不合规")
    if detail["planning_outcome"]:
        labels.append({"no_identifiable_move": "无可识别着法", "invalid_uci": "UCI格式无效",
                       "illegal_move": "非法着", "legal_nonmate": "合法但未将杀", "mate": "将杀内容正确"}[detail["planning_outcome"]])
    for error in detail["field_errors"][:maximum]:
        predicted = "<missing>" if error["issue"] == "missing" else json.dumps(error["predicted"], ensure_ascii=False)
        labels.append(error["field"] + "=" + predicted + "；应为" + json.dumps(error["expected"], ensure_ascii=False))
    return "；".join(labels)


def report(summary):
    lines = ["# 事实填字段与基础棋类诊断", "", "日期：2026-11-25（Asia/Shanghai）。独立开发诊断集，不覆盖旧复杂题库及其成绩。", "",
             "32道小题，每题三种输出协议，两个模型各96次独立调用。事实与问题逐字相同；只有输出约束改变。"
             "候选模型无代码执行、工具、引擎或外部检索。温度0，8192上下文，每次最多512输出token，无重试或修复。", "",
             "**判读边界：**严格通过要求格式及全部答案均正确。可识别内容只作单列诊断；非法JSON、重复字段及无歧义恢复失败不被推断为确定棋力错误。"
             "字段结果同时给出正确数、可识别数和应答总数，缺失与类型错误不算已识别的错误棋局状态。"
             "JSON仅允许完整外层围栏去除，固定文本仅按预先定义的唯一字段行恢复；不猜测、不纠错。"
             "这里的‘可识别’指预注册解析器可恢复，不等同于人类能否看懂。冒号/项目符号不自动转换成等号，"
             "字符串true/false不自动转换成JSON布尔值；因此恢复率为0不代表原始回答的事实内容全部错误。", "",
             "本实验只测单局当前状态与一步将杀，不测长上下文记忆或多agent协作。一步将杀通过不代表复杂两步强制计划或长规划通过。"
             "每域8题，结果用于定位错误，不作稳定模型排名或显著性推断；旧复杂任务的agent门槛保持不变。", "",
             "## 按域和协议的结果", "",
             "| 模型 | 域 | 协议 | 严格通过 | 格式有效 | 协议内恢复内容全对 | 字段正确/可识别/总数 | 输出触顶 | 输入+输出token |",
             "|---|---|---|---:|---:|---:|---:|---:|---:|"]
    for key, model in summary["models"].items():
        for domain in DOMAINS:
            for mode in MODES:
                group = model["groups"][domain][mode]
                lines.append(f"| {LABELS[key]} | {DOMAIN_LABELS[domain]} | {mode} | {group['passed']}/{group['cases']} | "
                             f"{group['format_valid']}/{group['cases']} | {group['content_correct']}/{group['cases']} | "
                             f"{group['fields_correct']}/{group['fields_recovered']}/{group['fields_total']} | "
                             f"{group['length_exhausted']} | {group['total_tokens']} |")
    lines += ["", "## 配对变化", "", "同一题上的改善与退步分别计数。多协议结果共享题源，不当作新增独立样本。", "",
              "| 模型 | 域 | 对比 | 严格改善/退步 | 格式改善/退步 | 内容改善/退步 |", "|---|---|---|---:|---:|---:|"]
    for key, model in summary["models"].items():
        for domain in DOMAINS:
            for comparison in model["paired"][domain].values():
                scores = [f"{comparison[m]['gain']}/{comparison[m]['loss']}" for m in ("passed", "format_valid", "content_correct")]
                lines.append(f"| {LABELS[key]} | {DOMAIN_LABELS[domain]} | {comparison['before']} → {comparison['after']} | " + " | ".join(scores) + " |")
    lines += ["", "## 预算与审计", "", "本次使用现有本地GGUF权重，无外部API费用；硬件、电力成本未折算金额。耗时是账本记录的请求处理时间之和，"
              "不包含模型加载，两个模型顺序执行，不能据此给出吞吐性能排名。", "",
              "| 模型 | 调用 | 输入token | 输出token | 总token | 输出触顶 | 运行/记账异常 | 请求秒数 |", "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for key, model in summary["models"].items():
        total = model["totals"]
        lines.append(f"| {LABELS[key]} | {total['calls']} | {total['input_tokens']} | {total['output_tokens']} | {total['total_tokens']} | "
                     f"{total['length_exhausted']} | {total['runtime_errors']}/{total['accounting_incomplete']} | {total['seconds']} |")
    for key, model in summary["models"].items():
        preflight = model["config"].get("preflight", {})
        lines += ["", f"{LABELS[key]}：输入预检总数 {preflight.get('input_tokens_total')}，单提示最大 {preflight.get('max_prompt_tokens')}，"
                  f"完整输出预留后的本轮token上界 {preflight.get('reserved_token_upper_bound')}。"]
    lines += ["", "题库 SHA256：`" + summary["cases_sha256"] + "`。分析重新读取原始回答并核对全部落盘评分；核查96项矩阵完整性、重复项、提示一致性、"
              "各模型内部配置及源码一致性、两模型共享预算/源码/协议一致性、精确输入计数和token账本。", "", "## 逐题对照", ""]
    for key, model in summary["models"].items():
        lines += ["### " + LABELS[key], "", "| 题目 | 域 | 简洁JSON | 详细JSON | 固定文本 |", "|---|---|---|---|---|"]
        for case in model["cases"]:
            values = [cell(describe(case["modes"][mode])) for mode in MODES]
            lines.append(f"| {case['id']} | {DOMAIN_LABELS[case['domain']]} | " + " | ".join(values) + " |")
        lines += ["", "失败原始回答片段（最多300字符；完整回答在对应JSONL中）：", ""]
        for case in model["cases"]:
            for mode, detail in case["modes"].items():
                if not detail["passed"]:
                    excerpt = detail["raw"][:300]
                    lines.append("- `" + case["id"] + "` / `" + mode + "`：" + json.dumps(excerpt, ensure_ascii=False))
        lines.append("")
    lines += ["## 可支持和不可支持的解释", "",
              "- 详细JSON比简洁JSON改善，支持输出说明影响表现；若内容仍错，不能把全部错误归因格式。",
              "- 固定文本改善，支持输出协议影响表现；不能反推模型内部先前已经算对。",
              "- 非棋事实正常但棋局读取错误，提示棋类表示或读取环节困难，尚不能单归因棋规。",
              "- 当前状态读取正常而合法性错误，更直接表明所测规则判断存在缺口。合法性正常而一步杀错误，表明即时战术目标选择仍有困难。",
              "- 512 token触顶、接口失败、不可解析输出均另列；不据其推断纯棋力不足。两模型都通过的小题仍需沿难度阶梯验证复杂计划与长历史。", ""]
    return "\n".join(lines)


def write_outputs(directory, summary):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    fields = ["model", "case", "domain"] + [mode + "_" + field for mode in MODES for field in (
        "passed", "format_valid", "content_correct", "fields_correct", "fields_recovered", "fields_total",
        "length_exhausted", "planning_outcome", "total_tokens", "error_detail", "raw")]
    with (directory / "per_case.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for model_key, model in summary["models"].items():
            for case in model["cases"]:
                row = {"model": LABELS[model_key], "case": case["id"], "domain": case["domain"]}
                for mode, detail in case["modes"].items():
                    for field in fields:
                        prefix = mode + "_"
                        if field.startswith(prefix):
                            name = field[len(prefix):]
                            row[field] = describe(detail, maximum=99) if name == "error_detail" else detail.get(name)
                writer.writerow(row)
    (directory / "report.md").write_text(report(summary), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_directory", type=Path)
    args = parser.parse_args()
    cases, manifest = load_cases()
    if len(cases) != 32 or Counter(c["domain"] for c in cases) != Counter(dict.fromkeys(DOMAINS, 8)):
        raise ValueError("Expected frozen 32-case foundations corpus")
    summary = {"protocol": PROTOCOL, "cases_sha256": manifest["cases_sha256"], "models": {},
               "complex_benchmark_gate_changed": False, "distinct_case_count": 32,
               "family_counts": dict(Counter(c.get("provenance", {}).get("family", "unspecified") for c in cases)),
               "independence_note": "Three modes share each case; multiple cases also share construction families. No independence or statistical significance claim.",
               "input_files": {}}
    shared = None
    for key in LABELS:
        path = args.run_directory / (key + ".jsonl")
        summary["input_files"][path.name] = sha256(path.read_bytes()).hexdigest()
        model = analyze_model(cases, read_jsonl(path), manifest["cases_sha256"], shared)
        shared = model["shared_config"]
        summary["models"][key] = model
    write_outputs(args.run_directory / "analysis", summary)
    print(json.dumps({key: model["totals"] for key, model in summary["models"].items()}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
