"""Budgeted multi-turn episodes with private referee and public text boundaries."""
import copy
import json

import chess

from .adapters import decide
from .budget import BudgetError, note_feedback
from .core import (events_text, gold_answer, grade_state, initial_text, msg, public_history,
                   query_text, replay, role_directory, state_text, strict_object)
from .planning import grade_execution, grade_plan, solve_mate_in_two

CONDITIONS = ("full", "short", "gold", "summary", "handoff", "gold-memory",
              "cooperate", "no-communication", "team-full", "plan-retention", "plan-handoff")


class Episode:
    def __init__(self, case, agent, ledger, condition="full", sender="reference",
                 compression_count=1, live_plies=4, communication_rounds=6):
        if condition not in CONDITIONS:
            raise ValueError(condition)
        if compression_count not in (1, 3, 5) or live_plies < 0 or communication_rounds < 1:
            raise ValueError("Invalid episode controls")
        if condition in {"cooperate", "no-communication", "team-full"} and not case.get("private_views"):
            raise ValueError("This task has no distributed information protocol")
        if condition.startswith("plan-") and case["query"]["kind"] != "plan":
            raise ValueError("Plan retention and plan handoff require a planning task")
        self.case, self.agent, self.ledger = case, agent, ledger
        self.condition, self.sender = condition, sender
        self.compression_count, self.live_plies = compression_count, live_plies
        self.communication_rounds = communication_rounds
        self.record = dict(case=case["id"], family_id=case["family_id"], split=case.get("split"),
                           domain=case["domain"], agent=agent, condition=condition,
                           sender=sender, turns=[], notes=[], communication=[], branches=[],
                           passed=False)

    def ask(self, history, request, phase, agent=None):
        history.append(msg("user", request))
        turn = {"phase": phase, "agent": agent or self.agent, "calls": []}
        self.record["turns"].append(turn)
        answer = decide(agent or self.agent, list(history), self.ledger, turn["calls"])
        if not isinstance(answer, str):
            raise ValueError("Candidate output must be text")
        turn["answer"] = answer
        history.append(msg("assistant", answer))
        return answer

    def checked_note(self, history, agent, phase, request=None):
        request = request or (
            f"Write a handoff memory in at most {self.ledger.config.note_bytes} UTF-8 bytes. "
            "Preserve the current states, historical rights, game versions and pending plans "
            "of all active games. A later question is not yet known. Return plain text.")
        for attempt in range(self.ledger.config.note_retries + 1):
            note = self.ask(history, request, f"{phase}-{attempt}", agent)
            check = note_feedback(note, self.ledger.config, attempt)
            self.record["notes"].append(dict(phase=phase, text=note, **check))
            if check["accepted"]:
                return note
            if not check["retry_allowed"]:
                raise BudgetError("note_budget", "Memory/message exceeds its byte budget; no text was delivered")
            request = check["feedback"]
        raise AssertionError("Unreachable")

    def prepare(self):
        if self.condition in {"full", "short", "gold"}:
            return public_history(self.case, self.condition)
        if self.condition == "plan-handoff":
            return public_history(self.case)
        if self.condition == "plan-retention":
            cut = len(self.case["events"]) // 2
            if any(e["game"] == self.case["query"]["game"] and e["kind"] == "COMMIT"
                   for e in self.case["events"][cut:]):
                raise ValueError("Plan-delay suffix must leave the target game unchanged")
            return public_history(self.case, stop=cut)
        if self.condition in {"cooperate", "no-communication", "team-full"}:
            return None
        checkpoints = sorted(set(self.case.get("checkpoints", [])))
        if len(checkpoints) < self.compression_count:
            raise ValueError("Task has fewer verified checkpoints than requested")
        # Spread selected checkpoints over the trajectory without inventing event boundaries.
        indices = [round((i + 1) * len(checkpoints) / self.compression_count) - 1
                   for i in range(self.compression_count)]
        selected = [checkpoints[i] for i in indices]
        history = [msg("user", initial_text(self.case))]
        previous = 0
        for index, cut in enumerate(selected):
            history.append(msg("user", events_text(self.case["events"][previous:cut])))
            author = self.sender if self.condition == "handoff" and index == 0 else self.agent
            if self.condition == "gold-memory":
                boards = replay(self.case, cut)
                note = "Verified diagnostic memory:\n" + "\n".join(
                    f"Game {g}: {state_text(b)}" for g, b in sorted(boards.items()))
                check = note_feedback(note, self.ledger.config)
                self.record["notes"].append(dict(phase="gold-memory", text=note, **check))
                if not check["accepted"]:
                    raise BudgetError("gold_note_infeasible", "Correct diagnostic memory cannot fit this channel")
            else:
                note = self.checked_note(history, author, f"memory-{index}")
            history = [msg("user", "Continuation after context reset. Prior memory only:\n" + note)]
            previous = cut
        history.append(msg("user", events_text(self.case["events"][previous:])))
        return history

    def coordinate(self):
        views = self.case["private_views"]
        histories = {role: public_history(self.case, event_ids=(None if self.condition == "team-full" else ids))
                     for role, ids in views.items()}
        manager = histories["coordinator"]
        roles = sorted(r for r in views if r != "coordinator")
        # The directory describes ownership, not chess conclusions or private events.
        directory = role_directory(self.case)
        question = query_text(self.case)
        manager.append(msg("user", "You coordinate a team. Recorder directory (role: games): "
                           + json.dumps(directory) + "\n" + question))
        rounds = 0 if self.condition == "no-communication" else self.communication_rounds
        for round_number in range(rounds + 1):
            allowed = round_number < rounds
            request = (('Request a text message with {"send":"ROLE","message":"QUESTION"}, or '
                        if allowed else "Communication rounds exhausted. ")
                       + 'submit {"final":ANSWER_OBJECT}. Final task:\n' + question)
            raw = self.ask(manager, request, f"route-{round_number}")
            try:
                action = strict_object(raw)
            except ValueError as exc:
                raise BudgetError("routing_format", str(exc)) from exc
            if set(action) == {"final"} and isinstance(action["final"], dict):
                return json.dumps(action["final"]), manager
            if (not allowed or set(action) != {"send", "message"} or action["send"] not in roles
                    or not isinstance(action["message"], str)):
                raise BudgetError("routing_format", "Invalid message routing action")
            if len(action["message"].encode("utf-8")) > self.ledger.config.note_bytes:
                raise BudgetError("message_budget", "Outgoing message exceeds channel limit")
            role = action["send"]
            note = self.checked_note(histories[role], self.agent, f"reply-{role}-{round_number}",
                                     "Coordinator asks: " + action["message"]
                                     + f"\nReply using only your supplied evidence in <= {self.ledger.config.note_bytes} UTF-8 bytes. Plain text.")
            self.record["communication"].append({"from": "coordinator", "to": role,
                                                 "request": action["message"], "reply": note})
            manager.append(msg("user", f"Message from {role}:\n{note}"))
        raise AssertionError("Unreachable")

    def execute_plan(self, raw, history):
        board = replay(self.case)[self.case["query"]["game"]]
        grade = grade_plan(board, raw)
        self.record["grade"] = grade
        self.record["passed"] = False
        if not grade.get("first_winning"):
            self.record["execution_coverage"] = 0
            return
        first = grade["first"]
        defenses = solve_mate_in_two(board)[first]
        if self.condition == "plan-retention":
            history.append(msg("user", events_text(self.case["events"][len(self.case["events"]) // 2:])))
        if self.condition == "plan-handoff":
            note = self.checked_note(history, self.sender, "plan-handoff",
                                     f"Write <= {self.ledger.config.note_bytes} UTF-8 bytes for a successor. "
                                     "Preserve the current target state and the submitted conditional plan. Plain text.")
            history = [msg("user", "Prior player's plan handoff:\n" + note)]
        self.record["execution_total_branches"] = len(defenses)
        self.record["execution_coverage"] = 0
        for defense in sorted(defenses):
            branch = copy.deepcopy(history)
            # Each clone receives only its actual defense; other clones' outputs never leak.
            answer = self.ask(branch, f"COMMIT [{self.case['query']['game']}] {first} {defense}\n"
                              'Continue the actual game. Return {"move":"UCI"}.', f"execute-{defense}")
            check = grade_execution(board, first, defense, answer)
            self.record["branches"].append({"defense": defense, "grade": check})
            self.record["execution_coverage"] += 1
        self.record["passed"] = grade["passed"] and all(b["grade"]["passed"] for b in self.record["branches"])

    def live_continue(self, history):
        game = self.case["query"]["game"]
        board = replay(self.case)[game]
        continuation = []
        self.record["continuation"] = continuation
        for ply in range(self.live_plies):
            if board.is_game_over(claim_draw=False):
                break
            if ply % 2 == 0:
                raw = self.ask(history, f'Game {game}: play one legal move. Return {{"move":"UCI"}}.', f"live-{ply}")
                try:
                    obj = strict_object(raw)
                    if set(obj) != {"move"} or not isinstance(obj["move"], str):
                        raise ValueError("move schema")
                    move = chess.Move.from_uci(obj["move"])
                    legal = move in board.legal_moves
                except (TypeError, ValueError):
                    continuation.append({"ply": ply, "format_valid": False, "legal": False})
                    break
                continuation.append({"ply": ply, "format_valid": True, "legal": legal, "move": move.uci()})
                if not legal:
                    break
            else:
                # A public, deterministic weak opponent; this is legal-state survival, not Elo.
                move = sorted(board.legal_moves, key=lambda m: m.uci())[0]
                continuation.append({"ply": ply, "opponent": True, "move": move.uci()})
            board.push(move)
            history.append(msg("user", f"COMMIT [{game}] {move.uci()}"))
        attempted = [v for v in continuation if not v.get("opponent")]
        self.record["continuation_passed"] = all(v["legal"] for v in attempted)
        self.record["continuation_candidate_moves"] = len(attempted)

    def run(self):
        try:
            history = self.prepare()
            if history is None:
                raw, history = self.coordinate()
            else:
                author = self.sender if self.condition == "plan-handoff" else self.agent
                if self.case["query"]["kind"] == "plan":
                    self.record["plan_author"] = author
                raw = self.ask(history, query_text(self.case), "submit", author)
            if self.case["query"]["kind"] == "plan":
                self.execute_plan(raw, history)
            else:
                self.record["grade"] = grade_state(self.case, raw)
                self.record["probe_passed"] = self.record["grade"]["passed"]
                self.record["passed"] = self.record["probe_passed"]
                if self.case["query"]["kind"] == "state" and self.live_plies:
                    self.live_continue(history)
                    self.record["passed"] = self.record["probe_passed"] and self.record["continuation_passed"]
                    self.record["episode_passed"] = self.record["passed"]
            self.record["status"] = "scored"
        except BudgetError as error:
            self.record.update(status="protocol_failure", passed=False, error_code=error.code, error=str(error))
        except Exception as error:
            self.record.update(status="runtime_error", passed=False, error=f"{type(error).__name__}: {error}")
        self.record["budget"] = self.ledger.snapshot()
        return self.record


def shadow_probe(case, agent, ledger, checkpoint):
    """Explicit separate intervention; never updates the main episode history."""
    clone = copy.deepcopy(case)
    clone["events"] = clone["events"][:checkpoint]
    clone["checkpoints"] = []
    clone["query"] = {"kind": "state", "game": case["query"]["game"],
                      "squares": list(chess.SQUARE_NAMES), "fields": ["turn", "castling", "ep_square"]}
    return Episode(clone, agent, ledger, live_plies=0).run()
