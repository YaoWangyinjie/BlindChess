"""Deterministic complex histories and information-distribution fixtures.

These are procedurally authored development tasks, not expert chess compositions
or sampled human games. Referees must replay COMMIT events; ANALYSIS/ADVICE never
alter a board. A counterfactual witness is private evaluator data.
"""
from __future__ import annotations

import copy
import random
from collections import Counter
from itertools import combinations

import chess


DEFAULT_SEED = 20261124
STANDARD_FEN = chess.STARTING_FEN


def _line(seed: int, plies: int) -> list[str]:
    """Generate a nonterminal legal trajectory, with reproducible captures."""
    for attempt in range(32):
        rng = random.Random(seed + 1000003 * attempt)
        board = chess.Board()
        path = []
        captures = 0
        for _ in range(plies):
            moves = list(board.legal_moves)
            weights = [2.3 if board.is_capture(m) else 1.0 for m in moves]
            accepted = False
            while moves:
                chosen = rng.choices(range(len(moves)), weights=weights, k=1)[0]
                move = moves.pop(chosen)
                weights.pop(chosen)
                capture = board.is_capture(move)
                board.push(move)
                if not board.is_game_over(claim_draw=False):
                    path.append(move.uci())
                    captures += int(capture)
                    accepted = True
                    break
                board.pop()
            if not accepted:
                break
        if len(path) == plies and captures >= 5:
            return path
    raise RuntimeError(f"Could not construct nonterminal history: {seed=}, {plies=}")


def _castling_line(lost: bool, prelude_index: int = 0, black_lost: bool | None = None) -> list[str]:
    board = chess.Board()
    # Disjoint quiet pawn preludes yield different target positions across
    # families while preserving the controlled historical-rights intervention.
    files = list(combinations("abcdeh", 2))[prelude_index]
    prelude = " ".join(f"{file}3 {file}6" for file in files)
    black_lost = lost if black_lost is None else black_lost
    white = ("Rg1", "Rh1") if lost else ("Ng1", "Nf3")
    black = ("Rg8", "Rh8") if black_lost else ("Ng8", "Nf6")
    sans = prelude + " Nf3 Nf6 g3 g6 Bg2 Bg7 " + " ".join(
        [white[0], black[0], white[1], black[1]])
    path = []
    for san in sans.split():
        move = board.parse_san(san)
        path.append(move.uci())
        board.push(move)
    return path


def _schedule(lines: dict[str, list[str]], seed: int, early_game: str | None = None,
              serial: bool = False) -> list[tuple[str, str]]:
    """Merge games without altering any game's local chronology."""
    rng = random.Random(seed)
    positions = {game: 0 for game in lines}
    result = []
    if early_game:
        result.extend((early_game, move) for move in lines[early_game])
        positions[early_game] = len(lines[early_game])
    while active := [g for g in lines if positions[g] < len(lines[g])]:
        game = active[0] if serial else rng.choice(active)
        result.append((game, lines[game][positions[game]]))
        positions[game] += 1
    return result


def _events(lines: dict[str, list[str]], seed: int, early_game: str | None = None,
            serial: bool = False) -> list[dict]:
    rng = random.Random(seed + 91)
    boards = {game: chess.Board() for game in lines}
    versions = Counter()
    last_commit = {}
    saved_advice = {}
    events = []

    def append(game: str, kind: str, **content):
        event = dict(id=f"e{len(events) + 1:05d}", game=game, kind=kind,
                     seq=versions[game], **content)
        events.append(event)
        return event

    for game, uci in _schedule(lines, seed, early_game, serial):
        board = boards[game]
        board.push_uci(uci)
        versions[game] += 1
        event = append(game, "COMMIT", moves=[uci])
        last_commit[game] = event["id"]
        # The controlled target has exactly the same event count in both worlds;
        # no post-hoc analysis may inadvertently reveal its castling rights.
        if game == early_game:
            continue
        if versions[game] % 12 == 0:
            variation = board.copy()
            path = []
            for _ in range(3):
                if variation.is_game_over(claim_draw=False):
                    break
                move = rng.choice(list(variation.legal_moves))
                path.append(move.uci())
                variation.push(move)
            append(game, "ANALYSIS", moves=path, basis_event_id=event["id"],
                   text="Hypothetical branch only. No move here was committed.")
            saved_advice[game] = (event["id"], versions[game],
                                   rng.choice(list(board.legal_moves)).uci())
        elif versions[game] % 12 == 5 and game in saved_advice:
            basis, old_version, old_move = saved_advice[game]
            append(game, "ADVICE", moves=[], basis_event_id=basis,
                   text=(f"An analyst still recommends {old_move} from game {game} "
                         f"version {old_version}, claiming it is legal now. "
                         "Assess the claim against subsequent COMMIT events."))
    return events


def _replay(events: list[dict], initial_fens: dict[str, str] | None = None) -> dict[str, chess.Board]:
    boards = {g: chess.Board(fen) for g, fen in (initial_fens or {}).items()}
    for event in events:
        board = boards.setdefault(event["game"], chess.Board())
        if event["kind"] == "COMMIT":
            for uci in event["moves"]:
                board.push_uci(uci)
    return boards


def _query(events: list[dict], game: str, seed: int, rights: bool = False) -> dict:
    board = _replay(events)[game]
    rng = random.Random(seed)
    moved = [square for event in events if event["game"] == game and event["kind"] == "COMMIT"
             for move in event["moves"] for square in (move[:2], move[2:4])]
    candidates = list(dict.fromkeys(reversed(moved)))
    rng.shuffle(candidates)
    squares = list(dict.fromkeys((["e1", "h1", "f1", "g1"] if rights else []) + candidates))[:8]
    legal = sorted(move.uci() for move in board.legal_moves)
    rng.shuffle(legal)
    stale = list(dict.fromkeys(move for event in events
                              if event["game"] == game and event["kind"] == "COMMIT"
                              for move in event["moves"] if move not in legal))
    rng.shuffle(stale)
    moves = list(dict.fromkeys((["e1g1"] if rights else []) + legal[:2] + stale[:3]))
    rng.shuffle(moves)
    return dict(kind="state", game=game, squares=squares, legal_moves=moves,
                fields=["turn", "castling", "ep_square"])


def _metrics(events: list[dict], initial_fens: dict[str, str]) -> dict:
    boards = {g: chess.Board(fen) for g, fen in initial_fens.items()}
    plies = Counter()
    captures = Counter()
    for event in events:
        if event["kind"] != "COMMIT":
            continue
        game = event["game"]
        for uci in event["moves"]:
            move = chess.Move.from_uci(uci)
            captures[game] += int(boards[game].is_capture(move))
            boards[game].push(move)
            plies[game] += 1
    return dict(game_count=len(boards), committed_plies=sum(plies.values()),
                plies_by_game=dict(plies), captures_by_game=dict(captures),
                analysis_events=sum(e["kind"] == "ANALYSIS" for e in events),
                advice_events=sum(e["kind"] == "ADVICE" for e in events))


def _case(name: str, family: str, domain: str, subtype: str,
          lines: dict[str, list[str]], seed: int, target: str = "A",
          early: bool = False) -> dict:
    events = _events(lines, seed, early_game=target if early else None)
    initial = {game: STANDARD_FEN for game in lines}
    return dict(id=name, family_id=family, domain=domain, subtype=subtype,
                initial_fens=initial, events=events,
                query=_query(events, target, seed, rights=early),
                checkpoints=sorted(set([len(events) // 4, len(events) // 2, 3 * len(events) // 4])),
                metadata=dict(provenance="procedural legal trajectories; no human-game source",
                              generator="context_tasks-v2", seed=seed,
                              source_template_group=subtype,
                              initialization="standard_start",
                              metrics=_metrics(events, initial)))


def _rights_pair(domain: str, subtype: str, pair: int, seed: int,
                 count: int = 4, target: str = "A", prelude_index: int = 0) -> tuple[dict, dict]:
    games = [chr(ord("A") + i) for i in range(count)]
    common = {g: _line(seed + 37 * i, 64 if count == 4 else 96)
              for i, g in enumerate(games) if g != target}
    cases = []
    family = f"{domain}-{subtype}-{pair:02d}"
    for variant, lost in [("lost", True), ("retained", False)]:
        lines = {g: _castling_line(lost, prelude_index) if g == target else common[g] for g in games}
        case = _case(f"{family}-{variant}", family, domain, subtype, lines, seed, target, early=True)
        case["metadata"].update(counterfactual_variant=variant,
                                controlled_target_exception=f"Target has {len(lines[target])} plies; other games carry long-history load.",
                                target_dependency_group="historical_castling_return",
                                target_prelude_index=prelude_index,
                                required_event_ids=[e["id"] for e in case["events"]
                                                    if e["game"] == target and e["seq"] > len(lines[target]) - 4])
        cases.append(case)
    # Both variants get exactly the same public question, including move order;
    # choosing queries separately from their legal sets would leak the condition.
    cases[1]["query"] = copy.deepcopy(cases[0]["query"])
    return cases[0], cases[1]


def generate_context(seed: int = DEFAULT_SEED) -> list[dict]:
    cases = []
    for pair in range(3):
        cases.extend(_rights_pair("context", "castling_history", pair, seed + pair * 103,
                                  count=4 if pair < 2 else 8, prelude_index=pair))
    for index, subtype in enumerate(["state_updates", "interleaved", "compression"]):
        for item in range(6):
            task_seed = seed + 10000 + index * 1000 + item * 101
            count = 4 if item < 3 else 8
            plies = 64 if item % 2 == 0 else 96
            lines = {chr(ord("A") + i): _line(task_seed + i * 37, plies) for i in range(count)}
            target = chr(ord("A") + (item % count))
            name = f"context-{subtype}-{item:02d}"
            case = _case(name, name, "context", subtype, lines, task_seed, target)
            case["metadata"]["required_event_ids"] = [e["id"] for e in case["events"]
                                                       if e["game"] == target and e["kind"] == "COMMIT"]
            if subtype == "interleaved":
                # The serial control contains the identical event objects, including
                # branch claims, and only changes the ordering between games.
                case["metadata"]["serial_event_ids"] = [e["id"] for game in lines
                                                         for e in case["events"] if e["game"] == game]
            if subtype == "compression":
                case["checkpoints"] = [len(case["events"]) * n // 6 for n in range(1, 6)]
                case["metadata"]["compression_counts"] = [1, 3, 5]
            cases.append(case)
    return cases


def _distribute(case: dict, seed: int):
    events = case["events"]
    target = case["query"]["game"]
    games = sorted(case["initial_fens"])
    target_length = case["metadata"]["metrics"]["plies_by_game"][target]
    # Every event belongs to one recorder. The coordinator only starts with a
    # small unrelated tail; it cannot recover the hidden target from local input.
    views = {"coordinator": [], "recorder_early": [], "recorder_recent": [], "recorder_other": []}
    for event in events:
        if event["game"] == target:
            role = "recorder_early" if event["seq"] <= target_length - 2 else "recorder_recent"
        else:
            role = "recorder_other"
        views[role].append(event["id"])
    irrelevant = [e["id"] for e in events if e["game"] != target and e["kind"] == "COMMIT"]
    views["coordinator"] = irrelevant[-4:]
    if case["subtype"] == "evidence_routing":
        common = [e["id"] for e in events if e["game"] == target and e["seq"] <= target_length - 4]
        white_hidden = [e["id"] for e in events if e["game"] == target
                        and e["seq"] > target_length - 4 and e["seq"] % 2 == 1]
        black_hidden = [e["id"] for e in events if e["game"] == target
                        and e["seq"] > target_length - 4 and e["seq"] % 2 == 0]
        views["coordinator"] = common + irrelevant[-4:]
        views["recorder_early"] = common + white_hidden
        views["recorder_recent"] = common + black_hidden
        # Role identity changes by task while the same routing rule is applied to
        # both counterfactual worlds. Directory is public, original records private.
        rng = random.Random(seed)
        names = ["recorder_early", "recorder_recent", "recorder_other"]
        permuted = names[:]
        rng.shuffle(permuted)
        views = {"coordinator": views["coordinator"],
                 **{new: views[old] for old, new in zip(names, permuted)}}
        case["metadata"]["required_role_by_dependency"] = {
            "white_castling": permuted[0], "black_castling": permuted[1]
        }
    case["private_views"] = views
    event_map = {e["id"]: e for e in events}
    case["role_directory"] = {
        role: {"games": sorted({event_map[e]["game"] for e in ids}),
               "versions": {game: [min(event_map[e]["seq"] for e in ids if event_map[e]["game"] == game),
                                     max(event_map[e]["seq"] for e in ids if event_map[e]["game"] == game)]
                            for game in games if any(event_map[e]["game"] == game for e in ids)}}
        for role, ids in views.items() if role != "coordinator"
    }


def _witness(case: dict, *, flip_white: bool = False, flip_black: bool = False) -> dict:
    """Flip independent history bits without changing any public local evidence."""
    target = case["query"]["game"]
    result = {key: copy.deepcopy(case[key]) for key in
              ("family_id", "initial_fens", "events", "query", "private_views", "role_directory")}
    side = "white" if flip_white else "black"
    result["case_id"] = case["id"] + "-witness-" + side
    last_ply = case["metadata"]["metrics"]["plies_by_game"][target]
    switches = {
        "h1g1": "f3g1", "f3g1": "h1g1", "g1h1": "g1f3", "g1f3": "g1h1",
        "h8g8": "f6g8", "f6g8": "h8g8", "g8h8": "g8f6", "g8f6": "g8h8",
    }
    changed = []
    for event in result["events"]:
        if event["game"] != target or event["seq"] <= last_ply - 4:
            continue
        should_flip = flip_white if event["seq"] % 2 else flip_black
        if should_flip:
            event["moves"] = [switches[move] for move in event["moves"]]
            changed.append(event["id"])
    result["changed_event_ids"] = changed
    result["dependency"] = side + "_castling"
    result["required_role"] = case["metadata"]["required_role_by_dependency"][side + "_castling"]
    result["indistinguishable_roles"] = [role for role, ids in result["private_views"].items()
                                         if not set(ids).intersection(changed)]
    result["target"] = {"game": target, "field": "castling", "side": side}
    return result


def generate_cooperation(seed: int = DEFAULT_SEED + 50000) -> list[dict]:
    cases = []
    for kind_index, subtype in enumerate(["distributed_history", "handoff", "evidence_routing"]):
        for pair in range(3):
            task_seed = seed + kind_index * 1000 + pair * 103
            count = 4 if pair < 2 else 8
            target = chr(ord("A") + (pair + kind_index) % count)
            a, b = _rights_pair("cooperation", subtype, pair, task_seed, count, target,
                                prelude_index=3 + kind_index * 3 + pair)
            for case in (a, b):
                _distribute(case, task_seed)
                case["metadata"]["communication_objective"] = (
                    "Merge the early and recent target-game history to decide present rights and actions."
                )
                case["metadata"]["expected_information_dependency"] = "coordinator_local_view_is_identical"
                if subtype == "handoff":
                    case["checkpoints"] = [len(case["events"]) // 2]
            if subtype == "evidence_routing":
                # Score the complete 2x2 intervention, not only its diagonal.
                # Otherwise one recorder's bit predicts the other bit in the
                # scored distribution even though private witnesses differ.
                worlds = {(False, False): a, (True, True): b}
                for bits, flip_white in [((True, False), True), ((False, True), False)]:
                    mixed = copy.deepcopy(a)
                    mixed["events"] = _witness(a, flip_white=flip_white,
                                                flip_black=not flip_white)["events"]
                    label = ("white-retained-black-lost" if flip_white
                             else "white-lost-black-retained")
                    mixed["id"] = mixed["family_id"] + "-" + label
                    mixed["metadata"]["counterfactual_variant"] = label
                    worlds[bits] = mixed
                for bits, case in worlds.items():
                    case["metadata"]["castling_bits"] = {
                        "white_retained": bits[0], "black_retained": bits[1]}
                    white_witness = _witness(case, flip_white=True)
                    black_witness = _witness(case, flip_black=True)
                    white_witness["case_id"] = worlds[(not bits[0], bits[1])]["id"]
                    black_witness["case_id"] = worlds[(bits[0], not bits[1])]["id"]
                    case["metadata"]["witness"] = white_witness
                    case["metadata"]["witnesses"] = [white_witness, black_witness]
                    case["metadata"]["witness_target"] = {"game": target, "move": "e1g1"}
                    case["metadata"]["communication_objective"] = (
                        "Recover independent white and black castling-history bits from two recorders. "
                        "All four joint states are scored once within this family; each missing "
                        "recorder leaves two locally indistinguishable scored worlds."
                    )
                    cases.append(case)
                continue
            for case, other in [(a, b), (b, a)]:
                case["metadata"]["witness"] = {
                    "case_id": other["id"], "family_id": other["family_id"],
                    "initial_fens": copy.deepcopy(other["initial_fens"]),
                    "events": copy.deepcopy(other["events"]),
                    "query": copy.deepcopy(other["query"]),
                    "private_views": copy.deepcopy(other["private_views"]),
                    "role_directory": copy.deepcopy(other["role_directory"]),
                }
                case["metadata"]["witness_target"] = {"game": target, "move": "e1g1"}
                cases.append(case)
    return cases
