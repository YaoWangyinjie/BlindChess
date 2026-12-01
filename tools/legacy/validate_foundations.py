"""Recheck the foundations study without making any model or network calls."""
import argparse
from hashlib import sha256
import io
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from blindchess_v2.analyze_foundations import analyze_model, read_jsonl
from blindchess_v2.foundations import load_cases


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    modules = ["blindchess_v2.test_" + name for name in (
        "foundations_cases", "foundations", "analyze_foundations", "normalize_foundations", "budget")]
    stream = io.StringIO()
    tests = unittest.TextTestRunner(stream=stream, verbosity=1).run(
        unittest.defaultTestLoader.loadTestsFromNames(modules))
    frozen = {
        "blindchess_v2/data/cases.jsonl": "6e526f583233a1c15c2669a34d725344fa14137b8f048e3aa0fb9150b6b97e2f",
        "blindchess_pilot/tasks.py": "cefedff98546172e5ee2069b32464602fb08992b4db44766110d8a524bb62383",
    }
    original = {name: {"sha256": digest(ROOT / name), "unchanged": digest(ROOT / name) == expected}
                for name, expected in frozen.items()}
    cases, manifest = load_cases()
    models, shared = {}, None
    for name in ("q3", "q25"):
        records = read_jsonl(args.directory / (name + ".jsonl"))
        analysis = analyze_model(cases, records, manifest["cases_sha256"], shared)
        shared = analysis["shared_config"]
        config = analysis["config"]
        same_sources = all(digest(ROOT / file) == expected for file, expected in config["source_hashes"].items())
        same_protocol = digest(args.directory / "protocol.md") == config["protocol_sha256"]
        models[name] = {"record_count": len(records), "raw_sha256": digest(args.directory / (name + ".jsonl")),
                        "source_files_unchanged_since_run": same_sources, "frozen_protocol_unchanged": same_protocol,
                        "all_raw_answers_regraded": True, "complete_matrix": len(records) == 96,
                        "totals": analysis["totals"]}
    passed = (tests.wasSuccessful() and all(v["unchanged"] for v in original.values())
              and all(v["source_files_unchanged_since_run"] and v["frozen_protocol_unchanged"]
                      and v["complete_matrix"] and not v["totals"]["runtime_errors"]
                      and not v["totals"]["accounting_incomplete"] for v in models.values()))
    output = {"client_date": "2026-11-25", "scope": "offline_validation_no_generations", "passed": passed,
              "tests": {"run": tests.testsRun, "failures": len(tests.failures), "errors": len(tests.errors),
                        "skipped": len(tests.skipped), "output": stream.getvalue()},
              "original_artifacts": original, "foundation_manifest": manifest, "models": models}
    (args.directory / "verification.json").write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"passed": passed, "tests": output["tests"], "models": {k: v["record_count"] for k, v in models.items()}}, ensure_ascii=False, indent=2))
    return int(not passed)


if __name__ == "__main__":
    raise SystemExit(main())
