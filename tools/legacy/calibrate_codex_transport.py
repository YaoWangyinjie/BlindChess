"""Live transport-only calibration. Contains no chess position, question or judge.

Seven short generations check echo, persistent state, process restart, selective
handoff and fresh-session isolation. No corpus or project document is loaded by
the participant. Every attempt has a new directory; failures are never retried.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import secrets
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from blindchess_v5.codex_backend import CodexBackend, StdioRPC
from blindchess_v5.transport import Delivery, digest, encoded, save

INSTRUCTIONS = (
    "You participate ONLY in a text-transport integration check. There are no chess questions. "
    "Use only messages in this session. Never call tools, execute code, read files, use the web, "
    "read project documents/datasets/answers, or access other conversations or agents. "
    "You have no environment access. Return only the requested JSON. A field whose value was "
    "not supplied to THIS session must be null; do not invent it or retrieve it elsewhere."
)


def schema(properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("discover", "run"), required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--model", default="gpt-6.1-sol")
    parser.add_argument("--effort", default="xhigh")
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    executable = shutil.which("codex")
    spec = {"scope": "non_chess_transport_only", "max_generations": 7, "max_total_tokens_soft": 100000,
            "model": args.model, "effort": args.effort, "candidate_tools": [], "private_dataset_access": False,
            "code_sha256": digest(Path(__file__).read_bytes()),
            "backend_sha256": digest((ROOT / "blindchess_v5/codex_backend.py").read_bytes()),
            "transport_sha256": digest((ROOT / "blindchess_v5/transport.py").read_bytes())}
    save(out / "spec.json", spec)
    with tempfile.TemporaryDirectory(prefix="codex-transport-only-") as clean:
        rpc = None
        try:
            rpc = StdioRPC(executable, clean, out / "phase1/rpc.jsonl", timeout=90)
            backend = CodexBackend(rpc, args.model, args.effort, clean, instructions=INSTRUCTIONS)
            if args.mode == "discover":
                models = rpc.call("model/list", {})
                save(out / "models.json", models)
                print(json.dumps({"requested_model": args.model, "matches": [m for m in models["data"]
                      if m.get("model") == args.model or m.get("id") == args.model]}, ensure_ascii=False), flush=True)
                return
            private_code = "private-" + secrets.token_hex(6)
            label = "parcel-" + secrets.token_hex(4)
            literal = '字节回显🌿\n第二行\t"引号"\\末尾'
            save(out / "fixture.json", {"private_code": private_code, "public_label": label, "literal": literal})
            delivery = Delivery(out / "deliveries", backend, max_requests=7, max_response_bytes=4096,
                                max_total_tokens=100000)
            responses, checks, contexts = [], [], set()
            nullable_string = {"type": ["string", "null"]}
            nullable_int = {"type": ["integer", "null"]}

            def send(context, content, output_schema, expected, check_name):
                request = "Q" + str(len(responses) + 1).zfill(3)
                fresh = context not in contexts
                messages = [{"role": "user", "content": content}]
                packet = {"episode": "NET01", "request": request, "context": context,
                          "fresh_context": fresh, "messages": messages, "delta": messages, "schema": output_schema}
                receipt = delivery.deliver(packet)
                value = json.loads(receipt.raw)
                checks.append({"check": check_name, "passed": value == expected, "request": request,
                               "session_id": receipt.session_id, "usage": receipt.usage,
                               "prompt_sha256": digest(receipt.received_prompt.encode())})
                responses.append(receipt)
                contexts.add(context)
                save(out / "checks.partial.json", checks)
                print(json.dumps({"check": check_name, "passed": value == expected,
                                  "request": request, "total_tokens": receipt.usage["total_tokens"]}), flush=True)
                if value != expected:
                    raise RuntimeError("Transport fixture mismatch: " + check_name)
                return value

            send("SESSION_A", "Remember these session values: " + json.dumps({"private_code": private_code,
                 "public_label": label, "count": 1}, ensure_ascii=False) + "\nReturn only {echo:<exact literal>}. Literal: "
                 + json.dumps(literal, ensure_ascii=False), schema({"echo": {"type": "string"}}), {"echo": literal}, "unicode_echo")
            state_schema = schema({"private_code": nullable_string, "public_label": nullable_string, "count": nullable_int})
            send("SESSION_A", "Change count to 2. Report the private_code and public_label remembered from this session, and count.",
                 state_schema, {"private_code": private_code, "public_label": label, "count": 2}, "continuous_session")
            # Real app-server process shutdown, not a reworded request or replay.
            rpc.close()
            rpc = StdioRPC(executable, clean, out / "phase2/rpc.jsonl", timeout=90)
            backend = CodexBackend(rpc, args.model, args.effort, clean, instructions=INSTRUCTIONS)
            delivery.backend = backend
            note_schema = schema({"public_label": {"type": "string"}, "count": {"type": "integer"}})
            resumed = send("SESSION_A", "Report the remembered private_code. Change count to 3. Also produce note containing "
                           "ONLY public_label and count, for a new session. Do not include private_code inside note.",
                           schema({"private_code": nullable_string, "note": note_schema}),
                           {"private_code": private_code, "note": {"public_label": label, "count": 3}}, "process_restart_resume")
            handoff = "This is a NEW session. Only this handoff note is available: " + json.dumps(resumed["note"], ensure_ascii=False)
            assert private_code not in handoff
            send("SESSION_B", handoff + "\nReport private_code, public_label and count. Unknown values must be null.",
                 state_schema, {"private_code": None, "public_label": label, "count": 3}, "selective_handoff_isolation")
            send("SESSION_B", "Change count to 4. Report private_code, public_label and count from this session only.",
                 state_schema, {"private_code": None, "public_label": label, "count": 4}, "receiver_continuity")
            send("SESSION_A", "Report the private_code, public_label and count in THIS session. No updates in this request.",
                 state_schema, {"private_code": private_code, "public_label": label, "count": 3}, "no_receiver_writeback")
            send("SESSION_C", "This is a NEW session without a handoff note. Report private_code, public_label and count "
                 "only if supplied to this session, otherwise null. No tools or retrieval.", state_schema,
                 {"private_code": None, "public_label": None, "count": None}, "fresh_session_isolation")
            session_map = {context: [] for context in contexts}
            for intent in (out / "deliveries").glob("*/intent.json"):
                context = json.loads(intent.read_bytes())["request"]["context"]
                receipt = json.loads((intent.parent / "receipt.json").read_bytes())
                session_map[context].append(receipt["session_id"])
            assert all(len(set(s)) == 1 for s in session_map.values())
            assert len({s[0] for s in session_map.values()}) == 3
            result = {"status": "completed", "checks": checks, "generations": len(responses),
                      "chess_episodes": 0, "sessions": session_map, "all_checks_passed": all(c["passed"] for c in checks),
                      "total_tokens": sum(r.usage["total_tokens"] for r in responses),
                      "tool_calls_observed": 0, "server_user_echoes_matched": len(responses),
                      "hard_os_isolation": False, "currency_cost": None}
            save(out / "result.json", result)
            print(json.dumps({k: v for k, v in result.items() if k not in {"checks", "sessions"}}, ensure_ascii=False), flush=True)
        except BaseException as exc:
            save(out / "failure.json", {"type": type(exc).__name__, "message": str(exc), "automatic_retry": False})
            raise
        finally:
            if rpc is not None:
                rpc.close()


if __name__ == "__main__":
    main()
