"""Controller helper. Stdin is a JSON object containing the verbatim raw response.

Use only after forwarding the current rendered prompt exactly. The delivery
record remains a controller declaration, not an independent transport audit.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

from blindchess_v4 import challenge_relay as relay


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("episode")
    parser.add_argument("candidate_id")
    parser.add_argument("--out", type=Path, default=Path("blindchess_v4/validation/hard_codex_20261130"))
    args = parser.parse_args()
    payload = json.load(sys.stdin)
    current = relay.state(args.out, args.episode)
    packet = current["pending"]
    delivered = relay.render(packet)
    # Preserve the unmodified response before any replay can fail.
    receipt = args.out / "receipts" / args.episode / (packet["request"] + ".json")
    receipt.parent.mkdir(parents=True, exist_ok=True)
    with receipt.open("x", encoding="utf-8") as stream:
        json.dump({"received_utc": datetime.now(timezone.utc).isoformat(), "episode": args.episode,
                   "candidate_id": args.candidate_id, "raw": payload["raw"],
                   "delivered_prompt": delivered}, stream, ensure_ascii=False, indent=2)
    relay.submit(args.out, args.episode, payload["raw"], args.candidate_id, delivered)
    after = relay.state(args.out, args.episode)
    if "pending" in after:
        print(relay.render(after["pending"]))


if __name__ == "__main__":
    main()
