"""Post-hoc mechanical format diagnostics; zero generation and no score replacement.

The normalizer consumes public field names/types only. Correct answer values are
used afterwards by the unchanged referee, never to choose a transformation.
"""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re

from .analyze_foundations import DOMAIN_LABELS, DOMAINS, LABELS, read_jsonl, validate_records
from .core import strict_object
from .foundations import MODES, flatten, grade, load_cases


RULES = {
    "json_quoted_boolean": "Exact public shape; only exact string true/false in boolean fields becomes a JSON boolean.",
    "text_bullet_colon": "Every requested field appears once; only whole -field: value lines become field=value; values preserved.",
}
REVISION = "foundations-posthoc-format-v1.0"


def public_types(expected):
    """Erase all truth values before the normalizer is called."""
    result = {}
    for key, value in expected.items():
        if isinstance(value, dict):
            result[key] = public_types(value)
        elif type(value) is bool:
            result[key] = "boolean"
        elif type(value) is str:
            result[key] = "string"
        else:
            raise ValueError("Unsupported public primitive type")
    return result


def normalize(raw, mode, schema, domain):
    """Propose one prespecified, truth-blind conversion or leave the raw untouched."""
    if mode not in MODES:
        raise ValueError("Unknown output protocol")
    if domain == "planning":
        return {"changed": False, "rule": None, "text": None, "reason": "planning_excluded"}
    if not isinstance(raw, str):
        return {"changed": False, "rule": None, "text": None, "reason": "non_text"}
    try:
        if mode in {"compact_json", "explicit_json"}:
            value = strict_object(raw)
            changes = []

            def convert(obj, shape, prefix=""):
                if not isinstance(obj, dict) or set(obj) != set(shape):
                    raise ValueError("JSON public keys or nesting differ")
                result = {}
                for key, field_type in shape.items():
                    actual = obj[key]
                    path = prefix + key
                    if isinstance(field_type, dict):
                        result[key] = convert(actual, field_type, path + ".")
                    elif field_type == "boolean":
                        if type(actual) is bool:
                            result[key] = actual
                        elif type(actual) is str and actual in {"true", "false"}:
                            result[key] = actual == "true"
                            changes.append(path)
                        else:
                            raise ValueError("Unsupported boolean representation")
                    elif field_type == "string" and type(actual) is str:
                        result[key] = actual
                    else:
                        raise ValueError("Unsupported primitive type")
                return result

            converted = convert(value, schema)
            if not changes:
                return {"changed": False, "rule": None, "text": None, "reason": "no_supported_change"}
            return {"changed": True, "rule": "json_quoted_boolean", "changed_fields": changes,
                    "text": json.dumps(converted, ensure_ascii=False), "reason": None}

        fields = flatten(schema)
        seen = set()
        lines = []
        changes = []
        for line in raw.strip().splitlines():
            line = line.strip()
            if not line:
                continue
            match = re.fullmatch(r"-\s*([A-Za-z0-9_.]+)\s*:\s*(\S+)", line)
            bullet = match is not None
            if match is None:
                match = re.fullmatch(r"([A-Za-z0-9_.]+)\s*=\s*(\S+)", line)
            if match is None:
                raise ValueError("Unrecognized or additional text line")
            key, value = match.groups()
            if key in seen:
                raise ValueError("Duplicate requested field")
            if key not in fields:
                raise ValueError("Unrequested field")
            seen.add(key)
            if fields[key] == "boolean" and value not in {"true", "false"}:
                raise ValueError("Unsupported text boolean")
            lines.append(key + "=" + value)
            if bullet:
                changes.append(key)
        if seen != set(fields):
            raise ValueError("Missing required field")
        if not changes:
            return {"changed": False, "rule": None, "text": None, "reason": "no_supported_change"}
        return {"changed": True, "rule": "text_bullet_colon", "changed_fields": changes,
                "text": "\n".join(lines), "reason": None}
    except (ValueError, TypeError) as exc:
        return {"changed": False, "rule": None, "text": None, "reason": "rejected: " + str(exc)}


def inspect(case, record):
    original = grade(case, record["raw"], record["mode"])
    if original != record["grade"]:
        raise ValueError("Original score does not match frozen raw answer")
    conversion = normalize(record["raw"], record["mode"], public_types(case["expected"]), case["domain"])
    after = grade(case, conversion["text"], record["mode"]) if conversion["changed"] else None
    return {"case": record["case"], "domain": record["domain"], "mode": record["mode"],
            "raw_utf8_sha256": sha256(record["raw"].encode("utf-8")).hexdigest(),
            "original_grade": original, "conversion": conversion,
            "normalized_grade": after,
            "newly_recoverable": bool(after and after["passed"] and not original["passed"])}


def aggregate(records):
    converted = [r for r in records if r["conversion"]["changed"]]
    return {
        "records": len(records), "original_passed": sum(r["original_grade"]["passed"] for r in records),
        "eligible_conversions": len(converted),
        "normalized_format_valid": sum(r["normalized_grade"]["format_valid"] for r in converted),
        "normalized_passed": sum(r["normalized_grade"]["passed"] for r in converted),
        "newly_recoverable": sum(r["newly_recoverable"] for r in converted),
        "normalized_fields_correct": sum(r["normalized_grade"]["fields_correct"] for r in converted),
        "normalized_fields_total": sum(r["normalized_grade"]["fields_total"] for r in converted),
        "rules_used": dict(Counter(r["conversion"]["rule"] for r in converted)),
        "unchanged_reasons": dict(Counter(r["conversion"]["reason"] for r in records if not r["conversion"]["changed"])),
    }


def render_report(summary):
    lines = ["# 后验机械格式诊断", "",
             "规则由观察 Qwen3 输出后提出，并在运行本补充程序前写入本目录 protocol.md。"
             "这是后验描述性分析，**不替换主分，不作为确认性结果**。仅检查已有192条回答，追加模型调用和生成token均为0。", "",
             "JSON仅将准确的字符串true/false转换为公开契约要求的布尔，且原字段集合必须完全匹配。"
             "文本仅把整段无额外、无缺失、无重复的列表冒号行转换为等号行；值与大小写不改。"
             "所有planning回答排除转换，不解释SAN或删除吃子标记。错误答案由原裁判照常判错。", "",
             "下表转换后分数的分母只含满足转换规则的子集，不能与原通过数合并为新主分。"
             "‘可转换’不表示内容正确，也不证明模型内部原本已经解对。", "",
             "| 模型 | 域 | 协议 | 原严格通过 | 可转换 | 转换后格式有效/可转换 | 转换后全对/可转换 | 转换字段正确/总数 |",
             "|---|---|---|---:|---:|---:|---:|---:|"]
    for model, result in summary["models"].items():
        for domain in DOMAINS:
            for mode in MODES:
                group = result["groups"][domain][mode]
                count = group["eligible_conversions"]
                fmt = f"{group['normalized_format_valid']}/{count}" if count else "—"
                correct = f"{group['normalized_passed']}/{count}" if count else "—"
                fields = f"{group['normalized_fields_correct']}/{group['normalized_fields_total']}" if count else "—"
                lines.append(f"| {LABELS[model]} | {DOMAIN_LABELS[domain]} | {mode} | "
                             f"{group['original_passed']}/{group['records']} | {count} | {fmt} | {correct} | {fields} |")
    lines += ["", "## 审计", "", "输入文件及其SHA256：", ""]
    for path, digest in summary["input_files"].items():
        lines.append("- `" + path + "`：`" + digest + "`")
    lines += ["", "summary.json逐条保留原回答hash、原评分、转换规则、转换后文本与诊断评分。"
              "读取时核查完整矩阵、同模型和跨模型配置、原始提示与token账本，并复算原分；"
              "输出前再次确认原始JSONL字节没有改变。未改题库、主协议、原始回答或agent门槛。", "",
              "## 转换后仍错误的例子", ""]
    for model, result in summary["models"].items():
        examples = [r for r in result["records"] if r["conversion"]["changed"] and not r["normalized_grade"]["passed"]][:4]
        for record in examples:
            errors = [path + "=" + json.dumps(value["predicted"], ensure_ascii=False)
                      + "（应为" + json.dumps(value["expected"], ensure_ascii=False) + "）"
                      for path, value in record["normalized_grade"]["fields"].items() if not value["correct"]]
            lines.append("- " + LABELS[model] + " / `" + record["case"] + "` / `" + record["mode"] + "`：" + "；".join(errors))
    return "\n".join(lines) + "\n"


def run(directory):
    output = directory / "posthoc_format"
    protocol = output / "protocol.md"
    if not protocol.is_file():
        raise ValueError("Write the separate post-hoc rules before running this diagnostic")
    if any((output / name).exists() for name in ("summary.json", "report.md")):
        raise ValueError("Post-hoc outputs already exist; do not silently overwrite an analysis")
    cases, manifest = load_cases()
    if len(cases) != 32:
        raise ValueError("Expected the frozen 32-case foundation corpus")
    by_id = {case["id"]: case for case in cases}
    summary = {"revision": REVISION, "post_hoc": True, "confirmatory": False,
               "main_scores_replaced": False, "additional_model_calls": 0, "additional_generation_tokens": 0,
               "cases_sha256": manifest["cases_sha256"],
               "rules": RULES, "protocol_sha256": sha256(protocol.read_bytes()).hexdigest(),
               "source_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
               "input_files": {}, "models": {}}
    shared = None
    for model in LABELS:
        path = directory / (model + ".jsonl")
        summary["input_files"][path.name] = sha256(path.read_bytes()).hexdigest()
        records = read_jsonl(path)
        _, shared = validate_records(cases, records, manifest["cases_sha256"], shared)
        if any(record["status"] != "completed" for record in records):
            raise ValueError("This diagnostic requires complete, accounted original records")
        results = [inspect(by_id[record["case"]], record) for record in records]
        groups = {domain: {mode: aggregate([r for r in results if r["domain"] == domain and r["mode"] == mode])
                           for mode in MODES} for domain in DOMAINS}
        summary["models"][model] = {"totals": aggregate(results), "groups": groups, "records": results}
    if sum(len(model["records"]) for model in summary["models"].values()) != 192:
        raise ValueError("Expected all 192 original records")
    for filename, digest in summary["input_files"].items():
        if sha256((directory / filename).read_bytes()).hexdigest() != digest:
            raise ValueError("Original input changed while analysis was running")
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (output / "report.md").write_text(render_report(summary), encoding="utf-8")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_directory", type=Path)
    args = parser.parse_args()
    summary = run(args.run_directory)
    print(json.dumps({key: value["totals"] for key, value in summary["models"].items()}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
