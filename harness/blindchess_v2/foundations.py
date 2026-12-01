"""Separate fact-filling and basic chess diagnostic, with no candidate tools.

Never imports or rewrites the complex corpus. The three response contracts share
exactly the same facts and question. Private expected answers only define public
key names and types, never the values rendered in a prompt.
"""
from blindchess_paths import REPO, dataset
import argparse
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
from importlib.metadata import version
import json
from pathlib import Path
import random
import re

import chess

from blindchess_pilot.local_runtime import local_endpoint
from blindchess_pilot.model import Endpoint
from .budget import AuditedBackend, BudgetConfig, BudgetError, LlamaInspector
from .core import diagnostic_object, same_shape, strict_object


ROOT = Path(__file__).resolve().parent
DATA = dataset("v2", "foundations")
MODES = ("compact_json", "explicit_json", "explicit_text")
PROTOCOL = "blindchess-foundations-v1.0"
SEED = 20261125
CONFIG = BudgetConfig(context_tokens=8192, output_tokens=512, max_calls=1,
                      total_tokens=8192, note_bytes=2048, note_retries=0)
SYSTEM = ("Use only the supplied facts. This is a text-only evaluation. "
          "No code, code execution, chess engines, external tools, board queries or retrieval. "
          "Return only the requested answer; do not provide reasoning or markdown fences.")


def flatten(obj, prefix=""):
    result = {}
    for key, value in obj.items():
        if "." in key:
            raise ValueError("Literal dotted JSON keys are ambiguous with nested field paths")
        path = prefix + key
        if isinstance(value, dict):
            result.update(flatten(value, path + "."))
        else:
            result[path] = value
    return result


def value_description(path, value):
    if type(value) is bool:
        return "a boolean: true or false"
    if path.startswith("pieces."):
        return "one character from K Q R B N P k q r b n p ."
    if path.startswith("values."):
        return "one character using the supplied category codes, or . for absent"
    if path == "turn":
        return "the string white or black"
    if path == "move":
        return "one UCI move string (source square + destination square, optional promotion letter)"
    raise ValueError("Unknown public field: " + path)


def public_shape(expected, prefix=""):
    return {k: (public_shape(v, prefix + k + ".") if isinstance(v, dict)
                else value_description(prefix + k, v)) for k, v in expected.items()}


def messages(case, mode):
    if mode not in MODES:
        raise ValueError(mode)
    # facts and question are deliberately byte-identical for all three modes.
    body = case["facts"] + "\n\nTask:\n" + case["question"] + "\n\nResponse contract:\n"
    shape = public_shape(case["expected"])
    if mode == "compact_json":
        contract = ("Return one JSON object with exactly this shape and keys. Replace the "
                    "type descriptions with your factual answers:\n" + json.dumps(shape))
    else:
        fields = flatten(case["expected"])
        descriptions = "\n".join(f"- {key}: {value_description(key, value)}."
                                  for key, value in fields.items())
        if mode == "explicit_json":
            contract = ("Return exactly one JSON object and nothing else. Required shape (the "
                        "strings below describe types, not answers):\n" + json.dumps(shape)
                        + "\nField requirements:\n" + descriptions
                        + "\nUse exactly the requested keys at every level. Do not add other "
                        "records or squares. Fill every requested field from the supplied facts. "
                        "Do not copy type descriptions. Quote strings; booleans are unquoted "
                        "lowercase true or false. No explanation, comments, or code fences.")
        else:
            contract = ("Return only one field=value line for each field below. Use the dotted "
                        "field names literally; do not output JSON, quotes, bullets, or code fences. "
                        "No spaces are required around =. Field order does not matter.\n"
                        + descriptions + "\nUse exactly the requested fields, once each. "
                        "Do not add other records or squares. Fill every requested field from "
                        "the supplied facts. Do not copy type descriptions. Boolean values "
                        "are lowercase true or false. No explanation.")
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": body + contract}]


def valid_value(path, value, expected):
    if type(value) is not type(expected):
        return False
    if type(expected) is bool:
        return True
    if path.startswith("pieces."):
        return len(value) == 1 and value in "KQRBNPkqrbnp."
    if path.startswith("values."):
        return len(value) == 1
    if path == "turn":
        return value in {"white", "black"}
    if path == "move":
        if re.fullmatch(r"[a-h][1-8][a-h][1-8][qrbn]?", value) is None:
            return False
        try:
            chess.Move.from_uci(value)
            return True
        except ValueError:
            return False
    return False


def parse_lines(raw, expected, diagnostic=False):
    fields = flatten(expected)
    result = {}
    for line in raw.strip().splitlines():
        line = line.strip()
        if not line:
            continue
        if line.count("=") != 1:
            if diagnostic:
                continue
            raise ValueError("Expected exactly one equals sign on each line")
        key, value = (part.strip() for part in line.split("=", 1))
        if key in result:
            raise ValueError("Duplicate field")
        if key not in fields:
            if diagnostic:
                continue
            raise ValueError("Unrequested field")
        if type(fields[key]) is bool:
            value = {"true": True, "false": False}.get(value, value)
        result[key] = value
    return result


def grade(case, raw, mode):
    if mode not in MODES:
        raise ValueError(mode)
    expected = flatten(case["expected"])
    values = {}
    format_valid = False
    parse_error = None
    try:
        if mode == "explicit_text":
            values = parse_lines(raw, case["expected"])
            format_valid = set(values) == set(expected)
        else:
            obj = strict_object(raw)
            values = flatten(obj)
            format_valid = same_shape(obj, case["expected"])
    except (ValueError, TypeError, AttributeError) as exc:
        parse_error = str(exc)
        try:
            values = (parse_lines(raw, case["expected"], diagnostic=True)
                      if mode == "explicit_text" else flatten(diagnostic_object(raw)))
        except (ValueError, TypeError, AttributeError):
            values = {}
    field_results = {}
    for key, answer in expected.items():
        present = key in values
        valid = present and valid_value(key, values[key], answer)
        if valid and key.startswith("values.") and "public_codes" in case:
            valid = values[key] in {*case["public_codes"], "."}
        correct = valid and (values[key] in case["accepted_moves"] if key == "move"
                             else values[key] == answer)
        field_results[key] = {"present": present, "valid": valid, "correct": correct,
                              "predicted": values.get(key), "expected": answer}
        format_valid = format_valid and valid
    content_correct = all(item["correct"] for item in field_results.values())
    result = {"format_valid": format_valid, "passed": format_valid and content_correct,
              "content_correct": content_correct, "parse_error": parse_error,
              "fields_total": len(expected), "fields_recovered": sum(v["valid"] for v in field_results.values()),
              "fields_correct": sum(v["correct"] for v in field_results.values()), "fields": field_results}
    if case["domain"] == "planning" and field_results["move"]["valid"]:
        board = chess.Board(case["provenance"]["final_fen"])
        move = chess.Move.from_uci(values["move"])
        result["move_legal"] = move in board.legal_moves
        result["move_mates"] = values["move"] in case["accepted_moves"]
    return result


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def sources():
    paths = [ROOT / "foundations.py", ROOT / "foundations_cases.py", ROOT / "budget.py", ROOT / "core.py",
             ROOT.parent / "blindchess_pilot" / "model.py", ROOT.parent / "blindchess_pilot" / "local_runtime.py"]
    return {str(p.relative_to(ROOT.parent)): digest(p) for p in paths}


def load_cases():
    path = DATA / "cases.jsonl"
    manifest = json.loads((DATA / "manifest.json").read_text(encoding="utf-8"))
    if digest(path) != manifest["cases_sha256"]:
        raise ValueError("Frozen foundations corpus hash mismatch")
    cases = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    prompt_path = DATA / "public_prompts.jsonl"
    if digest(prompt_path) != manifest["prompt_sha256"]:
        raise ValueError("Frozen public prompt hash mismatch")
    public = [{"audit_id": c["id"], "mode": mode, "messages": messages(c, mode)}
              for c in cases for mode in MODES]
    frozen = [json.loads(line) for line in prompt_path.read_text(encoding="utf-8").splitlines()]
    if public != frozen:
        raise ValueError("Current renderer differs from frozen public prompts")
    return cases, manifest


def build():
    from .foundations_cases import build_cases
    cases = build_cases()
    if len(cases) != 32 or Counter(c["domain"] for c in cases) != Counter(dict.fromkeys(
            ("facts", "state", "legality", "planning"), 8)):
        raise ValueError("Expected eight cases in each domain")
    if len({c["id"] for c in cases}) != len(cases):
        raise ValueError("Duplicate case ID")
    DATA.mkdir(exist_ok=True)
    path = DATA / "cases.jsonl"
    content = "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in cases)
    if path.exists() and path.read_text(encoding="utf-8") != content:
        raise ValueError("Refusing to overwrite a changed frozen foundations corpus")
    path.write_text(content, encoding="utf-8")
    public = [{"audit_id": c["id"], "mode": mode, "messages": messages(c, mode)}
              for c in cases for mode in MODES]
    (DATA / "public_prompts.jsonl").write_text("".join(json.dumps(p) + "\n" for p in public), encoding="utf-8")
    manifest = {"protocol": PROTOCOL, "cases": len(cases), "by_domain": dict(Counter(c["domain"] for c in cases)),
                "cases_sha256": digest(path), "prompt_sha256": digest(DATA / "public_prompts.jsonl"),
                "candidate_code_tools": False, "modes": MODES, "budgets": asdict(CONFIG),
                "construct_date_client": "2026-11-25"}
    (DATA / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(json.dumps(manifest, indent=2))


def run(args):
    cases, manifest = load_cases()
    if args.out.exists():
        raise ValueError("Output already exists; never overwrite measured runs")
    protocol = args.out.parent / "protocol.md"
    if not protocol.exists():
        raise ValueError("Freeze protocol.md in the output directory before any generations")
    calibration = [(c, mode) for c in cases if c["domain"] == "facts" for mode in MODES]
    chess_tasks = [(c, mode) for c in cases if c["domain"] != "facts" for mode in MODES]
    rng = random.Random(SEED)
    rng.shuffle(calibration)
    rng.shuffle(chess_tasks)
    schedule = calibration + chess_tasks
    frozen_sources = sources()
    weights = ROOT.parent / "blindchess_pilot" / ".local-model" / args.weights
    configuration = {"protocol": PROTOCOL, "cases_sha256": manifest["cases_sha256"],
                     "public_prompts_sha256": manifest["prompt_sha256"], "protocol_sha256": digest(protocol),
                     "budgets": asdict(CONFIG), "temperature": 0, "server_seed": 42,
                     "schedule_seed": SEED, "request_timeout_seconds": 600,
                     "weights": args.weights, "weights_sha256": digest(weights), "source_hashes": frozen_sources,
                     "packages": {"chess": version("chess")}, "candidate_tools": [],
                     "decoding_constraint": None, "fresh_conversation_each_call": True,
                     "utc": datetime.now(timezone.utc).isoformat()}
    with local_endpoint(args.weights, True, 1, args.device, context_per_slot=CONFIG.context_tokens) as (base, model):
        inspector = LlamaInspector(base)
        configuration.update(model=model, runtime=inspector.verify_context(CONFIG.context_tokens, 1))
        backend = Endpoint(base, model, max_tokens=CONFIG.output_tokens, timeout=600)
        # Exact all-prompt preflight, including full completion reservation, before first generation.
        preflight = [inspector.count_prompt_tokens(messages(c, mode)) for c, mode in schedule]
        if max(preflight) + CONFIG.output_tokens > CONFIG.context_tokens:
            raise ValueError("At least one complete request exceeds context")
        configuration["preflight"] = {"max_prompt_tokens": max(preflight),
            "input_tokens_total": sum(preflight), "maximum_output_tokens_total": len(schedule) * CONFIG.output_tokens,
            "reserved_token_upper_bound": sum(preflight) + len(schedule) * CONFIG.output_tokens}
        with args.out.open("x", encoding="utf-8") as output:
            for index, (case, mode) in enumerate(schedule, 1):
                public_messages = messages(case, mode)
                ledger = AuditedBackend(backend, CONFIG, inspector.count_prompt_tokens)
                result = {"case": case["id"], "domain": case["domain"], "mode": mode,
                          "messages": public_messages, "config": configuration, "schedule_index": index}
                try:
                    raw, usage, finish = ledger(public_messages)
                    result.update(status="completed", raw=raw, grade=grade(case, raw, mode))
                except BudgetError as exc:
                    result.update(status="runtime_error", error_code=exc.code, error=str(exc))
                result["budget"] = ledger.snapshot()
                output.write(json.dumps(result, ensure_ascii=False) + "\n")
                output.flush()
                print(index, model, case["id"], mode, result["status"],
                      result.get("grade", {}).get("passed"), flush=True)
                if result["status"] != "completed":
                    raise RuntimeError("Stopped after recorded runtime/accounting error; do not mislabel it as chess failure")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("build")
    runner = sub.add_parser("run")
    runner.add_argument("--weights", required=True)
    runner.add_argument("--out", type=Path, required=True)
    runner.add_argument("--device", default="Vulkan1")
    args = parser.parse_args()
    build() if args.command == "build" else run(args)


if __name__ == "__main__":
    main()
