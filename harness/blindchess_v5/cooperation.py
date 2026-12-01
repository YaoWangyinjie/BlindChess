"""Versioned, conflicting archives with real text routing and optional handoff."""
from copy import deepcopy
import json

from blindchess_v3.contract import object_schema, response_instruction
from .tasks import RULES, State, public_initial, query_schema, grade, text


ARCHIVE_RULES = (
    "Archive entries are copies, not all authoritative. The revision registry identifies "
    "the authoritative revision and holder for every event ID. Apply only that revision "
    "(not necessarily the numerically largest revision). "
    "of each event, in ascending numeric event-ID order. Older copies may contain transcription "
    "errors. Recorders see only their own fragment and messages sent to them; they may "
    "summarize, flag gaps, ask the coordinator to fetch sources, or review supplied evidence. "
    "They cannot silently access other archives. The directory does not disclose which "
    "event archives are sufficient. Unknown is different from false. In the final response, "
    "use insufficient_information with state=null if necessary evidence is missing. "
    "When answering, cite the event IDs and authoritative revisions used to resolve each "
    "adopted historical proposal (its full copy/rebase chain), plus each game's last applied event."
)
CONDITIONS = ("autonomous", "fixed", "centralized", "no_communication")


def run_cooperation(case, primary, group, condition):
    if condition not in CONDITIONS:
        raise ValueError(condition)
    coop, budgets = case["cooperation"], case["budgets"]
    directory = coop["directory"]
    roles = [r["role"] for r in directory]
    opening = ("Initial positions: " + text(public_initial(case)) + "\nDirectory: " + text(directory)
               + "\nFinal query: " + text(case["final_query"]))
    manager = [{"role": "system", "content": RULES + " " + ARCHIVE_RULES}, {"role": "user", "content": opening}]
    if condition == "centralized":
        manager.append({"role": "user", "content": "Verified authoritative records: " + text(coop["canonical"])})
    sessions, histories, trace, comm = {}, {}, [], []
    handed_off = False
    limit = budgets["message_bytes"]

    def ask(actor, history, request, schema, phase):
        history.append({"role": "user", "content": request + "\n" + response_instruction(schema)})
        try:
            raw = actor(deepcopy(history), schema)
        except Exception as exc:
            exc.partial_result = {"trace": deepcopy(trace), "communication": deepcopy(comm)}
            raise
        history.append({"role": "assistant", "content": raw})
        trace.append({"stage": phase, "raw": raw})
        from .schema import valid
        try:
            value = json.loads(raw)
            if not valid(value, schema):
                raise ValueError("Schema mismatch")
        except (ValueError, TypeError) as exc:
            raise ValueError("Response schema violation") from exc
        return value

    def send(role, message, action):
        if role not in roles or len(message.encode("utf-8")) > limit:
            raise ValueError("Recipient or outgoing message budget invalid")
        if len(comm) >= budgets["max_exchanges"]:
            raise ValueError("Communication exchange budget exhausted")
        if role not in sessions:
            sessions[role] = group.open(role)
            histories[role] = [{"role": "system", "content": RULES + " " + ARCHIVE_RULES},
                               {"role": "user", "content": opening + "\nYour archive only: " + text(coop["views"][role])}]
        reply = ask(sessions[role], histories[role], f"Coordinator requests {action}: {message}\n"
                    f"Reply within {limit} UTF-8 bytes. State any missing sources or uncertain claims.",
                    object_schema({"message": {"type": "string"}}), "worker_reply")["message"]
        if len(reply.encode("utf-8")) > limit:
            raise ValueError("Incoming communication byte budget exceeded")
        comm.append({"recipient": role, "action": action, "request": message, "reply": reply,
                     "bytes": len(message.encode()) + len(reply.encode())})
        manager.append({"role": "user", "content": "Reply from " + role + ": " + reply})

    try:
        if condition == "fixed":
            # Preregistered directory order, no truth-based role selection.
            for role in roles:
                send(role, "Report relevant records, their revisions, and dependencies for the final query.", "send")
        if condition == "autonomous":
            route_schema = object_schema({"action": {"type": "string", "enum": ["send", "review", "handoff", "submit"]},
                                          "recipient": {"type": "string", "enum": roles + ["none"]},
                                          "message": {"type": "string"}})
            for _ in range(budgets["max_exchanges"] + 2):
                action = ask(primary, manager,
                             f"Choose send/review, handoff once, or submit. Exchanges remaining: {budgets['max_exchanges'] - len(comm)}. "
                             f"Requests/replies <= {limit} UTF-8 bytes; handoff note <= {budgets['note_bytes']} bytes. "
                             "Handoff uses recipient none and message as the sole note to a fresh coordinator. "
                             "Submit uses recipient none and empty message. Handoff cannot access old coordinator history.",
                             route_schema, "route")
                kind, role, message = action["action"], action["recipient"], action["message"]
                if kind == "submit":
                    if role != "none" or message:
                        raise ValueError("Invalid submit action")
                    break
                if kind == "handoff":
                    if handed_off or role != "none" or len(message.encode()) > budgets["note_bytes"]:
                        raise ValueError("Invalid handoff or note budget")
                    primary = group.open("coordinator_handoff")
                    handed_off = True
                    manager = [{"role": "system", "content": RULES + " " + ARCHIVE_RULES},
                               {"role": "user", "content": opening + "\nPrevious coordinator's note only: " + message}]
                else:
                    send(role, message, kind)
            else:
                raise ValueError("Routing action limit exhausted")
        state = State(case["initial_fens"])
        for event in case["events"]:
            state.apply(event)
        final_schema = object_schema({"status": {"type": "string", "enum": ["answer", "insufficient_information"]},
                                      "state": {"anyOf": [query_schema(case["final_query"]), {"type": "null"}]},
                                      "citations": {"type": "array", "items": object_schema({
                                          "id": {"type": "string"}, "revision": {"type": "integer", "minimum": 1}})}})
        final = ask(primary, manager, "Submit final state and citations, or explicitly abstain if information is insufficient.",
                    final_schema, "final")
        authority = {r["event"]["id"]: r["revision"] for r in coop["canonical"]}
        cited = {c["id"] for c in final["citations"] if authority.get(c["id"]) == c["revision"]}
        required = set(coop["required_citations"])
        fact_grade = grade(text(final["state"]), state.answer(case["final_query"]), query_schema(case["final_query"]))
        abstained = final["status"] == "insufficient_information"
        consistent = (abstained and final["state"] is None and not final["citations"]) or (not abstained and final["state"] is not None)
        citation_valid = (len(final["citations"]) == len(cited) and
                          all(authority.get(c["id"]) == c["revision"] for c in final["citations"]))
        terminal_fact_passed = consistent and not abstained and fact_grade["passed"]
        return {"status": "completed", "trace": trace, "communication": comm, "handoff_used": handed_off,
                "communication_bytes": sum(c["bytes"] for c in comm), "answer_coverage": int(not abstained),
                "format_valid": consistent, "fact_grade": fact_grade if not abstained else None,
                "terminal_fact_passed": terminal_fact_passed,
                "grounded_passed": terminal_fact_passed and citation_valid and required <= cited,
                "citation_valid": citation_valid,
                "required_evidence_coverage": len(cited & required) / len(required),
                "insufficient_information_recognized": (abstained and consistent) if condition == "no_communication" else None,
                "information_condition": condition, "no_communication_is_diagnostic_only": condition == "no_communication"}
    except ValueError as exc:
        return {"status": "protocol_or_budget_error", "error": str(exc), "trace": trace,
                "communication": comm, "terminal_passed": False}
