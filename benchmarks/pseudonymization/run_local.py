#!/usr/bin/env python3
"""Start the configured PII detector, run its benchmark, and always stop the server."""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
MODEL_SERVER = HERE / "pii-local.py"
_ACTIVE_SERVER: subprocess.Popen[bytes] | None = None


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_server(proc: subprocess.Popen[bytes], port: int, timeout: int) -> bool:
    deadline = time.monotonic() + timeout
    url = f"http://127.0.0.1:{port}/health"
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                return 200 <= response.status < 300
        except (OSError, urllib.error.URLError):
            time.sleep(1)
    return False


def _stop_server(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
    except ProcessLookupError:
        pass


def _handle_signal(signum: int, _frame: object) -> None:
    if _ACTIVE_SERVER is not None:
        _stop_server(_ACTIVE_SERVER)
    raise SystemExit(128 + signum)


def main() -> int:
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)
    backend = os.environ.get("PII_BACKEND", "")
    model = os.environ.get("PII_MODEL", "")
    threshold = os.environ.get("PSEUDO_THRESHOLD", "")
    result_dir = Path(os.environ["RESULT_DIR"])
    if backend not in {"service", "gliner2", "gliner"}:
        raise SystemExit(f"Unsupported PII_BACKEND: {backend!r}")
    if not model or not threshold:
        raise SystemExit("PII_MODEL and PSEUDO_THRESHOLD must be set by the benchmark variant")

    server: subprocess.Popen[bytes] | None = None
    global _ACTIVE_SERVER
    if backend == "service":
        pii_url = "http://127.0.0.1:9111"
    else:
        port = _free_port()
        pii_url = f"http://127.0.0.1:{port}"
        command = [
            "uv",
            "run",
            "--project",
            str(HERE),
            str(MODEL_SERVER),
            "--backend",
            backend,
            "--model",
            model,
            "--port",
            str(port),
        ]
        server = subprocess.Popen(
            command,
            cwd=ROOT,
            start_new_session=os.name != "nt",
        )
        _ACTIVE_SERVER = server
        print(f"Starting local {backend} detector for {model} on a free local port.", flush=True)
        if not _wait_for_server(server, port, timeout=90 * 60):
            _stop_server(server)
            raise SystemExit(
                f"PII model server failed to become healthy for backend={backend!r}, "
                f"model={model!r}; inspect the model download or startup output above."
            )

    try:
        benchmark = subprocess.run(
            [
                "uv",
                "run",
                "--no-project",
                str(HERE / "bench.py"),
                "--local",
                "--pii-url",
                pii_url,
                "--md",
                str(result_dir / "summary.md"),
                "--json",
                str(result_dir / "result.json"),
            ],
            cwd=ROOT,
            check=False,
        )
        if benchmark.returncode != 0:
            return benchmark.returncode
        metrics = subprocess.run(
            [
                "uv",
                "run",
                "--no-project",
                str(HERE / "metrics.py"),
                str(result_dir / "result.json"),
                str(result_dir / "metrics.json"),
            ],
            cwd=ROOT,
            check=False,
        )
        return metrics.returncode
    finally:
        if server is not None:
            _stop_server(server)
            _ACTIVE_SERVER = None


if __name__ == "__main__":
    sys.exit(main())
