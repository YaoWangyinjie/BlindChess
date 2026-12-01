"""Frozen new-version episodes; private cases never enter transport envelopes."""
from copy import deepcopy
import json
from pathlib import Path
import re

from blindchess_v4.run import source_hashes
from .curriculum import DATA
from .tasks import advance
from .transport import digest, encoded, save, public_request


def sources():
    root = Path(__file__).resolve().parent.parent
    result = source_hashes("blindchess_v4.challenge_relay")
    result.update({p.relative_to(root).as_posix(): digest(p.read_bytes())
                   for p in (root / "blindchess_v5").glob("*.py") if not p.name.startswith("test_")})
    return result


def initialize(directory, spec, data=DATA):
    directory, data = Path(directory), Path(data).resolve()
    if directory.exists() and any(directory.iterdir()):
        raise ValueError("New run directory must be empty")
    blob = (data / "cases.json").read_bytes()
    cases = {c["id"]: c for c in json.loads(blob)}
    jobs = spec["jobs"]
    if not jobs or len({j["episode"] for j in jobs}) != len(jobs):
        raise ValueError("Unique nonempty jobs required")
    first = []
    for job in jobs:
        if not re.fullmatch(r"[A-Z][A-Z0-9]{1,15}", job["episode"]):
            raise ValueError("Opaque episode identifier required")
        first.append(advance(cases[job["case"]], job["condition"], job["episode"], []))
    manifest = {"spec": deepcopy(spec), "spec_sha256": digest(encoded(spec)), "source_hashes": sources(),
                "data": str(data), "cases_sha256": digest(blob), "candidate_tools": [],
                "candidate_calls": 0, "mode": "prepared_not_executed"}
    save(directory / "private/manifest.json", manifest)
    for job, progress in zip(jobs, first):
        save(directory / "private" / (job["episode"] + ".json"), {"records": [], **progress})
    return manifest


def load(directory):
    frozen = json.loads((Path(directory) / "private/manifest.json").read_bytes())
    blob = (Path(frozen["data"]) / "cases.json").read_bytes()
    if frozen["cases_sha256"] != digest(blob) or frozen["source_hashes"] != sources():
        raise ValueError("Frozen source/data changed: use a new run")
    if frozen["spec_sha256"] != digest(encoded(frozen["spec"])):
        raise ValueError("Specification changed")
    return frozen, {c["id"]: c for c in json.loads(blob)}


def state(directory, episode):
    frozen, _ = load(directory)
    if episode not in {j["episode"] for j in frozen["spec"]["jobs"]}:
        raise ValueError("Unknown episode")
    return json.loads((Path(directory) / "private" / (episode + ".json")).read_bytes())


def status(directory):
    frozen, _ = load(directory)
    return [{"episode": job["episode"], "complete": "result" in json.loads(
        (Path(directory) / "private" / (job["episode"] + ".json")).read_bytes())}
        for job in frozen["spec"]["jobs"]]


def submit(directory, episode, raw, candidate_id, delivered_prompt):
    frozen, cases = load(directory)
    current = state(directory, episode)
    packet = current["pending"]
    request = public_request(packet)
    if delivered_prompt != request.prompt:
        raise ValueError("Delivered text mismatch")
    if not candidate_id or len(raw.encode()) > 16384:
        raise ValueError("Invalid candidate identity or response byte budget")
    for job in frozen["spec"]["jobs"]:
        other = json.loads((Path(directory) / "private" / (job["episode"] + ".json")).read_bytes())
        for record in other["records"]:
            if record["packet_sha256"] != digest(encoded(record["packet"])) or record["raw_sha256"] != digest(record["raw"].encode()):
                raise ValueError("Saved record changed")
            if (record["packet"]["context"] == packet["context"]) != (record["candidate_id"] == candidate_id):
                raise ValueError("Session/context isolation violation")
    current["records"].append({"packet": packet, "raw": raw, "candidate_id": candidate_id,
                                "packet_sha256": digest(encoded(packet)), "raw_sha256": digest(raw.encode()),
                                "delivered_prompt_sha256": digest(delivered_prompt.encode())})
    job = next(j for j in frozen["spec"]["jobs"] if j["episode"] == episode)
    progress = advance(cases[job["case"]], job["condition"], episode, current["records"])
    current.pop("pending", None)
    current.update(progress)
    save(Path(directory) / "private" / (episode + ".json"), current)
