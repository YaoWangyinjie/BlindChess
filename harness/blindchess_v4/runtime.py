"""Explicit model selection for audited, text-only llama.cpp inference."""
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

from blindchess_pilot.local_runtime import local_endpoint
from blindchess_v3.calibrate import WEIGHTS
from blindchess_v3.contract import SchemaEndpoint


def add_arguments(parser):
    parser.add_argument("--model", help="Served model ID, or a legacy local model key.")
    parser.add_argument("--weights", type=Path, help="Explicit local GGUF path.")
    parser.add_argument("--base-url", help="Existing loopback llama.cpp /v1 endpoint.")
    parser.add_argument("--model-revision", help="Provider revision or weights fingerprint for an existing server.")
    parser.add_argument("--device", default="Vulkan1")


def specification(args):
    base = getattr(args, "base_url", None)
    weights = getattr(args, "weights", None)
    model = getattr(args, "model", None)
    if base:
        if weights or not model:
            raise ValueError("--base-url requires --model and excludes --weights")
        SchemaEndpoint(base, model)  # Validate the existing loopback restriction.
        return {"kind": "existing_llama_server", "base_url": base, "model": model,
                "model_revision": getattr(args, "model_revision", None), "server_seed": None}
    if weights:
        if model:
            raise ValueError("Use --weights alone for a local GGUF")
        path = Path(weights).resolve(strict=True)
        if not path.is_file():
            raise ValueError("Weights must be a file")
        digest = sha256()
        with path.open("rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(block)
        return {"kind": "local_gguf", "weights": str(path), "weights_sha256": digest.hexdigest(), "server_seed": 42}
    if model in WEIGHTS:
        return {"kind": "legacy_local", "weights": WEIGHTS[model], "model": model, "server_seed": 42}
    raise ValueError("Select a model explicitly using --weights or --base-url with --model")


@contextmanager
def connect(spec, budget, device="Vulkan1"):
    if spec["kind"] == "existing_llama_server":
        yield spec["base_url"], spec["model"]
    else:
        with local_endpoint(spec["weights"], True, 1, device, budget.context_tokens) as address:
            yield address
