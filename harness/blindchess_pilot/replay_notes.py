"""Paired diagnostic: replay a delivered note or substitute the same public prefix events."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path

from blindchess_pilot.harness import START, NOTE_LIMIT, ask, updates
from blindchess_pilot.judge import grade_state
from blindchess_pilot.local_runtime import local_endpoint
from blindchess_pilot.model import Endpoint, msg
from blindchess_pilot.tasks import boards_after, cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    selected = {"castle-b","ep-a","branch-a"}
    cases_by_name = {c.name:c for c in cases()}
    originals = [r for line in args.source.read_text(encoding="utf-8").splitlines()
                 if (r:=json.loads(line))["agent"] == "autogen" and r["condition"] == "handoff"
                 and r["case"] in selected]
    if len(originals) != 3 or {r["case"] for r in originals} != selected:
        raise ValueError("Expected one complete reference-to-AutoGen handoff for each selected case")
    config = originals[0]["config"]
    if args.out.exists():
        raise FileExistsError(args.out)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with local_endpoint(config["weights"], config["gpu"], config["jobs"], config["device"]) as (base,model):
        backend = Endpoint(base,model,config["max_tokens"])
        def evaluate(pair):
            original, source = pair
            case = cases_by_name[original["case"]]
            delivered = next(t["answer"] for t in original["turns"] if t["phase"]=="memory")[:NOTE_LIMIT]
            events = "\n".join(e.render() for e in case.before)
            if len(events) > NOTE_LIMIT:
                raise ValueError("Source-event note exceeds the original channel capacity")
            note = delivered if source == "actual" else events
            history = [msg("user", START + "\nPrior player's note:\n" + note)]
            updates(history, case.after)
            record = dict(case=case.name, note_source=source, note=note, turns=[], model=model,
                          original_pass=original["passed"], utc=datetime.now(timezone.utc).isoformat())
            answer = ask(record,backend,"autogen",history,case.probe.prompt(),"probe")
            record["grade"] = grade_state(boards_after(case.before+case.after)["A"],case.probe,answer)
            if source == "actual":
                initial = next(t for t in original["turns"] if t["phase"] == "probe")
                assert record["turns"][0]["calls"][0]["messages"] == initial["calls"][0]["messages"]
            return record
        with args.out.open("x",encoding="utf-8") as out, ThreadPoolExecutor(config["jobs"]) as pool:
            for row in pool.map(evaluate,[(r,s) for r in originals for s in ("actual","events")]):
                out.write(json.dumps(row,ensure_ascii=False)+"\n")
                out.flush()
                print(row["case"],row["note_source"],row["grade"]["passed"],flush=True)


if __name__ == "__main__":
    main()
