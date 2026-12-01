"""Autonomous routing over the existing four-world development evidence task."""
import json

from blindchess_v2.core import grade_state, msg, public_history, query_text, role_directory, strict_object
from blindchess_v3.contract import object_schema, response_instruction
from blindchess_v3.dialogue import query_schema
from blindchess_v3.sessions import ProtocolError
from .protocol import PIECE_RULES, STANDARD_START


CONDITIONS = ("autonomous", "fixed", "centralized", "no_communication")
MESSAGE = object_schema({"message": {"type": "string"}})
RULES = ("Use only supplied text. Execute no code and use no tools or engines. "
         "COMMIT changes the named game. ANALYSIS and ADVICE do not change it. "
         "Private event views can be incomplete. Preserve uncertainty and cite event IDs when communicating. "
         + PIECE_RULES + " " + STANDARD_START)


def run_episode(case, primary, group, condition, max_messages=4, message_bytes=4096):
    if condition not in CONDITIONS:
        raise ValueError("Unknown orchestration condition")
    views = case["private_views"]
    roles = sorted(role for role in views if role != "coordinator")
    directory = role_directory(case)
    roles_text = json.dumps(directory, ensure_ascii=False)
    manager = [msg("system", RULES)] + public_history(
        case, event_ids=None if condition == "centralized" else views["coordinator"])
    manager.append(msg("user", "You coordinate this task. Recorder directory:\n" + roles_text
                       + f"\nEach outgoing request and each reply is limited to {message_bytes} UTF-8 bytes. "
                       "The limit applies to the message string.\n" + query_text(case)))
    sessions, histories = {}, {}
    record = {"status": "completed", "passed": False, "condition": condition,
              "communication": [], "trace": [], "message_bytes": 0,
              "communication_policy": {"max_exchanges": max_messages, "bytes_per_message": message_bytes}}

    def ask(actor, history, text, schema, phase):
        history.append(msg("user", text + "\n" + response_instruction(schema)))
        raw = actor(history, schema)
        history.append(msg("assistant", raw))
        record["trace"].append({"phase": phase, "session_id": actor.session_id, "raw": raw})
        return raw

    def send(role, text, action):
        if len(text.encode("utf-8")) > message_bytes:
            raise ProtocolError("communication_budget", "Outgoing message exceeds byte allowance")
        if role not in sessions:
            sessions[role] = group.open(role)
            histories[role] = [msg("system", RULES)] + public_history(case, event_ids=views[role])
        raw = ask(sessions[role], histories[role],
                  f"Coordinator requests {action}: {text}\nReply within {message_bytes} UTF-8 bytes.", MESSAGE, "worker_reply")
        reply = strict_object(raw)
        if set(reply) != {"message"} or not isinstance(reply["message"], str):
            raise ProtocolError("communication_format", "Worker must return a text message")
        size = len(reply["message"].encode("utf-8"))
        if size > message_bytes:
            raise ProtocolError("communication_budget", "Reply exceeds byte allowance")
        record["communication"].append({"action": action, "recipient": role, "request": text,
                                         "reply": reply["message"]})
        record["message_bytes"] += len(text.encode("utf-8")) + size
        manager.append(msg("user", f"Message from {role}:\n" + reply["message"]))

    try:
        if condition == "fixed":
            for role in roles:
                send(role, "Report evidence relevant to this task.\n" + query_text(case), "send")
        elif condition == "autonomous":
            action_schema = object_schema({"action": {"type": "string", "enum": ["send", "review", "submit"]},
                                           "recipient": {"type": "string", "enum": roles + ["none"]},
                                           "message": {"type": "string"}})
            for index in range(max_messages + 1):
                raw = ask(primary, manager,
                          f"Choose send, review or submit. {max_messages - index} message exchanges remain. "
                          "For send/review select a recorder and write the request. For submit use recipient none "
                          "and an empty message; the next request collects your final answer.",
                          action_schema, "route")
                action = strict_object(raw)
                if set(action) != {"action", "recipient", "message"} or not isinstance(action["message"], str):
                    raise ProtocolError("routing_format", "Invalid routing fields")
                if action["action"] == "submit":
                    if action["recipient"] != "none" or action["message"]:
                        raise ProtocolError("routing_format", "Submit requires recipient none and empty message")
                    break
                if action["action"] not in {"send", "review"} or action["recipient"] not in roles:
                    raise ProtocolError("routing_format", "Invalid action or recipient")
                if index == max_messages:
                    raise ProtocolError("communication_budget", "Message exchange limit exhausted")
                send(action["recipient"], action["message"], action["action"])
        raw = ask(primary, manager, query_text(case), query_schema(case["query"]), "final")
        grade = grade_state(case, raw)
        contacted = {item["recipient"] for item in record["communication"]}
        required = set(case["metadata"].get("required_role_by_dependency", {}).values())
        record.update(raw=raw, grade=grade, passed=grade["passed"], contacted_roles=sorted(contacted),
                      required_source_coverage=len(required & contacted) / len(required) if required else None)
        return record
    except (ValueError, TypeError) as exc:
        error = ProtocolError("routing_format", str(exc))
        error.partial_result = record
        raise error from exc
    except Exception as exc:
        exc.partial_result = record
        raise
