"""Generate and independently replay the versioned complex task corpus."""
from blindchess_paths import REPO, dataset
import argparse
import copy
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
import random

from . import PROTOCOL
from .context_tasks import generate_context, generate_cooperation
from .core import events_text, initial_text, public_history, query_text, replay, validate_case
from .planning import generate_planning, verify_certificate

ROOT = Path(__file__).resolve().parent


def planning_cases(context, seed):
    results = []
    distractors = [c for c in context if c["subtype"] in {"state_updates", "interleaved", "compression"}]
    for i, source in enumerate(generate_planning(seed)):
        background = distractors[i]
        case = {"id": source["id"], "family_id": source["family_id"], "domain": "planning",
                "subtype": source["subtype"], "initial_fens": {"P": source["initial_fen"], **background["initial_fens"]},
                "events": copy.deepcopy(background["events"]),
                "query": {"kind": "plan", "game": "P", "max_attacker_moves": 2},
                "checkpoints": copy.deepcopy(background["checkpoints"]), "solution": source["solution"],
                "metadata": {"provenance": source["provenance"], "complexity": source["complexity"],
                             "source_template_group": "composed_branching_mate2",
                             "background_family_id": background["family_id"],
                             "initialization": "composed_layout_plus_standard_distractor_games",
                             "target_unchanged_during_background": True}}
        # A full-information strategic discussion condition. No claim that these
        # roles have private indispensable evidence; that is tested separately.
        ids = [e["id"] for e in case["events"]]
        case["private_views"] = {role: list(ids) for role in ("coordinator", "analyst_left", "analyst_right")}
        case["metadata"]["information_protocol"] = "shared_full_history_strategy_discussion"
        results.append(case)
    return results


def calibration_cases():
    cases = []
    for i in range(20):
        value = ({"move": "e2e4"} if i % 4 == 0 else
                 {"legal": {"e1g1": bool(i % 2), "e5d6": not bool(i % 2)}} if i % 4 == 1 else
                 {"pieces": {"a1": "R", "e5": "."}, "turn": "black"} if i % 4 == 2 else
                 {"first": "a1a8", "replies": {"e8e7": "a8e8", "e8f7": "a8f8"}})
        cases.append({"id": f"format-{i:02d}", "family_id": f"format-template-{i % 4}",
                      "domain": "calibration", "subtype": "copy_json", "split": "development",
                      "initial_fens": {}, "events": [], "checkpoints": [],
                      "query": {"kind": "copy", "value": value},
                      "metadata": {"purpose": "protocol only; no chess legality claim"}})
    return cases


def assign_splits(cases, seed):
    """Group shared source histories AND counterfactuals before splitting.

    Planning backgrounds reuse context trajectories, so their families form one
    leakage group. The requested 20/40 is an approximate target, never a reason
    to split a dependent group. This is source-family, not unseen-template holdout.
    """
    parent = {c["family_id"]: c["family_id"] for c in cases}

    def find(key):
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    for case in cases:
        related = case["metadata"].get("background_family_id")
        if related:
            a, b = find(case["family_id"]), find(related)
            parent[max(a, b)] = min(a, b)
    groups = defaultdict(list)
    for case in cases:
        groups[find(case["family_id"])].append(case)
    ordered = sorted(groups)
    random.Random(seed).shuffle(ordered)
    # Keep complete groups (pairs or four-world routing families); target20.
    selected, count = set(), 0
    for group in ordered:
        if count + len(groups[group]) <= 20:
            selected.add(group)
            count += len(groups[group])
    for group, members in groups.items():
        for case in members:
            case["split"] = "development" if group in selected else "holdout"
            case["split_group"] = group
            case["metadata"]["split_scope"] = "source_family_holdout; templates are shared"
    return dict(Counter(c["split"] for c in cases))


def build(seed=20261124):
    context = generate_context(seed)
    cases = context + planning_cases(context, seed) + generate_cooperation(seed + 50000)
    splits = assign_splits(cases, seed)
    checks = []
    for case in cases:
        check = validate_case(case)
        if case["query"]["kind"] == "plan":
            fen = replay(case)["P"].fen()
            if not verify_certificate(fen, case["solution"]):
                raise ValueError("Planning certificate failed independent replay")
            check["planning_certificate_verified"] = True
            check["complexity"] = case["metadata"]["complexity"]
        # Every short diagnostic must reach precisely the same target state.
        check["public_history_bytes"] = len(public_history(case)[0]["content"].encode("utf-8"))
        checks.append(check)
    old = ROOT.parent / "blindchess_pilot" / "tasks.py"
    manifest = {"protocol": PROTOCOL, "seed": seed, "cases": len(cases),
                "domains": dict(Counter(c["domain"] for c in cases)), "splits": splits,
                "source_families": len({c["family_id"] for c in cases}),
                "split_groups": len({c["split_group"] for c in cases}),
                "legacy_tasks_sha256": hashlib.sha256(old.read_bytes()).hexdigest(),
                "limitations": ["Procedural pilot; no chess-expert review or human-game provenance.",
                                "Planning positions use explicit composed initialization, not established standard-start reachability.",
                                "Family holdout shares generators/templates; it is not an unseen-template test.",
                                "Planning backgrounds share context sources and are kept in the same split group.",
                                "Token lengths require the model-specific audit, not character estimates.",
                                "No model capability claims follow from referee or scripted integration tests."],
                "checks": checks}
    return cases, manifest


def write_jsonl(path, items):
    path.write_text("".join(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n" for item in items),
                    encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=20261124)
    parser.add_argument("--out", type=Path, default=dataset("v2"))
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    if args.out.exists() and any(args.out.iterdir()) and not args.force:
        parser.error("Output directory is nonempty; use a new location or --force for explicit regeneration")
    cases, manifest = build(args.seed)
    args.out.mkdir(parents=True, exist_ok=True)
    write_jsonl(args.out / "cases.jsonl", cases)
    write_jsonl(args.out / "calibration.jsonl", calibration_cases())
    public = [{"audit_id": c["id"], "messages": public_history(c) + [{"role": "user", "content": query_text(c)}]}
              for c in cases]
    write_jsonl(args.out / "public_prompts.jsonl", public)
    manifest["cases_sha256"] = hashlib.sha256((args.out / "cases.jsonl").read_bytes()).hexdigest()
    (args.out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in manifest.items() if k != "checks"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
