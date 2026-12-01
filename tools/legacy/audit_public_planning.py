"""Post-hoc reconstruction of planning boards from declared public messages.

This does not call the benchmark's state parser, move grader or mate solver.
It uses python-chess to check the reconstructed positions and legal moves.
Run only after analyze_hard_codex has released the complete study.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re

import chess


STATE = re.compile(r"pieces: (.*?); turn=(white|black); castling=([^;]+); "
                   r"ep_square=([^;]+); halfmove_clock=(\d+); fullmove_number=(\d+)\.")
COMMIT = re.compile(r"Game P COMMIT (?:opponent )?([a-h][1-8][a-h][1-8][qrbn]?)\.")


def parse_state(text):
    match = STATE.search(text)
    if not match:
        raise AssertionError("Public state cannot be parsed")
    pieces, turn, castling, ep, halfmove, fullmove = match.groups()
    board = chess.Board(None)
    for pair in pieces.split():
        square, symbol = pair.split("=")
        board.set_piece_at(chess.parse_square(square), chess.Piece.from_symbol(symbol))
    board.turn = turn == "white"
    board.set_castling_fen(castling)
    board.ep_square = None if ep == "-" else chess.parse_square(ep)
    board.halfmove_clock, board.fullmove_number = int(halfmove), int(fullmove)
    assert board.is_valid(), "Invalid reconstructed public board"
    return board


def reconstruct(messages):
    board, verified = None, 0
    for message in messages:
        text = message["content"]
        if message["role"] == "system":
            continue
        if "P initial position before the next official event:" in text:
            assert board is None
            board = parse_state(text.split("P initial position before the next official event:", 1)[1])
        if board is None:
            raise AssertionError("Missing public initial state")
        if message["role"] == "user":
            for move in COMMIT.findall(text):
                assert chess.Move.from_uci(move) in board.legal_moves, ("Illegal delivered COMMIT", move)
                board.push_uci(move)
            if "Verified current P position:" in text:
                explicit = parse_state(text.split("Verified current P position:", 1)[1])
                assert explicit.fen() == board.fen(), "Gold state differs from public-history replay"
                verified += 1
        elif message["role"] == "assistant":
            obj = json.loads(text)
            if "move" in obj:
                move = chess.Move.from_uci(obj["move"])
                assert move in board.legal_moves, "An illegal prior candidate move was continued"
                board.push(move)
    return board, verified


def audit(directory, analysis_name="analysis.json", report_name="public_planning_audit.json"):
    for name in (analysis_name, report_name):
        if Path(name).name != name or not name.endswith(".json"):
            raise ValueError("Artifact names must be JSON filenames inside the study directory")
    analysis = json.loads((directory / analysis_name).read_bytes())
    # The case payload location is part of the frozen manifest, read via the
    # relay loader only; reconstruction and legality checks remain independent.
    from blindchess_v4 import challenge_relay
    _, cases = challenge_relay.load(directory)
    observations = []
    for episode in analysis["episodes"]:
        if episode["domain"] != "planning":
            continue
        journal = Path(episode["attempt_run"]) / "private" / (episode["attempt_episode"] + ".json")
        saved = json.loads(journal.read_bytes())
        decisions = iter(episode["decisions"])
        for record in saved["records"]:
            obj = json.loads(record["raw"])
            if "move" not in obj:
                continue
            decision = next(decisions)
            board, verified = reconstruct(record["packet"]["messages"])
            case = cases[episode["case"]]
            private_board = chess.Board(case["initial_fen"])
            private_board.push_uci(case["update"])
            for step in decision["path"]:
                private_board.push_uci(step)
            assert private_board.fen() == board.fen(), "Private and public state mismatch"
            move = chess.Move.from_uci(obj["move"])
            legal = move in board.legal_moves
            assert legal == decision["legal"], "Legality score mismatch"
            row = {"episode": episode["episode"], "request": record["packet"]["request"],
                   "path": decision["path"], "public_reconstructed_fen": board.fen(),
                   "move": obj["move"], "legal": legal, "gold_states_verified": verified,
                   "policy_checks": []}
            if legal:
                after = board.copy()
                after.push(move)
                defenses = {m.uci() for m in after.legal_moves}
                supplied = {r["defense"] for r in obj["replies"]}
                row.update(checkmate=after.is_checkmate(),
                           missing_defenses=sorted(defenses - supplied),
                           extra_defenses=sorted(supplied - defenses))
                if decision.get("required_defenses") is not None:
                    assert len(defenses) == decision["required_defenses"]
                    assert row["missing_defenses"] == decision["missing_defenses"]
                    assert row["extra_defenses"] == decision["extra_defenses"]
                for reply in obj["replies"]:
                    item = dict(reply)
                    item["defense_legal"] = reply["defense"] in defenses
                    if item["defense_legal"]:
                        branch = after.copy()
                        branch.push_uci(reply["defense"])
                        response = chess.Move.from_uci(reply["response"])
                        item["response_legal"] = response in branch.legal_moves
                        if item["response_legal"]:
                            branch.push(response)
                            item["response_is_checkmate"] = branch.is_checkmate()
                    row["policy_checks"].append(item)
            observations.append(row)
        assert next(decisions, None) is None
    output = {"planning_episodes": sum(e["domain"] == "planning" for e in analysis["episodes"]),
              "decisions_checked": len(observations), "public_private_states_match": True,
              "legality_and_observed_defense_scores_match": True, "observations": observations,
              "limits": ["Uses declared public packets; actual encrypted delivery bodies are not independently verified.",
                         "Uses the same python-chess rules library, but no benchmark parser, grader or mate solver.",
                         "Does not independently prove every forced-mate solution or every unexecuted conditional response."],
              "analysis_artifact": analysis_name,
              "analysis_sha256": sha256((directory / analysis_name).read_bytes()).hexdigest(),
              "manifest_sha256": sha256((directory / "private" / "manifest.json").read_bytes()).hexdigest(),
              "script_sha256": sha256(Path(__file__).read_bytes()).hexdigest()}
    with (directory / report_name).open("x", encoding="utf-8") as stream:
        json.dump(output, stream, ensure_ascii=False, indent=2)
    print(json.dumps({k: v for k, v in output.items() if k not in ("observations", "limits")}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--analysis-name", default="analysis.json")
    parser.add_argument("--report-name", default="public_planning_audit.json")
    args = parser.parse_args()
    audit(args.out, args.analysis_name, args.report_name)
