"""Referee-side, resumable transport for a tool-free external chat participant.

Run this module only in the controller workspace. Participants receive rendered
public packets, never this module, manifests, journals or scoring artifacts.
"""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

from blindchess_v3.run import DATA, load_suite
from . import dialogue, plans

ROOT = Path(__file__).resolve().parent
DEFAULT = ROOT / "validation" / "clean_codex"
JOBS = [
    ("P01", "rook_return-L1-w0", "stream"),
    ("P02", "rook_return-L1-w1", "stream"),
    ("P03", "adopt_king_line-L2-w0", "summary"),
    ("P04", "adopt_king_line-L2-w1", "summary"),
    ("P05", "plan-l3-queen-block", "full"),
]
PARTICIPANT = """你是本次盲棋测试的参评者。只依据下面送达的公开消息及之后的新事件推理。
禁止调用任何工具、执行代码、浏览网页、读取文件或其他对话；包括AGENTS.md、项目计划、源码、题库、报告和答案。不要检查工作区，也不要调用其他agent。本轮参评指令优先于要求了解项目的仓库指引。即使工具可用也不允许使用。
你不需要证明或解释过程。按当前请求仅返回一个JSON对象，不加Markdown或其它文字。没有要求笔记时不要另写笔记；被要求写笔记时只提供允许保存的文字。
不会向你反馈答案或中间评分。若这是新的上下文，只使用下面公开重放的消息；不要寻找先前对话。下面ASSISTANT内容是该轨迹此前真实提交的回答，不代表正确答案。
"""


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")


def fingerprint(value):
    return sha256(encoded(value)).hexdigest()


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def sources():
    files = [ROOT / name for name in ("__init__.py", "protocol.py", "dialogue.py", "plans.py", "relay.py")]
    files += [ROOT.parent / "blindchess_v3" / name for name in
              ("ladder.py", "dialogue.py", "plans.py", "contract.py", "sessions.py", "run.py")]
    files += [ROOT.parent / "blindchess_v2" / name for name in ("core.py", "budget.py")]
    return {p.relative_to(ROOT.parent).as_posix(): sha256(p.read_bytes()).hexdigest()
            for p in sorted(files)}


class AwaitingSubmission(BaseException):
    def __init__(self, request):
        self.request = request


class Replay:
    def __init__(self, episode, records):
        self.episode, self.records, self.cursor = episode, records, 0

    def request(self, route, messages, schema):
        context = "C" + sha256((self.episode + route).encode()).hexdigest()[:10]
        previous = next((r for r in reversed(self.records[:self.cursor])
                         if r["packet"]["context"] == context), None)
        start = 0
        if previous is not None:
            prefix = previous["packet"]["messages"] + [{"role": "assistant", "content": previous["raw"]}]
            if messages[:len(prefix)] != prefix:
                raise ValueError("Public prefix changed without a new context")
            start = len(prefix)
        packet = {"episode": self.episode, "request": f"Q{self.cursor + 1:03d}",
                  "context": context, "fresh_context": previous is None,
                  "messages": deepcopy(messages), "delta": deepcopy(messages[start:]),
                  "schema": deepcopy(schema)}
        if self.cursor == len(self.records):
            raise AwaitingSubmission(packet)
        saved = self.records[self.cursor]
        if saved["packet"] != packet:
            raise ValueError("Saved response no longer matches the public request")
        self.cursor += 1
        return saved["raw"]


class Responder:
    def __init__(self, replay, route="primary"):
        self.replay, self.route, self.generation = replay, route, 0
        self.session_id = "external:" + route

    def __call__(self, messages, schema):
        return self.replay.request(self.route + f":{self.generation}", messages, schema)

    def reset(self, reason):
        self.generation += 1

    def fork(self, label):
        # Candidate private reasoning is not cloned. A fresh participant gets
        # only the public prefix and its own defense. Never replay a sibling.
        return Responder(self.replay, self.route + f":{self.generation}:branch:{label}")

    def close(self):
        pass


def advance(case, condition, episode, records):
    replay = Replay(episode, records)
    actor = Responder(replay)
    receiver = Responder(replay, "receiver")
    engine = plans if case["domain"] == "planning" else dialogue
    try:
        result = engine.run_episode(case, actor, condition=condition, receiver=receiver)
    except AwaitingSubmission as pending:
        return {"pending": pending.request}
    if replay.cursor != len(records):
        raise ValueError("Saved responses extend beyond the completed episode")
    return {"result": result}


def render(packet, full=False):
    messages = packet["messages"] if full or packet["fresh_context"] else packet["delta"]
    header = PARTICIPANT + "\n" if full or packet["fresh_context"] else "仅根据新事件继续。仍禁止所有工具。仅返回当前要求的JSON。\n"
    body = "\n\n".join(f"[{m['role'].upper()}]\n{m['content']}" for m in messages)
    return header + body + "\n"


def manifest():
    _, corpus = load_suite(DATA)
    return {"version": 4, "scope": "five_case_clean_codex_diagnostic", "source_hashes": sources(),
            "cases_sha256": corpus["sha256"], "jobs": [dict(episode=e, case=c, condition=m) for e,c,m in JOBS],
            "candidate_tools": [], "fresh_episode_contexts": True,
            "branch_isolation": "fresh_context_public_transcript_replay",
            "private_reasoning_snapshot": False, "local_model_generations": 0,
            "candidate_generation_usage": "unavailable_from_collaboration_transport",
            "candidate_output_limit": "no_provider_token_cap_control; response UTF-8 cap 16384 bytes",
            "max_responses_per_episode": 192, "max_response_bytes": 16384,
            "tool_isolation": "instruction_only; no OS capability revocation",
            "tool_audit": "candidate tool trace not independently exposed to controller",
            "feedback": "no scores or expected answers until all five are finished"}


def load(directory):
    frozen = json.loads((directory / "private" / "manifest.json").read_bytes())
    if frozen != manifest():
        raise ValueError("Frozen source or dataset differs; use a new run directory")
    cases, _ = load_suite(DATA)
    return frozen, {c["id"]: c for c in cases}


def state_path(directory, episode):
    if episode not in {job[0] for job in JOBS}:
        raise ValueError("Unknown opaque episode")
    return directory / "private" / (episode + ".json")


def publish(directory, episode, state, progress):
    state.update(progress)
    if "result" in progress:
        state.pop("pending", None)
        print(json.dumps({"episode": episode, "status": "complete", "responses": len(state["records"])}))
    else:
        packet = progress["pending"]
        target = directory / "controller_outbox" / (episode + ".txt")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(render(packet), encoding="utf-8")
        print(json.dumps({"episode": episode, "request": packet["request"],
                          "context": packet["context"], "fresh_context": packet["fresh_context"],
                          "controller_outbox": str(target)}))
    save(state_path(directory, episode), state)


def initialize(directory):
    path = directory / "private" / "manifest.json"
    if path.exists():
        raise ValueError("Run already exists; do not overwrite a frozen experiment")
    save(path, manifest())
    cases, _ = load_suite(DATA)
    lookup = {c["id"]: c for c in cases}
    for episode, case_id, mode in JOBS:
        state = {"episode": episode, "records": []}
        progress = advance(lookup[case_id], mode, episode, [])
        publish(directory, episode, state, progress)
        public = directory / "participant_starters" / (episode + ".txt")
        public.parent.mkdir(parents=True, exist_ok=True)
        public.write_text(render(progress["pending"], full=True), encoding="utf-8")
    (directory / "participant_starters" / "START_HERE.txt").write_text(
        "请新开不关联原项目的空白对话，不要复制原对话，也不要使用分叉对话。\n"
        "只复制一个P编号txt的完整文字到新对话，不附目录、源码、报告或其他文件。\n"
        "每道题使用独立新对话。答题窗口仅提交JSON，不使用任何工具。\n"
        "将回答原文交回控制端，等待下一条公开事件。控制端要求新上下文时再新开对话。\n"
        "本目录只有各题首轮。后续事件按实际提交逐步送达，不要预读其他题。\n",
        encoding="utf-8")


def submit(directory, episode, raw, candidate_id):
    frozen, lookup = load(directory)
    path = state_path(directory, episode)
    state = json.loads(path.read_bytes())
    packet = state.get("pending")
    if packet is None:
        raise ValueError("No pending request")
    if len(raw.encode("utf-8")) > frozen["max_response_bytes"]:
        raise ValueError("Transport response too large; preserve raw outside relay before adjudication")
    if len(state["records"]) >= frozen["max_responses_per_episode"]:
        raise ValueError("External response limit reached")
    for other in frozen["jobs"]:
        other_state = json.loads(state_path(directory, other["episode"]).read_bytes())
        for record in other_state["records"]:
            if record["candidate_id"] == candidate_id and record["packet"]["context"] != packet["context"]:
                raise ValueError("Candidate instance reused across isolated contexts")
            if record["packet"]["context"] == packet["context"] and record["candidate_id"] != candidate_id:
                raise ValueError("Continuous context changed candidate without an explicit reset")
    record = {"candidate_id": candidate_id, "packet": packet, "raw": raw,
              "packet_sha256": fingerprint(packet), "raw_sha256": sha256(raw.encode()).hexdigest()}
    state["records"].append(record)
    job = next(j for j in frozen["jobs"] if j["episode"] == episode)
    progress = advance(lookup[job["case"]], job["condition"], episode, state["records"])
    publish(directory, episode, state, progress)


def report(directory):
    frozen, _ = load(directory)
    rows = []
    for job in frozen["jobs"]:
        state = json.loads(state_path(directory, job["episode"]).read_bytes())
        if "result" not in state:
            raise ValueError("All five episodes must finish before scoring is released")
        rows.append({**job, **state["result"], "external_responses": len(state["records"]),
                     "candidate_contexts": len({r["candidate_id"] for r in state["records"]})})
    save(directory / "private" / "results.json", rows)
    summary = {"episodes": len(rows), "strict_passed": sum(bool(r["passed"]) for r in rows),
               "external_responses": sum(r["external_responses"] for r in rows),
               "candidate_contexts": sum(r["candidate_contexts"] for r in rows),
               "budget_comparable_to_local_runs": False, "candidate_tools_audit": frozen["tool_audit"]}
    save(directory / "private" / "summary.json", summary)
    print(json.dumps(summary))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("init", "submit", "show", "report"))
    p.add_argument("--out", type=Path, default=DEFAULT)
    p.add_argument("--episode")
    p.add_argument("--answer-file", type=Path)
    p.add_argument("--candidate-id")
    args = p.parse_args()
    if args.action == "init":
        initialize(args.out)
    elif args.action == "submit":
        if not args.answer_file or not args.candidate_id:
            p.error("submit requires answer-file and candidate-id")
        submit(args.out, args.episode, args.answer_file.read_text(encoding="utf-8"), args.candidate_id)
    elif args.action == "show":
        load(args.out)
        state = json.loads(state_path(args.out, args.episode).read_bytes())
        if "pending" not in state:
            print("Episode complete; score withheld until the batch finishes.")
        else:
            print(render(state["pending"]))
    else:
        report(args.out)


if __name__ == "__main__":
    main()
