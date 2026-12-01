"""Preparation is offline. Model execution requires --execute and a frozen config."""
import argparse
import json
from pathlib import Path
import tempfile

from . import relay
from .codex_backend import StdioRPC, CodexBackend
from .transport import Delivery, pump


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("prepare", "run"))
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--spec", type=Path)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--max-steps", type=int, default=1)
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--relay-version", choices=("4", "5"), default="5")
    args = parser.parse_args()
    selected_relay = relay
    if args.relay_version == "4":
        from blindchess_v4 import challenge_relay
        selected_relay = challenge_relay
    if args.command == "prepare":
        if args.spec is None or args.execute:
            parser.error("prepare requires --spec and never accepts --execute")
        selected_relay.initialize(args.directory, json.loads(args.spec.read_bytes()))
        print("Prepared public requests; model calls: 0")
        return
    if not args.execute:
        parser.error("No inference by default. Explicit --execute required for a later authorized run.")
    frozen, _ = selected_relay.load(args.directory)
    config = frozen["spec"].get("backend", {})
    if not all(config.get(k) for k in ("model", "effort", "max_requests", "max_total_tokens")):
        parser.error("Freeze explicit model, effort, max_requests, max_total_tokens first; no model selected in this revision")
    if args.max_steps < 1:
        parser.error("max-steps must be positive")
    # A system temp folder has no project ancestor AGENTS.md or answer files.
    # This separates automatic context, not all filesystem permissions.
    with tempfile.TemporaryDirectory(prefix="blindchess-participant-") as clean:
        rpc = StdioRPC(args.codex, clean, args.directory / "transport/rpc.jsonl", timeout=config.get("timeout_seconds", 300))
        try:
            backend = CodexBackend(rpc, config["model"], config["effort"], clean)
            delivery = Delivery(args.directory / "transport/deliveries", backend, max_requests=config["max_requests"],
                                max_total_tokens=config["max_total_tokens"])
            result = pump(args.directory, delivery, selected_relay, args.max_steps)
            print(json.dumps(result))
        finally:
            rpc.close()


if __name__ == "__main__":
    main()
