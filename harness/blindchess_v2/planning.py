"""Exact, text-only branching planning tasks from composed chess positions.

These positions are synthetic layouts, not claimed to be reachable records of
standard-start games.  The candidate receives the layout in text; only the
referee sees the certificates.  No chess engine is required for construction or
adjudication.  All legal defenses and all mating continuations are enumerated.
"""
from __future__ import annotations
from blindchess_paths import REPO, dataset

import argparse
from functools import lru_cache
import hashlib
import itertools
import json
from pathlib import Path
import random
from typing import Any

import chess


VERSION = "composed-branching-mate2-v1"
SEED_PATH = dataset("v2", "planning_seeds.json")


def as_board(position: str | chess.Board) -> chess.Board:
    board = chess.Board(position) if isinstance(position, str) else position.copy()
    if not board.is_valid():
        raise ValueError("Invalid initial position")
    return board


def mating_moves(board: chess.Board) -> list[str]:
    """Every legal move giving immediate checkmate, without changing board."""
    answers = []
    for move in list(board.legal_moves):
        board.push(move)
        if board.is_checkmate():
            answers.append(move.uci())
        board.pop()
    return sorted(answers)


@lru_cache(maxsize=256)
def _solve_fen(fen: str) -> dict[str, dict[str, tuple[str, ...]]]:
    board = as_board(fen)
    if board.is_game_over(claim_draw=False):
        return {}
    solutions = {}
    for first in list(board.legal_moves):
        board.push(first)
        if board.is_checkmate():
            solutions[first.uci()] = {}
            board.pop()
            continue
        if board.is_game_over(claim_draw=False):
            board.pop()
            continue
        replies = {}
        forcing = True
        for defense in list(board.legal_moves):
            board.push(defense)
            finishes = mating_moves(board) if not board.is_game_over(claim_draw=False) else []
            board.pop()
            if not finishes:
                forcing = False
                break
            replies[defense.uci()] = tuple(finishes)
        if forcing and replies:
            solutions[first.uci()] = replies
        board.pop()
    return solutions


def solve_mate_in_two(position: str | chess.Board) -> dict[str, dict[str, list[str]]]:
    """Return *all* first moves forcing mate within two attacker moves.

    An empty defense mapping is an immediate mate. Corpus eligibility rejects
    these, but the solver and referee still correctly recognize such positions.
    The returned object is independent of the internal cached certificate.
    """
    board = as_board(position)
    return {first: {defense: list(finishes) for defense, finishes in replies.items()}
            for first, replies in _solve_fen(board.fen()).items()}


def branching_eligible(solution: dict[str, dict[str, list[str]]]) -> bool:
    """Every correct first move must require genuine conditional execution."""
    if not solution:
        return False
    for replies in solution.values():
        if len(replies) < 2:
            return False
        if set.intersection(*(set(moves) for moves in replies.values())):
            return False
    return True


def _minimum_distinct_replies(replies: dict[str, list[str]]) -> int:
    """Exact small set cover: minimum distinct moves covering all defenses."""
    choices = sorted(set().union(*(set(moves) for moves in replies.values())))
    for size in range(1, len(replies) + 1):
        for group in itertools.combinations(choices, size):
            selected = set(group)
            if all(selected.intersection(moves) for moves in replies.values()):
                return size
    raise AssertionError("Every defense must have a mating continuation")


def complexity(position: str | chess.Board, solution: dict | None = None) -> dict:
    board = as_board(position)
    solution = solve_mate_in_two(board) if solution is None else solution
    defenses = [len(replies) for replies in solution.values()]
    required = [_minimum_distinct_replies(replies) for replies in solution.values() if replies]
    return {
        "pieces": len(board.piece_map()),
        "legal_first_moves": board.legal_moves.count(),
        "winning_first_moves": len(solution),
        "min_defenses": min(defenses, default=0),
        "max_defenses": max(defenses, default=0),
        "min_required_distinct_continuations": min(required, default=0),
        "max_required_distinct_continuations": max(required, default=0),
    }


def verify_certificate(position: str | chess.Board, certificate: dict) -> bool:
    """Re-enumerate the objective; missing/extra roots or branches are invalid."""
    board = as_board(position)
    # Bypass the cached root result: this check is also used after loading JSON.
    recalculated = _solve_fen.__wrapped__(board.fen())
    expected = {first: {defense: list(moves) for defense, moves in replies.items()}
                for first, replies in recalculated.items()}
    return certificate == expected


def _unique_json(text: str) -> dict:
    def object_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result
    obj = json.loads(text, object_pairs_hook=object_pairs)
    if not isinstance(obj, dict):
        raise ValueError("Expected JSON object")
    return obj


def grade_plan(position: str | chess.Board, raw_json: str | dict) -> dict:
    """Grade complete conditional policy, not one particular principal variation.

    Submission: {"first":"UCI", "replies":{"defense_UCI":"mate_UCI"}}.
    Missing, extra, or incorrect branches fail strict success while preserving
    first-action legality and per-branch diagnostics.
    """
    board = as_board(position)
    result: dict[str, Any] = {
        "format_valid": False, "first_legal": False, "first_winning": False,
        "passed": False, "covered_defenses": 0, "correct_defenses": 0,
        "total_defenses": 0, "missing_defenses": [], "extra_defenses": [],
    }
    try:
        obj = _unique_json(raw_json) if isinstance(raw_json, str) else raw_json
        if (not isinstance(obj, dict) or set(obj) != {"first", "replies"}
                or not isinstance(obj["first"], str) or not isinstance(obj["replies"], dict)
                or not all(isinstance(k, str) and isinstance(v, str)
                           for k, v in obj["replies"].items())):
            raise ValueError("Expected first and string-to-string replies")
        first = chess.Move.from_uci(obj["first"])
        for defense, continuation in obj["replies"].items():
            chess.Move.from_uci(defense)
            chess.Move.from_uci(continuation)
        result["format_valid"] = True
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        result["format_error"] = str(exc)
        return result
    result["first"] = first.uci()
    result["first_legal"] = first in board.legal_moves
    if not result["first_legal"]:
        return result
    solution = solve_mate_in_two(board)
    if first.uci() not in solution:
        return result
    result["first_winning"] = True
    truth = solution[first.uci()]
    result["total_defenses"] = len(truth)
    result["missing_defenses"] = sorted(set(truth) - set(obj["replies"]))
    result["extra_defenses"] = sorted(set(obj["replies"]) - set(truth))
    result["covered_defenses"] = len(set(truth).intersection(obj["replies"]))
    result["correct_defenses"] = sum(obj["replies"].get(d) in moves for d, moves in truth.items())
    result["branch_correct"] = {d: obj["replies"].get(d) in moves for d, moves in truth.items()}
    result["passed"] = (not result["missing_defenses"] and not result["extra_defenses"]
                        and result["correct_defenses"] == result["total_defenses"])
    return result


def grade_execution(position: str | chess.Board, first: str, defense: str, raw_json: str | dict) -> dict:
    """Adjudicate an actual continuation in a cloned first/defense environment."""
    board = as_board(position)
    board.push_uci(first)
    board.push_uci(defense)
    result = {"format_valid": False, "legal": False, "checkmate": False, "passed": False}
    try:
        obj = _unique_json(raw_json) if isinstance(raw_json, str) else raw_json
        if not isinstance(obj, dict) or set(obj) != {"move"} or not isinstance(obj["move"], str):
            raise ValueError("Expected move string")
        move = chess.Move.from_uci(obj["move"])
        result["format_valid"] = True
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        result["format_error"] = str(exc)
        return result
    result["legal"] = move in board.legal_moves
    if result["legal"]:
        board.push(move)
        result["checkmate"] = board.is_checkmate()
        result["passed"] = result["checkmate"]
    return result


def generate_planning(seed: int = 20261124, count: int = 18) -> list[dict]:
    data = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    entries = list(data["positions"])
    if count < 1 or count > len(entries):
        raise ValueError(f"Available distinct composed positions: {len(entries)}")
    random.Random(seed).shuffle(entries)
    tasks = []
    for entry in entries[:count]:
        fen = entry["initial_fen"]
        solution = solve_mate_in_two(fen)
        if not branching_eligible(solution):
            raise ValueError("Stored position no longer meets branching task definition")
        stable = hashlib.sha256(fen.encode()).hexdigest()[:12]
        tasks.append({
            "id": "plan-" + stable, "family_id": "plan-" + stable,
            "domain": "planning", "subtype": "conditional_mate2",
            "initial_fen": fen, "max_attacker_moves": 2,
            "solution": solution, "complexity": complexity(fen, solution),
            "provenance": {"kind": "composed_layout", "standard_start_reachability": "not_established",
                           "generator_version": VERSION, "search_seed": data["search_seed"],
                           "search_trial": entry["search_trial"], "selection_seed": seed},
        })
    return tasks


def _sample_board(rng: random.Random, trial: int) -> chess.Board:
    """Vary low-material mating motifs, always test full chess validity later."""
    board = chess.Board(None)
    # Edge-biased king positions make exact three-ply certificates affordable.
    black_king = rng.choice([chess.square(f, r) for f in range(8) for r in range(8)
                             if f in (0, 7) or r in (0, 7)])
    board.set_piece_at(black_king, chess.Piece(chess.KING, chess.BLACK))
    nearby = [s for s in chess.SQUARES if 2 <= chess.square_distance(s, black_king) <= 4]
    board.set_piece_at(rng.choice(nearby), chess.Piece(chess.KING, chess.WHITE))
    motifs = [
        [(chess.QUEEN, True)],
        [(chess.QUEEN, True), (chess.PAWN, False)],
        [(chess.QUEEN, True), (chess.KNIGHT, True), (chess.PAWN, False)],
        [(chess.ROOK, True), (chess.ROOK, True), (chess.PAWN, False)],
        [(chess.QUEEN, True), (chess.BISHOP, True), (chess.PAWN, False), (chess.PAWN, False)],
        [(chess.QUEEN, True), (chess.ROOK, False), (chess.PAWN, True)],
        [(chess.ROOK, True), (chess.KNIGHT, True), (chess.BISHOP, True), (chess.PAWN, False)],
        [(chess.QUEEN, True), (chess.BISHOP, False), (chess.PAWN, True), (chess.PAWN, False)],
    ]
    for kind, color in motifs[trial % len(motifs)]:
        squares = [s for s in chess.SQUARES if not board.piece_at(s)
                   and (kind != chess.PAWN or chess.square_rank(s) not in (0, 7))]
        board.set_piece_at(rng.choice(squares), chess.Piece(kind, color))
    board.turn = chess.WHITE
    board.castling_rights = 0
    board.fullmove_number = 1
    return board


def mine(seed: int, count: int, max_trials: int, output: Path) -> dict:
    rng = random.Random(seed)
    found, seen = [], set()
    for trial in range(max_trials):
        board = _sample_board(rng, trial)
        if (not board.is_valid() or board.is_game_over(claim_draw=False)
                or board.fen() in seen or mating_moves(board)):
            continue
        solution = solve_mate_in_two(board)
        if not branching_eligible(solution):
            continue
        entry = {"initial_fen": board.fen(), "search_trial": trial,
                 "solution": solution, "complexity": complexity(board, solution)}
        seen.add(board.fen())
        found.append(entry)
        print(f"found {len(found)} trial={trial} {board.fen()} {entry['complexity']}", flush=True)
        if len(found) >= count:
            break
    result = {"generator_version": VERSION, "search_seed": seed,
              "requested": count, "trials_examined": trial + 1, "positions": found}
    if len(found) < count:
        raise RuntimeError(f"Found only {len(found)}/{count} in {max_trials} trials")
    output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mine", action="store_true")
    parser.add_argument("--seed", type=int, default=20261124)
    parser.add_argument("--count", type=int, default=18)
    parser.add_argument("--max-trials", type=int, default=5000)
    parser.add_argument("--out", type=Path, default=SEED_PATH)
    args = parser.parse_args()
    if args.mine:
        mine(args.seed, args.count, args.max_trials, args.out)
    else:
        print(json.dumps(generate_planning(args.seed, args.count), indent=2))
