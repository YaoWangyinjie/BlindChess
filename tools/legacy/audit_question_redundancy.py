"""Read-only structural inventory; no chess solving, model calls or deletion."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "blindchess_v5/validation/redundancy_20261201"


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def fingerprint(value):
    return sha256(encoded(value)).hexdigest()


def read_cases(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def save(name, value):
    (OUT / name).write_bytes(encoded(value))


def event_content(event):
    return {k: v for k, v in event.items() if k not in {"id", "seq"}}


def coop_projection(case):
    """Only target evidence and its distribution, not total distractor volume."""
    target = case["query"]["game"]
    events = {e["id"]: e for e in case["events"]}
    return {"initial": case["initial_fens"][target], "query": case["query"],
            "target_events": [event_content(e) for e in case["events"] if e["game"] == target],
            "distributed_target_views": {r: [event_content(events[e]) for e in ids if events[e]["game"] == target]
                                         for r, ids in case["private_views"].items()}}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    v4_path = ROOT / "blindchess_v4/data/expanded150/cases.jsonl"
    v5_path = ROOT / "blindchess_v5/data/effective48_r3/cases.json"
    v4, v5 = read_cases(v4_path), json.loads(v5_path.read_bytes())
    by_id = {c["id"]: c for c in v4}
    v3 = {c["id"]: c for c in read_cases(ROOT / "blindchess_v3/data/cases.jsonl")}
    projections = defaultdict(list)
    full = defaultdict(list)
    mirror, optional_coop = [], []
    for case in v4:
        keys = ("domain", "initial_fens", "initial_fen", "events", "query", "checkpoints", "private_views",
                "role_directory", "update", "mate_in", "background_updates")
        full[fingerprint({k: case[k] for k in keys if k in case})].append(case["id"])
        provenance = case.get("provenance")
        if isinstance(provenance, dict) and provenance.get("transformation"):
            parent = by_id[provenance["parent_case"]]
            mirror.append({"id": case["id"], "parent": provenance["parent_case"],
                           "parent_delay_events": len(parent.get("background_updates", [])),
                           "variant_delay_events": len(case.get("background_updates", [])),
                           "also_changes_delay": len(parent.get("background_updates", [])) != len(case.get("background_updates", [])),
                           "reason": "symmetry_robustness_variant_not_independent_planning_mechanism"})
        if case["domain"] == "cooperation":
            projections[fingerprint(coop_projection(case))].append(case)
    redundant_groups = []
    for group in projections.values():
        if len(group) < 2:
            continue
        group.sort(key=lambda c: c["level"])
        keep = group[0]
        required_payloads = []
        for member in group:
            lookup = {e["id"]: e for e in member["events"]}
            roles = set(member["metadata"]["required_role_by_dependency"].values())
            required_payloads.append(fingerprint({"initial": member["initial_fens"], "query": member["query"],
                "roles": {r: [lookup[e] for e in member["private_views"][r]] for r in sorted(roles)}}))
        assert len(set(required_payloads)) == 1
        redundant_groups.append({"keep": keep["id"], "members": [c["id"] for c in group],
                                 "levels": [c["level"] for c in group],
                                 "total_events": [len(c["events"]) for c in group],
                                 "target_evidence_and_role_assignment_equal": True,
                                 "required_role_complete_initial_and_event_payloads_equal": True})
        for case in group[1:]:
            optional_coop.append({"id": case["id"], "parent": keep["id"],
                                  "reason": "same_target_evidence_and_required_role_inputs; extra_other-game_distractors"})
    legacy = [c for c in v4 if c.get("legacy_id") in v3]
    # Inherited versioned assets, not extra questions to concatenate with v4.
    legacy_equal = []
    for case in legacy:
        before = v3[case["legacy_id"]]
        keys = ("initial_fens", "initial_fen", "events", "query", "checkpoints", "update", "mate_in")
        if all(case.get(k) == before.get(k) for k in keys):
            legacy_equal.append(case["id"])
    matched = []
    for case in v5:
        if case["domain"] == "cooperation":
            parent = next(c for c in v5 if c["domain"] == "dialogue" and
                          (c["level"], c["world"]) == (case["level"], case["world"]))
            keys = ("initial_fens", "events", "final_query")
            assert all(case[k] == parent[k] for k in keys)
            matched.append({"dialogue": parent["id"], "cooperation": case["id"],
                            "classification": "retain_as_matched_information_access_control_not_independent_source"})
    deferred = {r["id"] for r in mirror + optional_coop}
    retained = [c["id"] for c in v4 if c["id"] not in deferred]
    conservative_deferred = {r["id"] for r in optional_coop}
    conservative = [c["id"] for c in v4 if c["id"] not in conservative_deferred]
    source_set = {c["source_group"] for c in v4 if c["id"] in retained}
    assert source_set == {c["source_group"] for c in v4}
    # Never break a counterfactual pair/quartet at a selected level.
    bundles = defaultdict(list)
    for c in v4:
        if c.get("pair_id"):
            bundles[c["pair_id"]].append(c["id"])
    assert all(not (set(ids) & set(retained)) or set(ids) <= set(retained) for ids in bundles.values())
    result = {"method": "static_payload_and_provenance_audit; no_solving_or_agent_inference",
              "v4_instances": len(v4), "v5_active_instances": len(v5),
              "exact_v4_payload_duplicate_groups": [ids for ids in full.values() if len(ids) > 1],
              "legacy_v3_reused_in_v4": len(legacy_equal), "legacy_ids": legacy_equal,
              "v4_target_projection_groups": redundant_groups,
              "v4_optional_mirror_variants": mirror, "v4_optional_distractor_variants": optional_coop,
              "v5_intentional_matched_controls": matched,
              "v5_old_draft_instances_excluded_from_active_loader": 96,
              "recommendation": "retain archives; optional reduced core; no deletion or loader change",
              "candidate_core_count": len(retained), "candidate_core_source_groups": len(source_set),
              "recommended_conservative_core_count": len(conservative),
              "mirror_variants_also_changing_delay": sum(r["also_changes_delay"] for r in mirror),
              "source_hashes": {str(p.relative_to(ROOT)): sha256(p.read_bytes()).hexdigest() for p in (v4_path, v5_path)},
              "limitations": ["No empirical item-response redundancy estimated", "Symmetry variants may measure robustness",
                              "Background variants remain useful for targeted distraction controls", "Do not delete paired worlds based on pass/fail"]}
    save("audit_v2.json", result)
    save("candidate_compact121.json", {"status": "optional_module_split_not_default", "source": result["source_hashes"],
                                 "retained_case_ids": retained, "optional_module_case_ids": sorted(deferred),
                                 "pair_integrity_preserved": True, "source_groups_preserved": True,
                                 "caveat": "11 planning variants also extend delay; retain them in an explicit delay/robustness module"})
    save("candidate_core134.json", {"status": "recommended_proposal_only_not_default", "source": result["source_hashes"],
                                   "retained_case_ids": conservative, "optional_module_case_ids": sorted(conservative_deferred),
                                   "pair_integrity_preserved": True, "source_groups_preserved": True})
    print(json.dumps({"v4": len(v4), "v5": len(v5), "exact_duplicates": result["exact_v4_payload_duplicate_groups"],
                      "optional_mirrors": len(mirror), "optional_background_variants": len(optional_coop),
                      "recommended_core": len(conservative), "optional_compact_core": len(retained),
                      "mirrors_also_changing_delay": sum(r["also_changes_delay"] for r in mirror), "retained_sources": len(source_set),
                      "v5_matched_controls": len(matched), "v3_reused": len(legacy_equal)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
