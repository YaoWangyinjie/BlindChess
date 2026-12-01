"""Score observed ladder comparisons from measured JSONL and the frozen corpus."""
from blindchess_paths import REPO, dataset
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from blindchess_v2.core import gold_answer
from blindchess_v2.foundations import flatten
from .ladder import boards_at


STATE_CONTRASTS = (("gold", "short"), ("short", "packed"), ("packed", "stream"),
                   ("stream", "retain_note"), ("retain_note", "summary"),
                   ("summary", "handoff"), ("summary", "gold_memory"))
PLAN_CONTRASTS = (("gold", "full"), ("compact", "full"), ("full", "summary"), ("summary", "handoff"))


def aggregate_levels(details):
    blocks = defaultdict(list)
    for row in details:
        blocks[row["domain"], row["level"], row["condition"]].append(row)
    result = []
    for (domain, level, condition), rows in sorted(blocks.items()):
        scored = [r for r in rows if r.get("applicable", True)]
        terminals = [r["state"]["terminal_format"] if "state" in r else r["plan"]["root_format"] for r in rows]
        obs = [v for v in terminals if v is not None]
        result.append({"domain": domain, "level": level, "condition": condition, "count": len(scored),
                       "not_applicable": len(rows) - len(scored),
                       "passed": sum(r["passed"] for r in scored), "format_observed": len(obs),
                       "format_valid": sum(obs), "calls": sum(r["budget"]["calls"] for r in rows),
                       "known_tokens": sum(r["budget"]["known_tokens"] for r in rows)})
    return result


def fingerprint(cfg):
    execution = dict(cfg)
    # Adding a post-run reporter has no effect on a candidate interaction.
    execution["source_hashes"] = {k: v for k, v in cfg["source_hashes"].items() if k != "report.py"}
    return sha256(json.dumps(execution, sort_keys=True).encode()).hexdigest()


def episode(row, case):
    ledger = row["budget"]
    records = ledger["records"]
    charged = sum(r.get("charged_tokens") or 0 for r in records)
    if charged != ledger["consumed_tokens"] or ledger["calls"] != sum(bool(r["dispatched"]) for r in records):
        raise ValueError("Inconsistent episode accounting")
    cost = {"calls": ledger["calls"], "known_tokens": charged, "usage_complete": ledger["usage_complete"],
            "length_stops": sum(bool(r.get("length_exhausted")) for r in records),
            "error_codes": [r["error_code"] for r in records if r.get("error_code")]}
    detail = {"case": row["case"], "domain": row["domain"], "level": row["level"],
              "condition": row["condition"], "passed": row["passed"], "status": row["status"], "budget": cost,
              "applicable": row["status"] != "diagnostic_not_applicable",
              "protocol_error": row.get("protocol_error") or row.get("error"),
              "pair_id": case.get("pair_id"), "world": case.get("world"),
              "history_plies": len(case["events"]) if case.get("world") == "length" else None}
    if row["domain"] == "planning":
        decisions = row.get("decisions", [])
        root = next((d for d in decisions if not d["path"]), {})
        children = [r for r in decisions if r["path"]]
        detail["plan"] = {
            "root_source": "referee" if row.get("provided_plan") else "agent",
            "provided_move": row.get("provided_plan", {}).get("move"),
            "provided_replies": row.get("provided_plan", {}).get("replies"),
            "root_format": root.get("format_valid"), "first_legal": root.get("legal") if root.get("format_valid") else None,
            "first_winning": root.get("winning") if root.get("format_valid") else None,
            "root_commitment": root.get("policy_complete_correct") if root.get("winning") else None,
            "root_required": root.get("required_defenses"), "root_correct": root.get("correct_commitments"),
            "root_move": root.get("move"), "root_format_error": root.get("format_error"),
            "continuation_decisions": len(children),
            "continuation_format_valid": sum(d["format_valid"] for d in children),
            "execution": row.get("execution_passed") if children else None,
            "honored": sum(x.get("matches_prior_commitment") is True for x in children),
            "decision_format_errors": sum(not d["format_valid"] for d in decisions),
            "stages": [{k: d.get(k) for k in ("path", "format_valid", "move", "winning",
                       "format_error", "missing_defenses", "extra_defenses", "policy_complete_correct",
                       "matches_prior_commitment")} for d in decisions],
        }
    else:
        probes = [{ "turn": s["turn"], "format_valid": s["grade"]["format_valid"], "passed": s["grade"]["passed"],
                   "wrong_fields": [k for k, ok in s["grade"]["correct_fields"].items() if not ok]}
                  for s in row.get("trace", []) if s["stage"] == "update"]
        terminal = row.get("terminal", {})
        detail["state"] = {"probes": probes, "first_observed_error": next((s for s in probes if not s["passed"]), None),
            "terminal_format": terminal.get("format_valid"),
            "terminal_correct_fields": terminal.get("correct_fields", {}),
            "failed_terminal_fields": [k for k, ok in terminal.get("correct_fields", {}).items() if not ok],
            "notes": [{k: s.get(k) for k in ("stage", "turn", "role", "bytes")} for s in row.get("trace", [])
                      if s["stage"] in ("note", "gold_note")]}
    return detail


def paired(details, a, b):
    arms = [{r["case"]: r for r in details if r["condition"] == m and r.get("applicable", True)} for m in (a, b)]
    before, after = arms
    both = sorted(before.keys() & after.keys())
    counts = Counter()
    for cid in both:
        pair = (before[cid]["passed"], after[cid]["passed"])
        counts[{(True, True): "both_pass", (False, False): "both_fail",
                (False, True): "gain", (True, False): "loss"}[pair]] += 1
    return {"before": a, "after": b, "paired": len(both), "matched": both,
            "missing_before": sorted(after.keys() - before.keys()), "missing_after": sorted(before.keys() - after.keys()),
            **{k: counts[k] for k in ("both_pass", "both_fail", "gain", "loss")}}


def counterfactual_catalog(cases):
    paired_gold = defaultdict(dict)
    for case in cases:
        if case.get("world") in (0, 1):
            worlds = paired_gold[case["pair_id"]]
            if case["world"] in worlds:
                raise ValueError("Duplicate counterfactual world in corpus")
            worlds[case["world"]] = flatten(gold_answer(case, boards_at(case)))
    catalog = {}
    for pair, worlds in paired_gold.items():
        if set(worlds) != {0, 1} or worlds[0].keys() != worlds[1].keys():
            raise ValueError("Counterfactual corpus pair must have two worlds and matching query fields")
        catalog[pair] = {k: [x, worlds[1][k]] for k, x in worlds[0].items() if x != worlds[1][k]}
        if not catalog[pair]:
            raise ValueError("No difference between counterfactual answers")
    return catalog


def critical_score(worlds, fields):
    results = {}
    for field in fields:
        values = []
        reasons = []
        for w in (0, 1):
            if w not in worlds:
                value, reason = None, "world_not_run"
            else:
                state = worlds[w]["state"]
                value = state["terminal_correct_fields"].get(field)
                reason = None if value is not None else (
                    "terminal_not_reached" if state["terminal_format"] is None else "field_not_scored")
            values.append(value)
            reasons.append(reason)
        results[field] = {"world_correct": values, "unobserved_reason": reasons,
                          "both_correct": None if None in values else all(values)}
    return results


def summarize(rows, cases, corpus_hash):
    by_id = {c["id"]: c for c in cases}
    catalog = counterfactual_catalog(cases)
    cohorts = {}
    seen = set()
    for r in rows:
        c = by_id[r["case"]]
        cfg = r["config"]
        if cfg["cases_sha256"] != corpus_hash or c["domain"] != r["domain"] or c["level"] != r["level"]:
            raise ValueError("Record differs from frozen dataset")
        key = fingerprint(cfg)
        identity = (key, r["case"], r["condition"])
        if identity in seen:
            raise ValueError("Repeated case/condition in one configuration")
        seen.add(identity)
        cohort = cohorts.setdefault(key, {"model": cfg["model"], "agent": cfg["agent"], "receiver": cfg["receiver"],
                                          "episodes": [], "contrasts": [], "worlds": [], "length_profiles": []})
        cohort["episodes"].append(episode(r, c))
    for cohort in cohorts.values():
        details = cohort["episodes"]
        cohort["by_level"] = aggregate_levels(details)
        groups = defaultdict(list)
        worlds = defaultdict(dict)
        lengths = defaultdict(dict)
        for r in details:
            groups[r["domain"]].append(r)
            if r["world"] == "length":
                lengths[r["pair_id"], r["condition"]][r["history_plies"]] = r["passed"]
            elif r["pair_id"] is not None and r["world"] in (0, 1):
                worlds[r["pair_id"], r["condition"]][r["world"]] = r
        for domain, subset in groups.items():
            observed = {r["condition"] for r in subset}
            for a, b in PLAN_CONTRASTS if domain == "planning" else STATE_CONTRASTS:
                if a in observed or b in observed:
                    cohort["contrasts"].append({"domain": domain, **paired(subset, a, b)})
        for (pair, mode), observed_worlds in sorted(worlds.items()):
            outcomes = {w: detail["passed"] for w, detail in observed_worlds.items()}
            missing = sorted({0, 1} - outcomes.keys())
            cohort["worlds"].append({"pair": pair, "condition": mode, "world_results": outcomes,
                                     "missing": missing, "both_pass": None if missing else all(outcomes.values()),
                                     "critical_fields": critical_score(observed_worlds, catalog[pair])})
        cohort["unmeasured_counterfactual_pairs"] = sorted(catalog.keys() - {pair for pair, _ in worlds})
        for (family, mode), outcomes in sorted(lengths.items()):
            cohort["length_profiles"].append({"family": family, "condition": mode,
                "outcomes_by_plies": outcomes, "missing_plies": sorted({4, 8, 16, 32} - outcomes.keys())})
    return {"cases_sha256": corpus_hash, "counterfactual_field_gold_w0_w1": catalog, "cohorts": cohorts}


def show(value):
    if value is None:
        return "—"
    if type(value) is bool:
        return "对" if value else "错"
    return str(value).replace("|", "／").replace("\n", " ")


def markdown(summary):
    lines = ["# 多轮盲棋开发实验", "", "下列分母只含实际运行的实例。首次检查点错误是首次观测到的错误，"
             "检查点只查询指定字段。状态题以终点为主分，逐轮错误另列。规划的实际续着在有效首着执行且防守已送达时可观测。"
             "given_plan由裁判提供并执行首着，其首着指标未观测，续行诊断单列。",
             "提供首着即终局的题目标为diagnostic_not_applicable，排除严格通过率分母。",
             "", "同一题、同一执行配置的两种条件构成一对。关卡含同源变体，百分比不能作独立样本估计。"
             " — 表示该项未观测。"]
    for key, cohort in summary["cohorts"].items():
        rows = cohort["episodes"]
        lines += ["", f"## {cohort['model']} · {cohort['agent']} → {cohort['receiver']} · {key[:8]}", "",
                  "| 范围 | 级别 | 条件 | 严格通过 | 终点或规划首着格式有效／可观测 | 实际调用 | 已记 token |",
                  "|---|---:|---|---:|---:|---:|---:|"]
        for g in cohort["by_level"]:
            lines.append(f"| {g['domain']} | {g['level']} | {g['condition']} | {g['passed']}/{g['count']} | "
                         f"{g['format_valid']}/{g['format_observed']} | {g['calls']} | {g['known_tokens']} |")
        lines += ["",
                  "| 题目 | 条件 | 通过 | 首错轮次或首着 | 终点字段错误或承诺及执行 | 运行状态 | 调用／已记 token／触顶 |",
                  "|---|---|---|---|---|---|---|"]
        for row in sorted(rows, key=lambda x: (x["case"], x["condition"])):
            if "state" in row:
                state = row["state"]
                first = state["first_observed_error"]
                step = f"{first['turn']} ({', '.join(first['wrong_fields'])})" if first else (
                    "已查均对" if state["probes"] else "—")
                desc = ("终点格式 " + show(state["terminal_format"]) + "，错字段 "
                        + (", ".join(state["failed_terminal_fields"]) or "—"))
            else:
                plan = row["plan"]
                step = f"{show(plan['root_move'])}，获胜 {show(plan['first_winning'])}"
                desc = (f"格式 {show(plan['root_format'])}，首着应对 {show(plan['root_correct'])}/{show(plan['root_required'])}"
                        f"，续着 {plan['continuation_decisions']}，执行 {show(plan['execution'])}")
                if plan["root_source"] == "referee":
                    step = f"裁判提供 {plan['provided_move']}，模型首着未观测"
                    desc = (f"续着格式 {plan['continuation_format_valid']}/{plan['continuation_decisions']}"
                            f"，执行 {show(plan['execution'])}")
            budget = row["budget"]
            status = row["status"] + (" / " + row["protocol_error"] if row["protocol_error"] else "")
            if not budget["usage_complete"]:
                status += " / 记账不完整"
            score = row["passed"] if row["applicable"] else None
            lines.append("| " + " | ".join(map(show, (row["case"], row["condition"], score, step,
                desc, status, f"{budget['calls']}／{budget['known_tokens']}／{budget['length_stops']}"))) + " |")
        lines += ["", "| 范围 | 同题条件 | 已配对 | 改善／退步 | 均对／均错 | 缺前／缺后 |",
                  "|---|---|---:|---:|---:|---:|"]
        for p in cohort["contrasts"]:
            lines.append(f"| {p['domain']} | {p['before']} → {p['after']} | {p['paired']} | {p['gain']}/{p['loss']} | "
                         f"{p['both_pass']}/{p['both_fail']} | {len(p['missing_before'])}/{len(p['missing_after'])} |")
        worlds = cohort["worlds"]
        if cohort["length_profiles"]:
            lines += ["", "| 同源长度题 | 条件 | 4 半回合 | 8 半回合 | 16 半回合 | 32 半回合 |",
                      "|---|---|---|---|---|---|"]
            for profile in cohort["length_profiles"]:
                cells = [show(profile["outcomes_by_plies"].get(n)) for n in (4,8,16,32)]
                lines.append("| " + " | ".join([profile["family"], profile["condition"], *cells]) + " |")
        complete = [r for r in worlds if r["both_pass"] is not None]
        if worlds:
            lines += ["", "| 反事实题对 | 条件 | 正确答案发生变化的字段 | 正确值 w0 → w1 | w0／w1 答对 | 双边通过／可观测字段 |",
                      "|---|---|---|---|---|---:|"]
            all_observed = []
            for w in worlds:
                values = w["critical_fields"]
                observed = [v["both_correct"] for v in values.values() if v["both_correct"] is not None]
                all_observed.extend(observed)
                gold = summary["counterfactual_field_gold_w0_w1"][w["pair"]]
                gold_cells = [" → ".join(json.dumps(x, ensure_ascii=False) for x in gold[k]) for k in values]
                scores = ["／".join(show(x) for x in v["world_correct"]) for v in values.values()]
                lines.append("| " + " | ".join([w["pair"], w["condition"], "<br>".join(values),
                    "<br>".join(gold_cells), "<br>".join(scores), f"{sum(observed)}/{len(observed)}"]) + " |")
            lines += ["", f"按“题对 × 条件 × 变化字段”计，两个世界均答对 {sum(all_observed)}/{len(all_observed)}。"
                      "这些字段共享题源和棋规，分母用于描述观测覆盖。"
                      f"语料共 {len(summary['counterfactual_field_gold_w0_w1'])} 个反事实题对，本配置有 "
                      f"{len(cohort['unmeasured_counterfactual_pairs'])} 个题对未运行。缺任一世界或缺终点评分时显示 —。"]
        totals = {k: sum(r["budget"][k] for r in rows) for k in ("calls", "known_tokens", "length_stops")}
        lines += ["", f"本配置共 {len(rows)} 个实例、{totals['calls']} 次生成、{totals['known_tokens']} 个已记 token，"
                  f"{totals['length_stops']} 次输出触顶。实际具备两个反事实世界的“题对×条件”有 {len(complete)} 个，"
                  f"其中双题均通过 {sum(r['both_pass'] for r in complete)} 个，另有 {len(worlds)-len(complete)} 个只测一侧。",
                  "逐题字段、分支、原始记账异常、双世界结果及未配对题号均列在 summary.json 中。"]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path, nargs="+")
    parser.add_argument("--data", type=Path, default=dataset("v3"))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    raw = (args.data / "cases.jsonl").read_bytes()
    corpus_hash = sha256(raw).hexdigest()
    if json.loads((args.data / "manifest.json").read_bytes())["sha256"] != corpus_hash:
        raise ValueError("Incomplete or changed frozen corpus")
    cases = [json.loads(s) for s in raw.splitlines()]
    rows = []
    inputs = {}
    for path in args.inputs:
        content = path.read_bytes()
        inputs[str(path.resolve())] = sha256(content).hexdigest()
        rows.extend(json.loads(s) for s in content.splitlines() if s.strip())
    if not rows:
        parser.error("No measured episodes")
    summary = summarize(rows, cases, corpus_hash)
    summary["input_sha256"] = inputs
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (args.out / "report.md").write_text(markdown(summary), encoding="utf-8")
    print(f"{len(rows)} episodes in {len(summary['cohorts'])} configuration(s).")


if __name__ == "__main__":
    main()
