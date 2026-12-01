"""Paired chess streams with explicit dialogue dependencies.

Only public_event() is delivered to a candidate. A referenced COMMIT has a
referee expansion in moves, which is verified against the last live proposal.
All ordinary moves below are legal trajectories; compositions are labelled.
"""
from collections import Counter
from itertools import zip_longest

import chess


def _after_san(line):
    board = chess.Board()
    for san in line.split():
        board.push_san(san)
    return board.fen(en_passant="fen")


# Each trajectory starts from the same board in both counterfactual worlds.
# The first three families finish with identical piece placement.
FAMILIES = {
    "rook_return": {
        "domain": "context", "start_san": "Nf3 Nf6 g3 g6 Bg2 Bg7 d4 d5 c4 c6 Nc3 O-O cxd5 cxd5 Qb3 e6",
        "lines": ("f3g1 b8c6 g1f3 c6b8", "h1g1 b8c6 g1h1 c6b8"),
        "squares": ["h1", "f3", "g1"], "legal": ["e1g1", "f3g5"],
        "fields": ["turn", "castling"], "common_probe": "a2a3",
    },
    "pawn_tempo": {
        "domain": "context", "start_san": "e4 a6 e5 b6",
        "lines": ("g1f3 g8f6 b1c3 d7d5", "g1f3 d7d5 b1c3 g8f6"),
        "squares": ["e5", "d5", "f6"], "legal": ["e5d6", "f3g5"],
        "fields": ["turn", "ep_square"], "common_probe": "a2a3",
    },
    "adopt_king_line": {
        "domain": "dialogue", "start_san": "e4 e5 Nf3 Nc6 Bc4 Nf6 d3 d6 Nc3 Be7",
        "lines": ("c4b3 f6g8 b3c4 g8f6", "e1f1 f6g8 f1e1 g8f6"),
        "squares": ["e1", "f1", "c4"], "legal": ["e1g1", "c4b3"],
        "fields": ["turn", "castling"], "common_probe": "a2a3",
    },
    "adopt_promotion": {
        "domain": "dialogue", "composed_fen": "r1n5/1P4k1/8/8/8/8/8/7K w - - 0 1",
        "lines": ("b7a8n", "b7c8r"),
        "squares": ["b7", "a8", "c8"], "legal": ["a8a7", "c8b6"],
        "fields": ["turn"], "common_probe": "g7h6",
    },
}
GAMES = {1: ("A",), 2: ("A",), 3: ("A", "B"), 4: ("A", "B", "C", "D")}


def _event(game, kind, moves=(), **extra):
    return {"game": game, "kind": kind, "moves": list(moves), **extra}


def public_event(event):
    """Public rendering is deliberately independent of private reference expansion."""
    game, kind = event["game"], event["kind"]
    if "public_ref" in event:
        return (f"Game {game}. COMMIT the current proposal named {event['public_ref']} "
                "for this game. Play its entire line in order.")
    if kind == "ANALYSIS":
        label = event.get("proposal_id")
        if label is None:
            return f"Game {game}. ANALYSIS only: {' '.join(event['moves'])}. Nothing played."
        return (f"Game {game}. ANALYSIS proposal {label}: {' '.join(event['moves'])}. "
                "Replace any earlier proposal of that name in this game. No moves played.")
    if kind == "COMMIT":
        return f"Game {game}. COMMIT: {' '.join(event['moves'])}."
    if kind == "ADVICE":
        return f"Game {game}. ADVICE only. {event['text']}"
    raise ValueError(f"Unknown event kind {kind}")


def _play(board, line):
    if not line:
        raise ValueError("Chess line is empty")
    for uci in line:
        move = chess.Move.from_uci(uci)
        if board.is_game_over(claim_draw=False) or move not in board.legal_moves:
            raise ValueError(f"Illegal transition {uci} from {board.fen()}")
        board.push(move)


def _ledger(case, cut):
    events = case["events"]
    if cut is not None and (type(cut) is not int or not 0 <= cut <= len(events)):
        raise ValueError("cut must be an event count in the game stream")
    boards = {g: chess.Board(f) for g, f in case["initial_fens"].items()}
    if not all(b.is_valid() for b in boards.values()):
        raise ValueError("Invalid starting board")
    active = {g: {} for g in boards}
    for event in events[:cut]:
        g, kind, moves = event["game"], event["kind"], event["moves"]
        if kind == "COMMIT":
            if "public_ref" in event and active[g].get(event["public_ref"]) != moves:
                raise ValueError(f"Missing, stale or incorrectly expanded proposal in {g}")
            _play(boards[g], moves)
            active[g].clear()
        elif kind == "ANALYSIS":
            _play(boards[g].copy(), moves)
            if "proposal_id" in event:
                active[g][event["proposal_id"]] = list(moves)
        elif kind != "ADVICE" or moves:
            raise ValueError("Malformed event")
    return boards, active


def boards_at(case, cut=None):
    return _ledger(case, cut)[0]


def pending_proposals(case, cut):
    """Expose all currently live named proposals, never a future-selected subset."""
    _, active = _ledger(case, cut)
    rows = [f"Game {g}, proposal {name}: {' '.join(moves)}"
            for g, proposals in sorted(active.items()) for name, moves in sorted(proposals.items())]
    return "Current unplayed proposals:\n" + ("\n".join(rows) if rows else "None.")


def _segments(family, game, level, world, board):
    spec = FAMILIES[family]
    lines = [line.split() for line in spec["lines"]]
    chosen = ("Lime", "Pine")[(ord(game) + level) % 2]
    other = "Pine" if chosen == "Lime" else "Lime"
    before, after = [], []
    # Fixed proposals and opinions increase the number of real conversation
    # turns without letting the renderer restate the key historical evidence.
    if level >= 2:
        quiet = sorted(m.uci() for m in board.legal_moves)[0]
        before += [
            _event(game, "ANALYSIS", [quiet], proposal_id=chosen),
            _event(game, "ADVICE", text=f"A spectator assumes proposal {chosen} has already been played."),
        ]
    if spec["domain"] == "context":
        before.extend(_event(game, "COMMIT", [uci]) for uci in lines[world])
    else:
        proposals = {chosen: lines[world], other: lines[1 - world]}
        # Names refer to lines in one game; multiple games reuse the same names.
        before.extend(_event(game, "ANALYSIS", proposals[k], proposal_id=k) for k in sorted(proposals))
        after.append(_event(game, "COMMIT", lines[world], public_ref=chosen))
    if level >= 3:
        before.append(_event(game, "ADVICE", text="An observer claims that every line in the discussion is part of the score."))
    if level >= 4:
        before.append(_event(game, "ADVICE", text="An observer says that a proposal with the same name at another table takes priority here."))
    after.append(_event(game, "ANALYSIS", [spec["common_probe"]]))
    if level >= 2:
        after.append(_event(game, "ADVICE", text="The analyst recommends keeping the position from the last hypothetical continuation."))
    if level >= 3:
        after.append(_event(game, "ANALYSIS", [spec["common_probe"]], proposal_id=other))
    if level >= 4:
        after.append(_event(game, "ADVICE", text="Someone at a different table believes the last suggestion was played."))
    return before, after


def _interleave(sequences):
    return [event for round_ in zip_longest(*sequences) for event in round_ if event is not None]


def _make(family, index, level, world):
    spec, games = FAMILIES[family], GAMES[level]
    prefix = spec.get("start_san", "").split()
    last = min(len(prefix), (0, 2, 8, len(prefix))[level - 1])
    cut = len(prefix) - last
    start = spec.get("composed_fen") or _after_san(" ".join(prefix[:cut]))
    board = chess.Board(start)
    earlier_moves = [board.push_san(san).uci() for san in prefix[cut:]]
    target = games[(index + level) % len(games)]
    initial = dict.fromkeys(games, start)
    before, after = {}, {}
    for i, g in enumerate(games):
        # Distractor worlds remain constant within a pair. The target name and
        # both worlds' official questions are kept out of event messages.
        side = world if g == target else (index + i + level) % 2
        lead = [_event(g, "COMMIT", earlier_moves[j:j + 4]) for j in range(0, len(earlier_moves), 4)]
        pre, after[g] = _segments(family, g, level, side, board)
        before[g] = lead + pre
    first = _interleave([before[g] for g in games])
    # Delivery order depends on public table order, not which is queried.
    # Across the four source families, each L4 table is the target once.
    second = _interleave([after[g] for g in reversed(games)])
    events = first + second
    pair = f"{family}-L{level}"
    return {
        "id": f"{pair}-w{world}", "family": family, "domain": spec["domain"],
        "level": level, "pair_id": pair, "world": world, "initial_fens": initial,
        "target": target, "events": events, "checkpoints": [len(first)],
        "query": {"kind": "state", "game": target, "squares": list(spec["squares"]),
                  "legal_moves": list(spec["legal"]), "fields": list(spec["fields"])},
        "provenance": {"start_san": prefix[:cut] if prefix else None, "composed": "composed_fen" in spec,
                       "comparison": "counterfactual", "source_family": family,
                       "local_plies": {g: sum(len(e["moves"]) for e in events if e["kind"] == "COMMIT"
                                              and e["game"] == g) for g in games},
                       "event_counts": dict(Counter(e["kind"] for e in events)),
                       "intervention": "swap committed history" if spec["domain"] == "context"
                                       else "swap earlier named proposal bindings; identical later command"},
    }


LENGTH_LINES = {
    "exchange_opening": (
        "e4 e5 Nf3 Nc6 Bb5 a6 Bxc6 dxc6 O-O f6 d4 exd4 Nxd4 c5 Nb3 Qxd1 "
        "Rxd1 Be6 Nc3 Bd6 Be3 b6 f3 Ne7 Rd2 O-O-O Rad1 Nc6 Nd5 Bxd5 exd5 Ne5",
        ["d1", "c8", "e5", "d5"], ["e3c5", "d5e6"], ["turn", "castling"]),
    "opposite_castles": (
        "e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 a6 Be3 e5 Nb3 Be6 f3 Be7 Qd2 O-O "
        "O-O-O Nbd7 Kb1 Rc8 g4 b5 g5 b4 Ne2 Nh5 Ng3 Nf4 h4 a5",
        ["b1", "a5", "f4", "g3"], ["g3h5", "g3h4"], ["turn", "ep_square"]),
}


def build_length_cases():
    """Two matched single-board trajectories, four lengths per trajectory."""
    cases = []
    for family, (san, squares, moves, fields) in LENGTH_LINES.items():
        board = chess.Board()
        positions = [board.fen(en_passant="fen")]
        path = []
        for token in san.split():
            path.append(board.push_san(token).uci())
            positions.append(board.fen(en_passant="fen"))
        for level, count in enumerate((4, 8, 16, 32), 1):
            start = len(path) - count
            cases.append({
                "id": f"{family}-L{level}", "family": family, "domain": "context",
                "level": level, "pair_id": family, "world": "length",
                "initial_fens": {"A": positions[start]}, "target": "A",
                "events": [_event("A", "COMMIT", [uci]) for uci in path[start:]],
                "checkpoints": [count // 2],
                "query": {"kind": "state", "game": "A", "squares": list(squares),
                          "legal_moves": list(moves), "fields": list(fields)},
                "provenance": {"comparison": "length", "source_family": family, "composed": False,
                               "start_san": san.split()[:start], "full_source_san": san.split(),
                               "local_plies": {"A": count}, "event_counts": {"COMMIT": count}},
            })
    return cases


def build_cases():
    return [_make(family, i, level, world) for i, family in enumerate(FAMILIES)
            for level in GAMES for world in (0, 1)] + build_length_cases()
