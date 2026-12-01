"""Audit the frozen ten-item pilot from answer records, without re-running models."""
import argparse
from collections import defaultdict
import csv
import json
from pathlib import Path

from blindchess_pilot.harness import NOTE_LIMIT
from blindchess_pilot.judge import grade_plan, grade_refutation, grade_state, parse
from report import unfence
from blindchess_pilot.tasks import Probe, boards_after, cases


def embedded_state_answer(board, probe, text):
    """Diagnostic only: exactly one complete object with the requested state fields."""
    decoder = json.JSONDecoder()
    candidates = []
    for i, char in enumerate(text):
        if char != "{":
            continue
        try:
            _, length = decoder.raw_decode(text[i:])
        except (ValueError, RecursionError):
            continue
        snippet = text[i:i+length]
        if set(parse(snippet)) == set(probe.targets):
            candidates.append(snippet)
    if len(candidates) == 1:
        return grade_state(board, probe, candidates[0])["passed"]
    return None


def extract(record, case):
    turns = {t["phase"]: t for t in record["turns"]}
    raw = turns["probe"]["answer"]
    clean = unfence(raw)
    board = boards_after(case.before + case.after)["A"]
    prefix = boards_after(case.before)["A"]
    before = turns["checkpoint"]["answer"]
    checkpoint = record["checkpoint"]["passed"]
    check_clean = grade_state(prefix, Probe("squares", ("f3","e5")), unfence(before))["passed"]
    note = turns.get("memory", {}).get("answer", "")
    if case.probe.kind == "plan":
        grade, _ = grade_plan(board, clean)
        details = grade.get("error") or ",".join(grade.get("failed_defenses", []))
    elif case.probe.kind == "refute":
        grade = grade_refutation(board, clean)
        details = grade.get("error") or grade.get("mating_reply", "")
    else:
        grade = grade_state(board, case.probe, clean)
        details = ",".join(key for key, correct in grade["fields"].items() if not correct)
    passed = record["passed"]
    if passed:
        failure = "pass"
    elif grade["passed"] and clean != raw:
        failure = "probe_envelope"
    elif grade["passed"] and case.probe.kind == "plan":
        failure = "execution"
    elif not parse(clean):
        failure = "probe_unreadable_or_empty"
    else:
        failure = {"plan":"plan_certificate", "refute":"defense",
                   "legal":"legality", "squares":"piece_or_schema"}[case.probe.kind]
    calls = [c for t in record["turns"] for c in t["calls"]]
    earlier = []
    for call in turns["probe"]["calls"][:-1]:
        content = unfence(call["text"])
        obj = parse(content)
        if case.probe.kind in ("legal", "squares") and set(obj) == set(case.probe.targets):
            correct = grade_state(board, case.probe, content)["passed"]
        elif case.probe.kind == "refute" and "defense" in obj:
            correct = grade_refutation(board, content)["passed"]
        elif case.probe.kind == "plan" and "first" in obj:
            correct = grade_plan(board, content)[0]["passed"]
        else:
            continue
        earlier.append(f"{call['role']}={'correct' if correct else 'wrong'}")
    embedded = (embedded_state_answer(board,case.probe,raw)
                if case.probe.kind in ("squares","legal") else None)
    if failure == "probe_unreadable_or_empty" and embedded is True:
        failure = "correct_object_in_prose"
    return dict(model=record["config"]["model"], agent=record["agent"], condition=record["condition"],
                sender=record["prefix_agent"], case=case.name, family=case.family,
                checkpoint_pass=checkpoint, checkpoint_after_unfence=check_clean,
                checkpoint_answer=before, checkpoint_gold=record["checkpoint"]["gold"],
                delivered_note=note[:NOTE_LIMIT], note_truncated=record.get("note_truncated",False),
                answer=raw, probe_after_unfence=grade["passed"],
                gold_or_certificate=grade.get("gold",grade), differing_fields_or_defense=details,
                intermediate_candidate_checks=" ".join(earlier),
                unique_embedded_state_correct=embedded,
                execute_answer=turns.get("execute",{}).get("answer",""),
                execute_mate=record.get("executed_mate"), passed=passed, final_failure=failure,
                first_failed_graded_phase="checkpoint" if not checkpoint else "none" if passed else
                "execute" if failure=="execution" else "probe",
                calls=len(calls), prompt_tokens=sum(c["usage"]["prompt_tokens"] for c in calls),
                completion_tokens=sum(c["usage"]["completion_tokens"] for c in calls),
                limited_calls=sum(c["finish"]=="length" for c in calls))


def write_tables(directory):
    items = {case.name:case for case in cases()}
    rows = []
    for file in sorted(directory.glob("*.jsonl")):
        for i,line in enumerate(file.read_text(encoding="utf-8").splitlines(),1):
            record = json.loads(line)
            if record["status"] != "scored":
                raise ValueError(f"{file.name}:{i}: {record.get('error', record['status'])}")
            row = extract(record,items[record["case"]])
            rows.append(dict(trace=f"{file.name}:{i}", **row))
    if not rows:
        raise ValueError("No completed runs")
    groups = defaultdict(dict)
    for row in rows:
        group = groups[(row["model"],row["agent"],row["condition"])]
        if row["case"] in group:
            raise ValueError("Duplicate episode")
        group[row["case"]] = row
    totals = []
    for (model,agent,condition), group in groups.items():
        if group.keys() != items.keys():
            raise ValueError(f"Incomplete group: {model}/{agent}/{condition}")
        full = groups[model,agent,"full"]
        pairs = [f for f in ("castle","ep","branch") if all(group[f+"-"+v]["passed"] for v in "ab")]
        lost = [k for k in items if full[k]["passed"] and not group[k]["passed"]]
        gained = [k for k in items if not full[k]["passed"] and group[k]["passed"]]
        totals.append(dict(model=model,agent=agent,condition=condition,
                           total=len(group),passed=sum(r["passed"] for r in group.values()),
                           checkpoint=sum(r["checkpoint_pass"] for r in group.values()),pairs=pairs,
                           lost_vs_full=lost,gained_vs_full=gained,
                           calls=sum(r["calls"] for r in group.values()),
                           input_tokens=sum(r["prompt_tokens"] for r in group.values()),
                           output_tokens=sum(r["completion_tokens"] for r in group.values())))
    with (directory/"steps.csv").open("w",encoding="utf-8-sig",newline="") as out:
        writer = csv.DictWriter(out,fieldnames=list(rows[0]))
        writer.writeheader()
        for row in rows:
            writer.writerow({k:json.dumps(v,ensure_ascii=False) if isinstance(v,dict) else v for k,v in row.items()})
    (directory/"comparison.json").write_text(json.dumps(totals,ensure_ascii=False,indent=2), encoding="utf-8")
    cell = {"pass":"✓","probe_envelope":"围栏","correct_object_in_prose":"提交格式","probe_unreadable_or_empty":"解析",
            "execution":"执行","plan_certificate":"计划","defense":"防守",
            "legality":"合法性","piece_or_schema":"格子"}
    lines = ["# 逐题比较", "",
             "每格显示严格通过或终题失败的位置。围栏表示剥除外层 Markdown 围栏即可得到正确终题答案。提交格式表示状态题正文包含唯一且正确的目标 JSON，但整条提交不合规。解析表示原提交无法作为非空对象判分。格子与合法性也包括字段或类型不符。中途错误可能在终题恢复，逐阶段原文和字段见 steps.csv。", ""]
    for model in sorted({k[0] for k in groups}):
        lines += ["## " + model, "", "| 接收方 | 条件 | " + " | ".join(items) + " | 整对 |",
                  "|" + "---|" * (len(items)+3)]
        for agent in ("bare","reference","smolagents","autogen"):
            for cond in ("full","summary","handoff"):
                group = groups.get((model,agent,cond))
                if not group:
                    continue
                pair_count = sum(all(group[f+"-"+v]["passed"] for v in "ab") for f in ("castle","ep","branch"))
                labels = [agent,cond,*[cell[group[k]["final_failure"]] for k in items],f"{pair_count}/3"]
                lines.append("| " + " | ".join(labels) + " |")
        lines += [""]
    (directory/"matrix.md").write_text("\n".join(lines)+"\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    write_tables(parser.parse_args().directory)
