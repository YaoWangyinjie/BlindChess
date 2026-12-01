"""Run offline v2 integration plus unchanged v1 regression, retaining evidence."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "blindchess_v2" / "validation" / "test_release.json")
    args = parser.parse_args()
    suites = []
    for name, cwd, arguments in [
        ("v2", ROOT, ["-m", "unittest", "discover", "-s", "blindchess_v2", "-t", ".", "-v"]),
        ("v1_regression", ROOT / "blindchess_pilot", ["-m", "unittest", "test_pilot", "-v"]),
    ]:
        process = subprocess.run([sys.executable, *arguments], cwd=cwd, capture_output=True,
                                 text=True, encoding="utf-8", errors="replace", timeout=120)
        transcript = process.stdout + process.stderr
        match = re.search(r"Ran (\d+) tests? in ([\d.]+)s", transcript)
        suites.append({"suite": name, "exit_code": process.returncode,
                       "tests": int(match[1]) if match else None,
                       "seconds": float(match[2]) if match else None, "transcript": transcript})
        print(name, "PASS" if process.returncode == 0 else "FAIL", match[1] if match else "unknown")
    data = ROOT / "blindchess_v2" / "data"
    manifest = json.loads((data / "manifest.json").read_text(encoding="utf-8"))
    legacy_hash = sha256((ROOT / "blindchess_pilot" / "tasks.py").read_bytes()).hexdigest()
    result = {"utc": datetime.now(timezone.utc).isoformat(), "model_generation_calls": 0,
              "test_kind": "scripted_oracle_and_offline_framework_integration_not_model_capability",
              "cases_sha256": sha256((data / "cases.jsonl").read_bytes()).hexdigest(),
              "cases": manifest["cases"], "legacy_tasks_unchanged": legacy_hash == manifest["legacy_tasks_sha256"],
              "suites": suites}
    result["passed"] = result["legacy_tasks_unchanged"] and all(s["exit_code"] == 0 for s in suites)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("Evidence:", args.out)
    return int(not result["passed"])


if __name__ == "__main__":
    sys.exit(main())
