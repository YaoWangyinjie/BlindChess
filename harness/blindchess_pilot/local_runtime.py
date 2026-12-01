"""Optional loopback-only reference setup used for the small real-model run."""
from contextlib import contextmanager
from pathlib import Path
import os
import socket
import subprocess
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener


def context_allocation(slots, context_per_slot=None):
    """Return (total KV context, per-slot context); keep v1 defaults explicit."""
    if type(slots) is not int or slots < 1:
        raise ValueError("slots must be a positive integer")
    if context_per_slot is not None and (type(context_per_slot) is not int or context_per_slot < 1):
        raise ValueError("context_per_slot must be a positive integer")
    per_slot = context_per_slot if context_per_slot is not None else (4096 if slots > 1 else 8192)
    return per_slot * slots, per_slot


@contextmanager
def local_endpoint(weights_name=None, gpu=False, slots=1, device=None, context_per_slot=None):
    total_context, _ = context_allocation(slots, context_per_slot)
    directory = Path(__file__).resolve().parent / ".local-model"
    weights = directory / (weights_name or "qwen2.5-0.5b-instruct-q4_k_m.gguf")
    server = (directory / "vulkan" if gpu else directory) / ("llama-server.exe" if os.name == "nt" else "llama-server")
    if not server.is_file() or not weights.is_file():
        raise RuntimeError("See README for local runtime files or pass --base-url and --model.")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    root = f"http://127.0.0.1:{port}"
    alias = weights.stem if weights_name else "qwen2.5-0.5b-q4"
    with (directory / f"server-{port}.log").open("w") as log:
        server_process = subprocess.Popen(
            [str(server), "-m", str(weights), "--host","127.0.0.1","--port",str(port),"--alias",alias,
             "--offline","--no-webui","--parallel",str(slots),"-t","4","-c",str(total_context),
             *(["--no-context-shift", "--no-kv-unified"] if context_per_slot is not None else []),
             "-ngl","99" if gpu else "0","--seed","42", *(["--device", device] if device else [])],
            stdout=log, stderr=subprocess.STDOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            opener = build_opener(ProxyHandler({}))
            for _ in range(120):
                if server_process.poll() is not None:
                    raise RuntimeError(f"Local server exited. Inspect {log.name}")
                try:
                    with opener.open(root + "/health", timeout=1):
                        break
                except (URLError, TimeoutError):
                    time.sleep(.5)
            else:
                raise RuntimeError(f"Local server startup timed out. Inspect {log.name}")
            yield root + "/v1", alias
        finally:
            if server_process.poll() is None:
                server_process.terminate()
                server_process.wait(timeout=15)
