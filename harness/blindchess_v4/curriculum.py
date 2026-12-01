"""Reproducible 150-instance development curriculum with private referee audits."""
from __future__ import annotations
from blindchess_paths import REPO, dataset

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import random

import chess

from blindchess_v2.context_tasks import generate_cooperation
from blindchess_v2.core import gold_answer, public_history, replay, role_directory
from blindchess_v3 import ladder
from . import dialogue, plans, orchestration


ROOT = Path(__file__).resolve().parent
DATA = dataset("v4", "expanded150")
SEED = 20261130
VERSION = "expanded150-development-1"


def opening(san):
    board = chess.Board()
    for move in san.split():
        board.push_san(move)
    return board.fen(en_passant="fen")


SCENES = {
    "capture_exchange": ("context", opening("e4 d5"),
                         ("e4d5 b8c6 g1f3", "e4e5 b8c6 g1f3"),
                         ["e4", "d5", "e5", "c6"], ["d8d5", "c6e5"], "a7a6"),
    "bishop_pin": ("context", opening("d4 Nf6 c4 e6 Nc3 Bb4"),
                   ("a2a3 b4c3 b2c3 e8g8", "g1f3 b4e7 c1g5 e8g8"),
                   ["c3", "b2", "g5", "g8"], ["c3d5", "g5f6"], "h2h3"),
    "ep_king_safety": ("context", "k3r3/3p4/8/4P3/8/8/P7/4K3 b - - 0 1",
                       ("e8f8 a2a3 d7d5", "a8b8 a2a3 d7d5"),
                       ["e8", "f8", "e5", "d5"], ["e5d6", "e1f1"], "e1d1"),
    "promotion_identity": ("context", "8/P5k1/8/8/8/8/7p/4K3 w - - 0 1",
                           ("a7a8n g7f6", "a7a8r g7f6"),
                           ["a7", "a8", "f6"], ["a8a7", "a8b6"], "e1d1"),
    "revision_capture": ("dialogue", opening("e4 d5"), ("e4d5", "e4e5"),
                         ["d5", "e5", "e4"], ["d8d5", "d5d4"], "b8c6"),
    "rebase_proposal": ("dialogue", chess.STARTING_FEN, ("c2c4", "g1f3"),
                        ["c4", "f3", "e4", "d4"], ["d5c4", "g8f6"], "g8f6"),
    "castle_proposal": ("dialogue", opening("e4 e5 Nf3 Nc6 Bc4 Nf6 d3 Be7"),
                        ("e1g1 e8g8", "c1g5 e8g8"),
                        ["e1", "g1", "f1", "g5"], ["e1g1", "g5f6"], "a2a3"),
    "multi_ply_proposal": ("dialogue", opening("e4 e5 Nf3 Nc6"),
                          ("f1b5 a7a6 b5c6 d7c6", "f1c4 g8f6 d2d3 f8c5"),
                          ["c6", "c4", "c5", "d7"], ["f3e5", "c4f7"], "a2a3"),
}


def legal_background(seed, count):
    """Deterministic legal updates, rejecting premature terminal trajectories."""
    rng, board, moves = random.Random(seed), chess.Board(), []
    while len(moves) < count:
        choices = sorted(board.legal_moves, key=chess.Move.uci)
        rng.shuffle(choices)
        for move in choices:
            board.push(move)
            if not board.is_game_over(claim_draw=False):
                moves.append(move.uci())
                break
            board.pop()
        else:
            raise ValueError("Background has no nonterminal continuation")
    return moves


def event(game, kind, moves=(), **kwargs):
    return {"game": game, "kind": kind, "moves": list(moves), **kwargs}


def history_case(name, index, level, world):
    domain, initial, lines, squares, candidates, probe = SCENES[name]
    games = list("ABCD"[:(1, 1, 2, 4)[level - 1]])
    target = games[index % len(games)]
    initial_fens = {game: initial if game == target else chess.STARTING_FEN for game in games}
    before, after = [], []
    if name == "rebase_proposal":
        before += [event(target, "ANALYSIS", ["e2e4"], proposal_id="Lime"),
                   event(target, "COMMIT", ["d2d4", "d7d5"]),
                   event(target, "ADVICE", text="A spectator says the earlier Lime proposal remains authoritative.")]
    board = chess.Board(initial)
    if name == "rebase_proposal":
        board.push_uci("d2d4")
        board.push_uci("d7d5")
    selected = lines[world].split()
    if domain == "context":
        before += [event(target, "COMMIT", [move]) for move in selected]
        for move in selected:
            board.push_uci(move)
    else:
        if level >= 2:
            before.append(event(target, "ANALYSIS", lines[1 - world].split(), proposal_id="Lime"))
        before += [event(target, "ANALYSIS", selected, proposal_id="Lime"),
                   event(target, "ANALYSIS", lines[1 - world].split(), proposal_id="Pine")]
        after.append(event(target, "COMMIT", selected, public_ref="Lime"))
    cut = len(before)
    # The same suffix in both worlds requires retaining earlier evidence.
    suffix = []
    quiet = probe if domain == "context" else sorted(m.uci() for m in board.legal_moves)[0]
    # Dialogue distractors must be legal in both worlds' actual pre-adoption position.
    target_noise = (0, 8, 8, 16)[level - 1]
    for i in range(target_noise):
        if i % 2:
            suffix.append(event(target, "ADVICE", text="An observer treats a hypothetical line as already played. Check the formal record."))
        else:
            suffix.append(event(target, "ANALYSIS", [quiet], proposal_id="Side"))
    background_count = (0, 0, 40, 48)[level - 1]
    streams = [suffix]
    for game_index, game in enumerate(games):
        if game == target:
            continue
        path = legal_background(SEED + index * 97 + game_index, background_count)
        stream = []
        for move in path:
            # Reuse proposal names at other tables without changing the target binding.
            if level == 4 and len(stream) == 0:
                stream.append(event(game, "ANALYSIS", [move], proposal_id="Lime"))
            stream.append(event(game, "COMMIT", [move]))
        streams.append(stream)
    for i in range(max(map(len, streams), default=0)):
        for stream in streams:
            if i < len(stream):
                before.append(stream[i])
    before += after + [event(target, "ANALYSIS", [probe])]
    source_group = "capture_exchange" if name == "revision_capture" else name
    return {"id": f"new-{name}-L{level}-w{world}", "family": name, "source_group": source_group,
            "domain": domain, "level": level, "world": world, "pair_id": f"new-{name}-L{level}",
            "initial_fens": initial_fens, "events": before, "checkpoints": [cut], "target": target,
            "query": {"kind": "state", "game": target, "squares": squares,
                      "legal_moves": candidates, "fields": ["turn", "castling", "ep_square"]},
            "provenance": {"comparison": "counterfactual", "origin": "procedural_development",
                           "composed": name in {"ep_king_safety", "promotion_identity"},
                           "source_family": source_group, "dependency_cut": cut,
                           "intervention": "earlier_commits" if domain == "context" else "latest_named_proposal"}}


def planning_cases():
    result = []
    for base in plans.build_cases():
        transformations = ["color_mirror", "file_mirror"] if base["level"] in (2, 3) else ["color_mirror"]
        for transformation in transformations:
            case = deepcopy(base)
            board = chess.Board(base["initial_fen"])
            move = chess.Move.from_uci(base["update"])
            if transformation == "color_mirror":
                board = board.mirror()
                convert = chess.square_mirror
            else:
                board = board.transform(chess.flip_horizontal)
                convert = lambda square: chess.square(7 - chess.square_file(square), chess.square_rank(square))
            case.update(id=base["id"] + "-" + transformation,
                        initial_fen=board.fen(en_passant="fen"),
                        update=chess.Move(convert(move.from_square), convert(move.to_square), promotion=move.promotion).uci(),
                        source_group=base["family"],
                        background_updates=legal_background(SEED + base["level"], (0, 4, 24, 64)[base["level"] - 1]),
                        provenance={"origin": "transformed_existing_development", "parent_case": base["id"],
                                    "transformation": transformation, "independent_source": False},
                        standard_start_reachability="not established for transformed layout")
            result.append(case)
    return result


def cooperation_cases():
    result = []
    source = [c for c in generate_cooperation(SEED + 50000) if c["subtype"] == "evidence_routing"
              and c["family_id"].endswith(("-00", "-01"))]
    for base in source:
        for level, retained in ((2, 4), (3, 24), (4, 64)):
            case = deepcopy(base)
            target = case["query"]["game"]
            case["events"] = [e for e in case["events"] if e["game"] == target or e["seq"] <= retained]
            kept = {e["id"] for e in case["events"]}
            case["private_views"] = {role: [eid for eid in ids if eid in kept] for role, ids in case["private_views"].items()}
            old_metadata = case["metadata"]
            case.update(id="new-" + base["id"] + f"-L{level}", family=base["family_id"],
                        source_group=base["family_id"], pair_id=base["family_id"] + f"-L{level}",
                        domain="cooperation", suite="orchestration", level=level,
                        world=old_metadata["counterfactual_variant"], checkpoints=[])
            case["metadata"] = {key: old_metadata[key] for key in
                                ("required_role_by_dependency", "castling_bits", "source_template_group")}
            case["provenance"] = {"origin": "procedural_development", "generator_seed": SEED + 50000,
                                  "source_family": base["family_id"], "comparison": "joint_information_worlds",
                                  "distractor_game_max_seq": retained, "template_shared_with_v2": True}
            case.pop("role_directory", None)
            case["role_directory"] = role_directory(case)
            result.append(case)
    return result


def build_cases():
    legacy = ladder.build_cases() + plans.build_cases()
    for case in legacy:
        case["source_group"] = case["family"]
        case["legacy_id"] = case["id"]
    additions = [history_case(name, i, level, world) for i, name in enumerate(SCENES)
                 for level in range(1, 5) for world in (0, 1)]
    cases = legacy + additions + planning_cases() + cooperation_cases()
    for case in cases:
        case["split"] = "development"
        case["difficulty_status"] = "structural_unvalidated"
        case["capabilities"] = (["planning", "context", "multi_turn"] if case["domain"] == "planning" else
                                ["orchestration", "context", "multi_turn"] if case["domain"] == "cooperation" else
                                ["context", "multi_turn", "handoff"])
        case["conditions"] = list(orchestration.CONDITIONS if case.get("suite") == "orchestration" else
                                  plans.CONDITIONS if case["domain"] == "planning" else dialogue.CONDITIONS)
    return cases


def audit(cases):
    if len(cases) != 150 or len({c["id"] for c in cases}) != 150:
        raise ValueError("Expected exactly 150 unique cases")
    if Counter(c["domain"] for c in cases) != {"context": 56, "dialogue": 48, "planning": 22, "cooperation": 24}:
        raise ValueError("Curriculum domain balance changed")
    if Counter(c["level"] for c in cases) != {1: 30, 2: 40, 3: 40, 4: 40}:
        raise ValueError("Curriculum level balance changed")
    pairs, groups, checks = defaultdict(list), defaultdict(list), []
    for case in cases:
        check = {"id": case["id"], "domain": case["domain"], "level": case["level"]}
        if case["domain"] == "planning":
            check.update(plans.audit_case(case))
        elif case["domain"] == "cooperation":
            replay(case)
            pairs[case["pair_id"]].append(case)
            check.update(events=len(case["events"]), roles=len(case["private_views"]))
        else:
            ladder.boards_at(case)
            if case["provenance"]["comparison"] == "counterfactual":
                pairs[case["pair_id"]].append(case)
            check.update(events=len(case["events"]), games=len(case["initial_fens"]),
                         checkpoint=case["checkpoints"][0],
                         reference_stream_min_calls=4 * (len(case["events"]) + 1),
                         visible_characters=len(dialogue.initial_text(case)) + sum(len(ladder.public_event(e)) for e in case["events"]))
        groups[case["source_group"]].append(case["id"])
        checks.append(check)
    for key, rows in pairs.items():
        if rows[0]["domain"] == "cooperation":
            if len(rows) != 4 or len({json.dumps(gold_answer(c), sort_keys=True) for c in rows}) != 4:
                raise ValueError("Incomplete or indistinguishable joint worlds: " + key)
            local = [public_history(c, event_ids=c["private_views"]["coordinator"]) for c in rows]
            if any(view != local[0] for view in local):
                raise ValueError("Coordinator sees world identity: " + key)
            for dependency, required in rows[0]["metadata"]["required_role_by_dependency"].items():
                bit = "white_retained" if dependency == "white_castling" else "black_retained"
                other = "black_retained" if bit == "white_retained" else "white_retained"
                for a in rows:
                    b = next(c for c in rows if c["metadata"]["castling_bits"][bit] != a["metadata"]["castling_bits"][bit]
                             and c["metadata"]["castling_bits"][other] == a["metadata"]["castling_bits"][other])
                    for role in a["private_views"]:
                        same = public_history(a, event_ids=a["private_views"][role]) == public_history(b, event_ids=b["private_views"][role])
                        if same == (role == required):
                            raise ValueError("Independent evidence ownership failed: " + key)
        else:
            a, b = rows
            cut = a["checkpoints"][0]
            if a["initial_fens"] != b["initial_fens"] or a["query"] != b["query"] or a["checkpoints"] != b["checkpoints"]:
                raise ValueError("Counterfactual public controls differ: " + key)
            if list(map(ladder.public_event, a["events"][cut:])) != list(map(ladder.public_event, b["events"][cut:])):
                raise ValueError("Counterfactual suffix differs: " + key)
            if gold_answer(a, ladder.boards_at(a)) == gold_answer(b, ladder.boards_at(b)):
                raise ValueError("Counterfactual answers coincide: " + key)
    return {"instances": len(cases), "domains": dict(Counter(c["domain"] for c in cases)),
            "levels": dict(Counter(c["level"] for c in cases)), "source_groups": dict(groups),
            "counterfactual_pairs": sum(len(v) == 2 for v in pairs.values()),
            "joint_world_groups": sum(len(v) == 4 for v in pairs.values()), "checks": checks,
            "model_generations": 0, "empirical_difficulty_validated": False}


def load(directory=DATA):
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    raw = (directory / "cases.jsonl").read_bytes()
    if sha256(raw).hexdigest() != manifest["cases_sha256"]:
        raise ValueError("Expanded corpus fingerprint mismatch")
    return [json.loads(line) for line in raw.decode("utf-8").splitlines()], {"sha256": manifest["cases_sha256"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DATA)
    args = parser.parse_args()
    cases = build_cases()
    report = audit(cases)
    raw = "".join(json.dumps(c, sort_keys=True, ensure_ascii=False) + "\n" for c in cases).encode("utf-8")
    manifest = {"version": VERSION, "seed": SEED, "cases_sha256": sha256(raw).hexdigest(),
                "scope": "development", "retained_cases": 49, "added_cases": 101,
                "difficulty": "structural, awaiting model calibration", "independent_test_set": False,
                "sources": {str(p.relative_to(ROOT.parent)).replace("\\", "/"): sha256(p.read_bytes()).hexdigest()
                            for p in (Path(__file__), ROOT.parent / "blindchess_v3/ladder.py",
                                      ROOT.parent / "blindchess_v3/plans.py", ROOT.parent / "blindchess_v2/context_tasks.py")}}
    artifacts = {"cases.jsonl": raw, "manifest.json": json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8"),
                 "audit.json": json.dumps(report, indent=2, ensure_ascii=False).encode("utf-8")}
    args.out.mkdir(parents=True, exist_ok=True)
    for name, data in artifacts.items():
        path = args.out / name
        if path.exists() and path.read_bytes() != data:
            raise FileExistsError("Frozen artifact differs; choose a fresh output directory: " + str(path))
    for name, data in artifacts.items():
        path = args.out / name
        if not path.exists():
            with path.open("xb") as stream:
                stream.write(data)
    print(json.dumps({k: report[k] for k in ("instances", "domains", "levels", "counterfactual_pairs", "joint_world_groups")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
