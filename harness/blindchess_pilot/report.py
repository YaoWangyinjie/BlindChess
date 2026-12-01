"""Describe completed runs. Post-hoc envelope diagnostics never alter the stored score."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re

from blindchess_pilot.judge import grade_plan, grade_refutation, grade_state, parse
from blindchess_pilot.tasks import boards_after, cases


def unfence(answer):
    match = re.fullmatch(r"\s*```(?:json)?\s*\n(.*?)\n\s*```\s*", answer, re.I | re.S)
    return match.group(1) if match else answer


def summarize(files):
    items = {case.name:case for case in cases()}
    totals = defaultdict(Counter)
    families = defaultdict(Counter)
    games = []
    pair_results = defaultdict(dict)
    for path in files:
        for line in path.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            if "case" not in r:
                games.append({k:r[k] for k in ("white","black","moves","status","loser","result") if k in r})
                continue
            group = (r["config"]["model"], r["agent"],r["condition"],r["prefix_agent"],
                     r["config"].get("json_calibration", False))
            t = totals[group]
            t["episodes"] += 1
            for turn in r["turns"]:
                for call in turn["calls"]:
                    t["calls"] += 1
                    for field in ("prompt_tokens","completion_tokens"):
                        if field in call.get("usage",{}):
                            t[field] += call["usage"][field]
                        else:
                            t["missing_"+field] += 1
            if r["status"] != "scored":
                t["errors"] += 1
                continue
            t["strict"] += int(r["passed"])
            if r["case"].endswith(("-a", "-b")):
                pair_results[(str(path),group,r["family"])][r["case"][-1]] = r["passed"]
            f = families[(*group,r["family"])]
            f["strict"] += int(r["passed"])
            f["scored"] += 1
            answer = next(turn["answer"] for turn in r["turns"] if turn["phase"]=="probe")
            t["raw_nonempty_json_object"] += bool(parse(answer))
            clean = unfence(answer)
            t["fenced"] += clean != answer
            case = items[r["case"]]
            board = boards_after(case.before + case.after)["A"]
            if case.probe.kind == "plan":
                ok = grade_plan(board, clean)[0]["passed"]
            elif case.probe.kind == "refute":
                ok = grade_refutation(board, clean)["passed"]
            else:
                ok = grade_state(board, case.probe, clean)["passed"]
            t["unfenced_probe"] += int(ok)
    for (_, group, _), members in pair_results.items():
        if set(members) == {"a","b"}:
            totals[group]["complete_pairs"] += 1
            totals[group]["both_correct"] += int(all(members.values()))
    keys = ("model","agent","condition","prefix_agent","json_calibration")
    return {"systems":[dict(zip(keys,group), **counts)
                       for group,counts in totals.items()],
            "families":[dict(zip((*keys,"family"),group), **counts)
                        for group,counts in families.items()], "matches":games}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("files", nargs="+", type=Path)
    args = parser.parse_args()
    print(json.dumps(summarize(args.files),ensure_ascii=False,indent=2))
