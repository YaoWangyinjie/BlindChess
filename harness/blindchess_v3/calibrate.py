"""Paired, real-model verification of a syntax-only response contract."""
import argparse
from collections import Counter
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import random
import re

from blindchess_pilot.local_runtime import local_endpoint
from blindchess_v2.budget import AuditedBackend, BudgetError, LlamaInspector
from blindchess_v2.foundations import CONFIG, SEED, SYSTEM, digest, grade, load_cases
from .contract import BOOL, MOVE, PIECE, TURN, SchemaEndpoint, object_schema, response_instruction


ROOT = Path(__file__).resolve().parent
OUT = ROOT / "validation" / "format_retest"
WEIGHTS = {"q3": "Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
           "q25": "Qwen2.5-7B-Instruct-Q4_K_M.gguf"}
MODES = ("prompt_only", "formal")


def public_request(domain, facts, question, public_codes=()):
    prefixes = {"facts": "Fill values for exactly these slot names",
                "state": "Fill pieces for exactly these squares",
                "legality": "Fill legal for exactly these candidate moves"}
    if domain == "planning":
        schema = object_schema({"move": MOVE})
    else:
        match = re.match(re.escape(prefixes[domain]) + r": ([^.]+)\.", question)
        if not match:
            raise ValueError("Missing requested field names in the public question")
        keys = match[1].split(", ")
        if len(set(keys)) != len(keys):
            raise ValueError("Duplicate field in public question")
        if domain == "facts":
            category = {"type": "string", "enum": [*public_codes, "."]}
            schema = object_schema({"values": object_schema(dict.fromkeys(keys, category)), "active": BOOL})
        elif domain == "state":
            schema = object_schema({"pieces": object_schema(dict.fromkeys(keys, PIECE)), "turn": TURN})
        else:
            schema = object_schema({"legal": object_schema(dict.fromkeys(keys, BOOL))})
    return ([{"role": "system", "content": SYSTEM}, {"role": "user", "content":
             facts + "\n\n" + question + "\n\n" + response_instruction(schema)}], schema)


def request(case):
    return public_request(case["domain"], case["facts"], case["question"], case.get("public_codes", ()))


def _hash_obj(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def run(name, directory):
    cases, manifest = load_cases()
    jobs = [(c, mode) for c in cases for mode in MODES]
    rng = random.Random(SEED)
    rng.shuffle(jobs)
    jobs.sort(key=lambda job: job[0]["domain"] != "facts")
    directory.mkdir(parents=True, exist_ok=True)
    protocol = directory / "protocol.md"
    if not protocol.exists():
        raise ValueError("Place the frozen format_retest protocol.md in the output directory first")
    path = directory / (name + ".jsonl")
    if path.exists():
        raise FileExistsError(path)
    weights = WEIGHTS[name]
    cfg = {"model": name, "weights": weights, "weights_sha256": digest(ROOT.parent / "blindchess_pilot" / ".local-model" / weights),
           "protocol_sha256": digest(protocol), "cases_sha256": manifest["cases_sha256"],
           "implementation": {p.name: digest(p) for p in (Path(__file__), ROOT / "contract.py")},
           "requests_sha256": _hash_obj([request(c) for c in cases]), "budgets": asdict(CONFIG),
           "temperature": 0, "server_seed": 42, "schedule_seed": SEED, "device": "Vulkan1", "candidate_tools": []}
    with local_endpoint(weights, True, 1, "Vulkan1", context_per_slot=CONFIG.context_tokens) as (base, model):
        inspector = LlamaInspector(base)
        cfg["runtime"] = inspector.verify_context(CONFIG.context_tokens, 1)
        backend = SchemaEndpoint(base, model)
        lengths = [inspector.count_prompt_tokens(request(c)[0]) for c in cases]
        if max(lengths) + CONFIG.output_tokens > CONFIG.context_tokens:
            raise ValueError("Preflight failed")
        cfg["reserved_total_upper_bound"] = 2 * (sum(lengths) + len(cases) * CONFIG.output_tokens)
        with path.open("x", encoding="utf-8") as out:
            for index, (case, mode) in enumerate(jobs, 1):
                messages, schema = request(case)
                ledger = AuditedBackend(backend, CONFIG, inspector.count_prompt_tokens)
                row = {"case": case["id"], "domain": case["domain"], "mode": mode, "config": cfg,
                       "messages": messages, "public_schema": schema, "index": index}
                try:
                    with backend.use_schema(schema if mode == "formal" else None):
                        raw, usage, finish = ledger(messages)
                    row.update(raw=raw, grade=grade(case, raw, "explicit_json"), status="completed")
                except BudgetError as error:
                    row.update(status="runtime_error", error=error.code)
                row["budget"] = ledger.snapshot()
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
                out.flush()
                if row["status"] != "completed":
                    raise RuntimeError(f"{case['id']} {mode}: {ledger.records[-1]}")
                if index % 8 == 0:
                    print(name, index, "/", len(jobs), flush=True)


def report(directory):
    cases, manifest = load_cases()
    summary = {}
    lines = ["# 盲棋基础题正式提交复测", "", "两组使用相同公开题面与提示。表中两项均按原始回答核算，依次为格式有效和整题正确。", "",
             "| 模型 | 范围 | 问题数 | 自由解码 格式 / 正确 | 正式约束 格式 / 正确 |", "|---|---|---:|---:|---:|"]
    case_ids = {c["id"]: c for c in cases}
    for name in WEIGHTS:
        path = directory / (name + ".jsonl")
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        if Counter((r["case"], r["mode"]) for r in rows) != Counter((c["id"], m) for c in cases for m in MODES):
            raise ValueError("Missing or duplicated records")
        groups = {}
        for r in rows:
            c = case_ids[r["case"]]
            messages, schema = request(c)
            if (r["messages"] != messages or r["public_schema"] != schema or r["config"]["cases_sha256"] != manifest["cases_sha256"]
                    or not r["budget"]["usage_complete"] or r["grade"] != grade(c, r["raw"], "explicit_json")):
                raise ValueError("Frozen request, raw grading or accounting mismatch")
        for domain in ("facts", "state", "legality", "planning", "all"):
            subset = [r for r in rows if domain == "all" or r["domain"] == domain]
            groups[domain] = {}
            cells = []
            for mode in MODES:
                sel = [r for r in subset if r["mode"] == mode]
                g = {"items": len(sel), "format": sum(r["grade"]["format_valid"] for r in sel),
                     "passed": sum(r["grade"]["passed"] for r in sel),
                     "length": sum(r["budget"]["records"][0]["length_exhausted"] for r in sel),
                     "tokens": sum(r["budget"]["consumed_tokens"] for r in sel)}
                groups[domain][mode] = g
                cells.append(f"{g['format']} / {g['passed']}")
            lines.append(f"| {name} | {domain} | {len(subset)//2} | {cells[0]} | {cells[1]} |")
        summary[name] = {"weights": WEIGHTS[name], "raw_sha256": digest(path), "groups": groups}
    formal = [v["groups"]["all"]["formal"] for v in summary.values()]
    ok = all(g["items"] == g["format"] and g["length"] == 0 for g in formal)
    total = sum(g["tokens"] for v in summary.values() for g in v["groups"]["all"].values())
    lines += ["", f"本地推理共 128 次，累计 {total} 个输入加输出 token。正式条件预设格式目标{'达成' if ok else '未达成'}。"
              "格式合规指原始回答包含指定键且值符合公开表示。规则、占位、战术选择仍由模型完成，裁判另行检查正确性。"]
    for name, info in summary.items():
        lines.append(f"- {name} 使用 {info['weights']}。")
    (directory / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (directory / "results.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=[*WEIGHTS, "report"])
    parser.add_argument("--dir", type=Path, default=OUT)
    args = parser.parse_args()
    report(args.dir) if args.action == "report" else run(args.action, args.dir)


if __name__ == "__main__":
    main()
