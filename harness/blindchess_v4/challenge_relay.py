"""Controller-only public transport for a frozen expanded150 external study.

Participants receive render(packet) only. The relay, specification, state files,
scores and source fingerprints stay in the controller workspace.
"""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

from blindchess_v3.sessions import ProtocolError
from . import curriculum, dialogue, orchestration, plans
from .relay import AwaitingSubmission, Replay, Responder, fingerprint, render
from .run import source_hashes


def sources():
    return source_hashes("blindchess_v4.challenge_relay")


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


class Group:
    def __init__(self, replay):
        self.replay = replay
        self.members = {}

    def open(self, role):
        if role not in self.members:
            self.members[role] = Responder(self.replay, "worker:" + role)
        return self.members[role]


def advance(case, condition, episode, records):
    replay = Replay(episode, records)
    actor, receiver = Responder(replay), Responder(replay, "receiver")
    try:
        if case["domain"] == "cooperation":
            result = orchestration.run_episode(case, actor, Group(replay), condition)
        else:
            engine = plans if case["domain"] == "planning" else dialogue
            result = engine.run_episode(case, actor, condition=condition, receiver=receiver)
    except AwaitingSubmission as waiting:
        return {"pending": waiting.request}
    except ProtocolError as exc:
        result = {**getattr(exc, "partial_result", {}), "status": "agent_protocol_error",
                  "error": exc.code, "message": str(exc), "passed": False}
    if replay.cursor != len(records):
        raise ValueError("Saved responses extend beyond episode termination")
    return {"result": result}


def _validate_spec(spec, lookup):
    jobs = spec.get("jobs")
    if not isinstance(jobs, list) or not jobs:
        raise ValueError("A nonempty jobs list is required")
    episodes = set()
    for job in jobs:
        if not {"episode", "case", "condition"} <= set(job):
            raise ValueError("Jobs require episode, case and condition")
        episode = job["episode"]
        if not re.fullmatch(r"[A-Z][A-Z0-9]{1,15}", episode) or episode in episodes:
            raise ValueError("Unique opaque alphanumeric episode IDs required")
        episodes.add(episode)
        if job["case"] not in lookup:
            raise ValueError("Unknown case")
        case = lookup[job["case"]]
        modes = orchestration.CONDITIONS if case["domain"] == "cooperation" else (
            plans.CONDITIONS if case["domain"] == "planning" else dialogue.CONDITIONS)
        if job["condition"] not in modes:
            raise ValueError("Incompatible condition")


def initialize(directory, spec):
    directory = Path(directory)
    manifest_path = directory / "private/manifest.json"
    if manifest_path.exists():
        raise ValueError("Run already exists")
    source = None
    if not isinstance(spec, dict):
        path = Path(spec).resolve()
        source = {"path": str(path), "sha256": sha256(path.read_bytes()).hexdigest()}
        spec = json.loads(path.read_text(encoding="utf-8-sig"))
    spec = deepcopy(spec)
    cases, corpus = curriculum.load()
    lookup = {c["id"]: c for c in cases}
    _validate_spec(spec, lookup)
    manifest = {
        "version": 4, "scope": "expanded150_clean_external_diagnostic", "spec": spec,
        "spec_sha256": fingerprint(spec), "spec_source": source, "jobs": spec["jobs"],
        "cases_sha256": corpus["sha256"], "source_hashes": sources(), "candidate_tools": [],
        "fresh_episode_contexts": True, "branch_isolation": "fresh_context_public_transcript_replay",
        "private_reasoning_snapshot": False, "candidate_generation_usage": "unavailable_from_collaboration_transport",
        "candidate_output_limit": "No provider token cap control; transport cap only",
        "max_responses_per_episode": 1024, "max_response_bytes": 16384,
        "tool_isolation": "instruction_only; no OS capability revocation",
        "tool_audit": "No independent participant tool trace exposed to controller",
        "delivery_audit": "Declared delivered text matched to render; actual collaboration messages require separate comparison",
        "feedback": "Scores withheld until the entire frozen batch finishes"}
    # Validate every first step before writing any frozen state.
    first = [(j, advance(lookup[j["case"]], j["condition"], j["episode"], [])) for j in spec["jobs"]]
    save(manifest_path, manifest)
    for job, progress in first:
        state = {"episode": job["episode"], "records": []}
        publish(directory, job["episode"], state, progress)
        if "pending" in progress:
            starter = directory / "participant_starters" / (job["episode"] + ".txt")
            starter.parent.mkdir(parents=True, exist_ok=True)
            starter.write_text(render(progress["pending"]), encoding="utf-8")
    return manifest


def load(directory):
    directory = Path(directory)
    frozen = json.loads((directory / "private/manifest.json").read_bytes())
    cases, corpus = curriculum.load()
    lookup = {c["id"]: c for c in cases}
    if frozen["source_hashes"] != sources() or frozen["cases_sha256"] != corpus["sha256"]:
        raise ValueError("Frozen source or dataset differs; use a new run")
    if fingerprint(frozen["spec"]) != frozen["spec_sha256"] or frozen["jobs"] != frozen["spec"]["jobs"]:
        raise ValueError("Frozen specification changed")
    original = frozen["spec_source"]
    if original and sha256(Path(original["path"]).read_bytes()).hexdigest() != original["sha256"]:
        raise ValueError("Original specification file changed")
    _validate_spec(frozen["spec"], lookup)
    return frozen, lookup


def state_path(directory, episode, frozen=None):
    if frozen is None:
        frozen, _ = load(directory)
    if episode not in {j["episode"] for j in frozen["jobs"]}:
        raise ValueError("Unknown episode")
    return Path(directory) / "private" / (episode + ".json")


def state(directory, episode):
    frozen, _ = load(directory)
    return json.loads(state_path(directory, episode, frozen).read_bytes())


def publish(directory, episode, record, progress):
    record.update(progress)
    if "result" in progress:
        record.pop("pending", None)
        status = {"episode": episode, "status": "complete", "responses": len(record["records"])}
    else:
        packet = progress["pending"]
        outbox = Path(directory) / "controller_outbox" / (episode + ".txt")
        outbox.parent.mkdir(parents=True, exist_ok=True)
        outbox.write_text(render(packet), encoding="utf-8")
        status = {k: packet[k] for k in ("episode", "request", "context", "fresh_context")}
        status["responses"] = len(record["records"])
    save(Path(directory) / "private" / (episode + ".json"), record)
    print(json.dumps(status))
    return status


def _verify_records(records):
    for record in records:
        if record["packet_sha256"] != fingerprint(record["packet"]) or record["raw_sha256"] != sha256(record["raw"].encode()).hexdigest():
            raise ValueError("Saved packet or response hash differs")
        prompt = render(record["packet"])
        if record["delivered_prompt"] != prompt or record["delivered_prompt_sha256"] != sha256(prompt.encode()).hexdigest():
            raise ValueError("Saved delivered prompt differs")


def submit(directory, episode, raw, candidate_id, delivered_prompt):
    directory = Path(directory)
    frozen, lookup = load(directory)
    current = json.loads(state_path(directory, episode, frozen).read_bytes())
    packet = current.get("pending")
    if packet is None:
        raise ValueError("No pending request")
    if not isinstance(raw, str) or not isinstance(candidate_id, str) or not candidate_id.strip():
        raise ValueError("Raw response and nonempty candidate_id must be strings")
    if delivered_prompt != render(packet):
        raise ValueError("Delivered prompt differs from the allowed public packet")
    if len(raw.encode("utf-8")) > frozen["max_response_bytes"]:
        raise ValueError("Transport response too large; preserve raw before adjudication")
    if len(current["records"]) >= frozen["max_responses_per_episode"]:
        raise ValueError("External response limit reached")
    for job in frozen["jobs"]:
        other = json.loads(state_path(directory, job["episode"], frozen).read_bytes())
        _verify_records(other["records"])
        for previous in other["records"]:
            if previous["candidate_id"] == candidate_id and previous["packet"]["context"] != packet["context"]:
                raise ValueError("Candidate instance reused across isolated contexts")
            if previous["packet"]["context"] == packet["context"] and previous["candidate_id"] != candidate_id:
                raise ValueError("Continuous context changed candidate without reset")
    record = {"candidate_id": candidate_id, "packet": packet, "raw": raw,
              "packet_sha256": fingerprint(packet), "raw_sha256": sha256(raw.encode()).hexdigest(),
              "delivered_prompt": delivered_prompt,
              "delivered_prompt_sha256": sha256(delivered_prompt.encode()).hexdigest()}
    current["records"].append(record)
    job = next(j for j in frozen["jobs"] if j["episode"] == episode)
    progress = advance(lookup[job["case"]], job["condition"], episode, current["records"])
    return publish(directory, episode, current, progress)


def status(directory):
    frozen, _ = load(directory)
    rows = []
    for job in frozen["jobs"]:
        current = json.loads(state_path(directory, job["episode"], frozen).read_bytes())
        row = {"episode": job["episode"], "responses": len(current["records"]), "complete": "result" in current}
        if "pending" in current:
            row.update({k: current["pending"][k] for k in ("request", "context", "fresh_context")})
        rows.append(row)
    return rows


def report(directory):
    directory = Path(directory)
    frozen, lookup = load(directory)
    rows = []
    for job in frozen["jobs"]:
        current = json.loads(state_path(directory, job["episode"], frozen).read_bytes())
        if "result" not in current:
            raise ValueError("Entire frozen batch must finish before scores are released")
        _verify_records(current["records"])
        replayed = advance(lookup[job["case"]], job["condition"], job["episode"], current["records"])
        if replayed != {"result": current["result"]}:
            raise ValueError("Saved result differs from deterministic replay")
        rows.append({**job, **current["result"], "external_responses": len(current["records"]),
                     "candidate_contexts": len({r["candidate_id"] for r in current["records"]})})
    save(directory / "private/results.json", rows)
    summary = {"episodes": len(rows), "strict_passed": sum(bool(r["passed"]) for r in rows),
               "external_responses": sum(r["external_responses"] for r in rows),
               "candidate_contexts": sum(r["candidate_contexts"] for r in rows),
               "budget_comparable_to_local_runs": False, "candidate_tools_audit": frozen["tool_audit"]}
    save(directory / "private/summary.json", summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "submit", "show", "status", "report"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--spec", type=Path)
    parser.add_argument("--episode")
    args = parser.parse_args()
    if args.action == "init":
        if not args.spec:
            parser.error("init requires --spec")
        initialize(args.out, args.spec)
    elif args.action == "submit":
        request = json.load(sys.stdin)
        submit(args.out, **request)
    elif args.action == "show":
        current = state(args.out, args.episode)
        print(render(current["pending"]) if "pending" in current else "Episode complete; scores withheld.")
    elif args.action == "status":
        print(json.dumps(status(args.out)))
    else:
        print(json.dumps(report(args.out)))


if __name__ == "__main__":
    main()
