"""Static release checks only: no models, no episode execution, no network."""
from collections import Counter
from hashlib import sha256
from pathlib import Path
from urllib.parse import unquote
import ast
import json
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "harness"))


def files():
    return sorted(p for p in ROOT.rglob("*") if p.is_file()
                  and not set(p.relative_to(ROOT).parts) & {".git", ".venv", "__pycache__", "runs"}
                  and not any(x.endswith(".egg-info") for x in p.parts))


def main():
    errors, counts = [], Counter()
    for path in files():
        relative = path.relative_to(ROOT).as_posix()
        if path.suffix == ".py":
            try:
                ast.parse(path.read_text(encoding="utf-8-sig"))
                counts["python_files"] += 1
            except SyntaxError as exc:
                errors.append(f"syntax: {relative}: {exc}")
        if path.suffix in {".json", ".jsonl"}:
            try:
                raw = path.read_text(encoding="utf-8-sig")
                if path.suffix == ".jsonl":
                    for line in raw.splitlines():
                        if line.strip():
                            json.loads(line)
                else:
                    json.loads(raw)
                counts["json_files"] += 1
            except (ValueError, UnicodeError) as exc:
                errors.append(f"json: {relative}: {exc}")
        if path.suffix == ".md":
            counts["markdown_files"] += 1
            for match in re.finditer(r"\[[^\]]*\]\(([^)]+)\)", path.read_text(encoding="utf-8")):
                target = match[1].strip("<>").split("#", 1)[0]
                if not target or re.match(r"^[a-zA-Z]+://|^mailto:", target):
                    continue
                if not (path.parent / unquote(target)).exists():
                    errors.append(f"link: {relative}: {target}")
                counts["local_links"] += 1
    expected = {"v1/cases.jsonl": 10, "v2/cases.jsonl": 66,
                "v2/foundations/cases.jsonl": 32, "v3/cases.jsonl": 49,
                "v4/expanded150/cases.jsonl": 150, "v5/effective48_r3/cases.json": 48}
    for name, number in expected.items():
        path = ROOT / "datasets" / name
        if not path.is_file():
            errors.append("missing dataset: " + name)
            continue
        raw = path.read_bytes()
        rows = json.loads(raw) if path.suffix == ".json" else [json.loads(x) for x in raw.splitlines() if x.strip()]
        if len(rows) != number:
            errors.append(f"count: {name}: {len(rows)} != {number}")
    source_map = json.loads((ROOT / "release/source_map.json").read_bytes())
    for record in source_map["records"]:
        path = ROOT / record["published"]
        if sha256(path.read_bytes()).hexdigest() != record["published_sha256"]:
            errors.append("published hash: " + record["published"])
    from blindchess_v2 import foundations, planning
    from blindchess_v3.run import DATA as data3
    from blindchess_v4.curriculum import DATA as data4
    from blindchess_v5.curriculum import DATA as data5
    from blindchess_v4.run import source_hashes
    for path in (foundations.DATA / "cases.jsonl", planning.SEED_PATH,
                 data3 / "cases.jsonl", data4 / "cases.jsonl", data5 / "cases.json"):
        if not path.is_file() or not path.is_relative_to(ROOT / "datasets"):
            errors.append("resource locator: " + str(path))
    if "blindchess_paths.py" not in source_hashes():
        errors.append("resource helper missing from experiment source fingerprints")
    manifest = ROOT / "release/manifest.json"
    if manifest.exists():
        frozen = json.loads(manifest.read_bytes())
        for name, expected_hash in frozen["sha256"].items():
            if not (ROOT / name).is_file() or sha256((ROOT / name).read_bytes()).hexdigest() != expected_hash:
                errors.append("release manifest: " + name)
        listed = set(frozen["sha256"])
        actual = {p.relative_to(ROOT).as_posix() for p in files()} - {"release/manifest.json"}
        if listed != actual:
            errors.append("release manifest file set mismatch")
    result = {"scope": "static_publication_check_no_models_no_episodes", "counts": dict(counts),
              "expected_corpus_counts": expected, "errors": errors,
              "model_generations": 0, "passed": not errors}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
