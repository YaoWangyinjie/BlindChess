"""Read-only corpus inventory and source-overlap audit for benchmark preparation."""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

import chess


ROOT = Path(__file__).resolve().parents[1]


def inventory(relative, family_key):
    path = ROOT / relative
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    counts = Counter(row["id"] for row in rows)
    if max(counts.values()) != 1:
        raise ValueError("Duplicate IDs in " + relative)
    return rows, {"path": relative, "sha256": sha256(path.read_bytes()).hexdigest(),
                  "instances": len(rows), "domains": dict(Counter(r["domain"] for r in rows)),
                  "declared_families": dict(Counter(r[family_key] for r in rows)),
                  "independent_families_verified": False,
                  "splits": dict(Counter(r.get("split", "development") for r in rows))}


def normalized_positions(rows):
    standard = " ".join(chess.STARTING_FEN.split()[:4])
    positions = defaultdict(list)
    for row in rows:
        fens = list(row.get("initial_fens", {}).values())
        if "initial_fen" in row:
            fens.append(row["initial_fen"])
        for fen in set(fens):
            board = chess.Board(fen)
            if not board.is_valid():
                raise ValueError("Invalid initial position in " + row["id"])
            key = " ".join(board.fen().split()[:4])
            if key != standard:
                positions[key].append(row["id"])
    return positions


def audit():
    old, old_summary = inventory("blindchess_v2/data/cases.jsonl", "family_id")
    current, current_summary = inventory("blindchess_v3/data/cases.jsonl", "family")
    split_groups = defaultdict(set)
    templates = defaultdict(set)
    for row in old:
        split_groups[row["split_group"]].add(row["split"])
        templates[row["metadata"]["source_template_group"]].add(row["split"])
    groups_crossing_splits = sorted(k for k, v in split_groups.items() if len(v) > 1)
    old_positions, current_positions = normalized_positions(old), normalized_positions(current)
    overlaps = [{"position_sha256": sha256(key.encode()).hexdigest(),
                 "v2_cases": old_positions[key], "v3_cases": current_positions[key]}
                for key in sorted(old_positions.keys() & current_positions.keys())]
    return {"date": "2026-11-29", "scope": "corpus_preparation_audit", "model_generations": 0,
            "corpora": [old_summary, current_summary],
            "v2_split_groups": len(split_groups), "v2_groups_crossing_splits": groups_crossing_splits,
            "v2_templates_shared_across_splits": sorted(k for k, v in templates.items() if len(v) > 1),
            "cross_version_nonstandard_initial_positions": overlaps,
            "current_state_event_lengths": dict(sorted(Counter(len(r["events"]) for r in current if "events" in r).items())),
            "limitations": ["Shared positions are review flags, not proof of answer contamination.",
                            "Absent matches do not establish source independence; transformations and shared generators need review.",
                            "Token lengths require the selected model tokenizer and rendered agent prompts.",
                            "v4 reuses v3 cases; versions must not be added as independent samples."],
            "proposed_scale": {"development_families": 30, "test_families": 150,
                               "test_instances": 250, "systems": 4, "repeats": 3,
                               "episodes_per_backbone_before_ablations": 3000},
            "formal_test_ready": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    report = audit()
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("x", encoding="utf-8") as file:
            file.write(text + "\n")
    else:
        print(text)
    if report["v2_groups_crossing_splits"]:
        raise SystemExit("Source groups cross development and holdout splits")


if __name__ == "__main__":
    main()
