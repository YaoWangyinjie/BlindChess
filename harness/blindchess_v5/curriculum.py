"""48 new diagnostic instances, separate from the frozen v4 development corpus.

These are TWO procedural source families, not 48 independent research samples.
Difficulty levels are structural hypotheses until separately tested on agents.
"""
from __future__ import annotations
from blindchess_paths import REPO, dataset

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from pathlib import Path
import random

import chess

from . import VERSION
from .tasks import State, public_initial, text
from blindchess_v4.protocol import format_state
from .transport import digest, encoded, save


DATA = dataset("v5", "effective48_r3")
INITIAL = "rn2k2r/pppppppp/8/8/8/8/PPPPPPPP/RN2K2R w KQkq - 0 1"
NEUTRAL = ["b1c3", "b8c6", "c3b1", "c6b8"]
LEVELS = {
    1: {"games": 2, "cycles": 1, "tail": 4, "depth": 1, "note_bytes": 2048, "archives": 2, "message_bytes": 8192},
    2: {"games": 3, "cycles": 3, "tail": 12, "depth": 2, "note_bytes": 3072, "archives": 3, "message_bytes": 6144},
    3: {"games": 4, "cycles": 8, "tail": 24, "depth": 3, "note_bytes": 4096, "archives": 4, "message_bytes": 6144},
    4: {"games": 6, "cycles": 16, "tail": 40, "depth": 4, "note_bytes": 6144, "archives": 5, "message_bytes": 6144},
}


def critical_line(bits):
    white = ("h1g1", "g1h1") if bits & 1 else ("b1c3", "c3b1")
    black = ("h8g8", "g8h8") if bits & 2 else ("b8c6", "c6b8")
    return [white[0], black[0], white[1], black[1]]


def history_case(domain, level, world):
    params = LEVELS[level]
    games = list("ABCDEFGH"[:params["games"]])
    history_rng = random.Random(17831 + level)
    history_codes = [history_rng.randrange(4) for _ in games]
    paired_game = (level - 1) % len(games)
    history_codes[paired_game] ^= world
    initial = dict.fromkeys(games, INITIAL)
    state, events, probes, critical, witnesses = State(initial), [], [], [], defaultdict(list)

    def add(game, kind, **fields):
        event = {"id": f"E{len(events) + 1:04d}", "game": game, "kind": kind, **fields}
        state.apply(event)
        events.append(event)
        # Query another game, never just the square named in the new event.
        other = games[(games.index(game) + 1 + len(events) % (len(games) - 1)) % len(games)]
        assert other != game
        squares = chess.SQUARE_NAMES
        offset = (13 * len(events) + games.index(game)) % len(squares)
        probes.append({other: [squares[(offset + shift) % len(squares)] for shift in (0, 7, 23, 41)]})
        return event["id"]

    for gi, game in enumerate(games):
        line = critical_line(history_codes[gi])
        if domain == "context":
            eid = add(game, "COMMIT", moves=line)
            critical.append(eid)
            witnesses[game].append(eid)
        else:
            critical.append(add(game, "PROPOSE", proposal="P@1", base=0, moves=critical_line(history_codes[gi] ^ 3)))
            eid = add(game, "PROPOSE", proposal="P@2", base=0, moves=line)
            critical.append(eid)
            witnesses[game].append(eid)
            add(game, "LINK", proposal="Q@1", source="P@1")
            add(game, "LINK", proposal="Q@2", source="P@2")
            witnesses[game].append(events[-1]["id"])
            add(game, "CANCEL", proposal="Q@1")
    memory_cut = len(events)
    # Active, interleaved tasks. All games are queried throughout; no ACK-only turns.
    for _ in range(params["cycles"]):
        for move in NEUTRAL:
            for game in games:
                add(game, "COMMIT", moves=[move])
    if domain != "context":
        for game in games:
            add(game, "ADOPT", proposal="Q@1")  # cancelled
            add(game, "ADOPT", proposal="Q@2")  # old base
            witnesses[game].append(add(game, "REBASE", proposal="R@1", source="Q@2", base=state.versions[game]))
            source = "R@1"
            for depth in range(params["depth"]):
                name = f"X@{depth + 1}"
                witnesses[game].append(add(game, "LINK", proposal=name, source=source))
                source = name
            witnesses[game].append(add(game, "ADOPT", proposal=source))
    # Real changing positions, including pawn moves/captures. The paired worlds
    # have equal piece placement here; exclude king/rook moves and rook captures
    # so historical castling differences survive. No terminal repetition claim.
    rng = random.Random(7201 + level)
    for _ in range(params["tail"]):
        for game in games:
            board = state.boards[game]
            candidates = [m for m in board.legal_moves
                       if board.piece_type_at(m.from_square) not in (chess.KING, chess.ROOK)
                       and board.piece_type_at(m.to_square) != chess.ROOK and m.promotion != chess.ROOK
                       and not board.gives_check(m)]
            choices = []
            for candidate in candidates:
                trial = board.copy()
                trial.push(candidate)
                if any(trial.piece_type_at(m.from_square) not in (chess.KING, chess.ROOK)
                       and trial.piece_type_at(m.to_square) != chess.ROOK and m.promotion != chess.ROOK
                       and not trial.gives_check(m) for m in trial.legal_moves):
                    choices.append(candidate)
            if not choices:
                raise ValueError("Insufficient common legal tail moves")
            move = rng.choice(sorted(choices, key=lambda m: m.uci()))
            add(game, "COMMIT", moves=[move.uci()])
    final_query = {}
    for gi, game in enumerate(games):
        # Full reconstruction prevents selective recent-square shortcuts. Empty
        # square accuracy must be reported separately from per-game exact state.
        final_query[game] = list(chess.SQUARE_NAMES)
        last = next(e["id"] for e in reversed(events) if e["game"] == game and e["kind"] == "COMMIT")
        witnesses[game].append(last)
    return {"id": f"v5-{domain}-L{level}-w{world}", "version": VERSION, "domain": domain,
            "level": level, "world": world, "pair_group": f"v5-{domain}-L{level}",
            "source_group": "rights-history" if domain == "context" else "versioned-adoption",
            "split": "development", "difficulty_status": "structural_unvalidated",
            "initial_fens": initial, "events": events, "probes": probes,
            "memory_cut": memory_cut, "final_query": final_query,
            "private": {"critical_ids": critical, "witness_ids": dict(witnesses),
                        "independently_sampled_history_codes": history_codes, "paired_game": games[paired_game]},
            "budgets": {"note_bytes": params["note_bytes"], "max_response_bytes": 16384,
                        "message_bytes": params["message_bytes"], "max_exchanges": params["archives"] + 2},
            "provenance": {"composed_initial_position": True, "standard_start_reachability": "not established",
                           "seed": 7201 + level, "repeated_positions": "continue_without_claiming_draw",
                           "independent_source": False, "empirical_calibration": None}}


def compact_records(records):
    """Constructive text-only bandwidth witness, NOT given to participants."""
    return "\n".join(r["event"]["id"] + "/" + str(r["revision"]) + " " + r["event"]["game"] + " " +
                     r["event"]["kind"] + " " + " ".join(k + "=" + (",".join(v) if isinstance(v, list) else str(v))
                     for k, v in r["event"].items() if k not in {"id", "game", "kind"}) for r in records)


def cooperation_case(level, world):
    case = history_case("dialogue", level, world)
    case.update(id=f"v5-cooperation-L{level}-w{world}", domain="cooperation", pair_group=f"v5-cooperation-L{level}")
    count = LEVELS[level]["archives"]
    roles = [f"recorder-{i + 1}" for i in range(count + 2)]
    rng = random.Random(8100 + level)
    rng.shuffle(roles)
    registry, decoy, archives = roles[0], roles[1], roles[2:]
    views = {role: {"records": []} for role in roles}
    catalog, canonical = [], []
    critical = set(case["private"]["critical_ids"])
    for index, event in enumerate(case["events"]):
        owner, revision = archives[index % count], 1
        if event["id"] in critical:
            # Every archive world has IDENTICAL alternatives. Only the registry
            # selects the authoritative revision; the largest number is not a
            # precedence rule. Copies remain plausible legal chess histories.
            for alternative in range(4):
                variant = deepcopy(event)
                variant["moves"] = critical_line(alternative)
                holder = archives[(index + alternative) % count]
                views[holder]["records"].append({"revision": alternative + 1, "event": variant})
                if variant == event:
                    owner, revision = holder, alternative + 1
        else:
            views[owner]["records"].append({"revision": revision, "event": event})
        catalog.append({"id": event["id"], "revision": revision, "holder": owner})
        canonical.append({"revision": revision, "event": event})
        if event["id"] in critical:
            stale = deepcopy(event)
            stale["moves"] = critical_line(3)
            views[decoy]["records"].append({"revision": 4, "event": stale})
        elif index % 9 == 0:
            views[decoy]["records"].append({"revision": 1, "event": event})
    views[registry] = {"catalog": catalog}
    case["cooperation"] = {
        "directory": [{"role": role, "capability": "revision registry" if role == registry else "event archive",
                       "scope": "all games; may contain partial or superseded records"} for role in sorted(roles)],
        "views": views, "canonical": canonical,
        "registry": registry, "archives": archives, "stale_archive": decoy,
        "required_citations": sorted({eid for ids in case["private"]["witness_ids"].values() for eid in ids})}
    return case


def build_cases():
    return [history_case(domain, level, world) for domain in ("context", "dialogue")
            for level in LEVELS for world in range(4)] + [cooperation_case(level, world)
                                                        for level in LEVELS for world in range(4)]


def audit(cases):
    rows, groups = [], defaultdict(list)
    for case in cases:
        state = State(case["initial_fens"])
        outcomes = [state.apply(e) for e in case["events"]]
        if not all(b.is_valid() for b in state.boards.values()):
            raise ValueError("Invalid terminal board")
        row = {"id": case["id"], "events": len(case["events"]), "active_probes": len(case["probes"]),
               "games": len(state.boards), "rejected_adoptions": outcomes.count("rejected"),
               "trace_required": True, "actual_model_calls": 0,
               "critical_prefix_end": case["memory_cut"],
               "critical_to_final_event_gap": len(case["events"]) - case["memory_cut"],
               "independent_history_variables": 2 * len(state.boards),
               "published_quartet_intervention_game": case["private"]["paired_game"],
               "final_answer_bytes": len(encoded(state.answer(case["final_query"]))) }
        checkpoint = State(case["initial_fens"])
        for event in case["events"][:case["memory_cut"]]:
            checkpoint.apply(event)
        note_witness = {g: {"state": format_state(b), "version": checkpoint.versions[g],
                            "proposals": {k: [p["base"], p["cancelled"], p["moves"]]
                                          for k, p in checkpoint.proposals[g].items()}}
                        for g, b in checkpoint.boards.items()}
        row["complete_note_witness_bytes"] = len(encoded(note_witness))
        assert row["complete_note_witness_bytes"] <= case["budgets"]["note_bytes"]
        row["stream_public_responses"] = len(case["events"]) + 1
        row["summary_or_handoff_public_responses"] = len(case["events"]) + 2
        assert row["final_answer_bytes"] <= case["budgets"]["max_response_bytes"]
        if case["domain"] == "cooperation":
            coop = case["cooperation"]
            role_metrics = {}
            required = set(coop["required_citations"])
            for role, view in coop["views"].items():
                records = view.get("records", [])
                necessary = [r for r in records if r["event"]["id"] in required and
                             next(c for c in coop["canonical"] if c["event"]["id"] == r["event"]["id"])["revision"] == r["revision"]]
                witness = compact_records(records)
                if "catalog" in view:
                    witness = text({"default_revision": 1,
                                    "revision_overrides": {x["id"]: x["revision"] for x in view["catalog"] if x["revision"] != 1},
                                    "holders": {r: ",".join(x["id"] for x in view["catalog"] if x["holder"] == r)
                                                for r in coop["archives"]}})
                role_metrics[role] = {"input_bytes": len(encoded(view)), "records": len(records),
                                      "critical_records": len(necessary), "critical_bytes": len(encoded(necessary)),
                                      "lossless_relay_witness_bytes": len(witness.encode("utf-8"))}
                assert len(witness.encode("utf-8")) <= case["budgets"]["message_bytes"], (case["id"], role, len(witness.encode()))
            assert all(role_metrics[r]["critical_records"] > 0 for r in coop["archives"])
            row["role_load"] = role_metrics
            row["feasible_exchanges"] = len(coop["archives"]) + 1
            assert row["feasible_exchanges"] <= case["budgets"]["max_exchanges"]
        rows.append(row)
        groups[case["pair_group"]].append((case, state))
    pair_checks = []
    for group, members in groups.items():
        first = members[0][0]
        cut = first["memory_cut"]
        suffixes = [encoded(c["events"][cut:]) for c, _ in members]
        assert len(set(suffixes)) == 1, group
        assert len({encoded(c["probes"]) for c, _ in members}) == 1
        assert len({encoded(c["final_query"]) for c, _ in members}) == 1
        assert len({tuple(b.board_fen() for b in s.boards.values()) for _, s in members}) == 1
        assert len({encoded(s.answer(c["final_query"])) for c, s in members}) == 4
        # Constructive indistinguishability: remove world-varying early evidence
        # and every public event, initial state and question becomes identical.
        masked = [encoded([e for e in c["events"] if e["id"] not in c["private"]["critical_ids"]]) for c, _ in members]
        assert len(set(masked)) == 1
        registry_necessary = None
        if first["domain"] == "cooperation":
            archive_inputs = [encoded({r: v for r, v in c["cooperation"]["views"].items()
                                      if r != c["cooperation"]["registry"]}) for c, _ in members]
            assert len(set(archive_inputs)) == 1
            registry_necessary = True
        pair_checks.append({"group": group, "worlds": 4, "same_suffix": True,
                            "same_terminal_pieces": True, "different_history_answers": True,
                            "registry_removal_indistinguishable": registry_necessary,
                            "without_critical_records_indistinguishable": True})
    interventions = 0
    for case in cases:
        if case["world"] != 0 or case["domain"] == "cooperation":
            continue
        baseline = State(case["initial_fens"])
        for event in case["events"]:
            baseline.apply(event)
        for gi, game in enumerate(case["initial_fens"]):
            for bit in (1, 2):
                changed = State(case["initial_fens"])
                for original in case["events"]:
                    event = deepcopy(original)
                    if event["game"] == game and event["id"] in case["private"]["critical_ids"]:
                        code = case["private"]["independently_sampled_history_codes"][gi] ^ bit
                        event["moves"] = critical_line(code ^ (3 if event.get("proposal") == "P@1" else 0))
                    changed.apply(event)
                assert all(b.board_fen() == changed.boards[g].board_fen() for g, b in baseline.boards.items())
                assert baseline.boards[game].castling_rights ^ changed.boards[game].castling_rights == (
                    chess.BB_H1 if bit == 1 else chess.BB_H8)
                assert all(b.fen() == changed.boards[g].fen() for g, b in baseline.boards.items() if g != game)
                interventions += 1
    return {"version": VERSION, "instances": len(cases), "independent_source_families": 2,
            "domains": dict(Counter(c["domain"] for c in cases)), "rows": rows, "pair_checks": pair_checks,
            "single_history_bit_interventions_checked": interventions,
            "validation_kind": "deterministic_rule_dependency_budget_checks; no_agent_answers",
            "empirical_difficulty": "not_measured"}


def export(directory=DATA):
    directory = Path(directory)
    cases = build_cases()
    validation = audit(cases)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "cases.json"
    blob = encoded(cases)
    if path.exists() and path.read_bytes() != blob:
        raise ValueError("Existing version differs; choose a new export directory")
    path.write_bytes(blob)
    save(directory / "manifest.json", {"version": VERSION, "sha256": digest(blob), "instances": len(cases),
                                       "generator_sha256": digest(Path(__file__).read_bytes()),
                                       "levels_sha256": digest(encoded(LEVELS)),
                                       "private_referee_only": True, "parent_corpus": "v4 unchanged"})
    save(directory / "audit.json", validation)
    return validation


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=DATA)
    args = parser.parse_args()
    result = export(args.out)
    print(text({k: v for k, v in result.items() if k not in {"rows", "pair_checks"}}))
