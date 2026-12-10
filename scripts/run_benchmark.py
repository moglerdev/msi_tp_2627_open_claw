#!/usr/bin/env python3
"""Run the benchmarks listed in benchmarks/ci.toml, locally or in GitHub Actions.

    uv run --no-project scripts/run_benchmark.py --list           # check config, list all
    uv run --no-project scripts/run_benchmark.py <name>           # run one, exactly like CI
    uv run --no-project scripts/run_benchmark.py --matrix [name]  # CI only: job matrix

Each run writes into benchmarks/results/<name>/<timestamp>/:
    meta.json    what ran, on which commit, how long, passed/failed
    output.log   everything the command printed
    ...          whatever the benchmark itself writes into $RESULT_DIR, e.g.
    summary.md   (optional) shown on the GitHub run page
    metrics.json (optional) {"name": number, ...}, each number gets a chart on the status page

Standard library only, so it works before `uv sync`.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time
import tomllib
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "benchmarks" / "ci.toml"
RESULTS = ROOT / "benchmarks" / "results"
NAME_RX = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
BENCHMARK_KEYS = {"name", "command", "enabled", "timeout_minutes", "description", "dataset", "env"}
TOP_LEVEL_KEYS = {"env", "benchmark"}
EXIT_TIMEOUT = 124
METRICS_FILE = "metrics.json"
METRIC_NAME_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
MAX_METRICS = 50


class ConfigError(Exception):
    """benchmarks/ci.toml is malformed; the message says where and how to fix it."""


@dataclass
class Benchmark:
    name: str
    command: str
    enabled: bool = True
    timeout_minutes: int = 60
    description: str = ""
    dataset: str = ""
    env: dict[str, str] = field(default_factory=dict)


@dataclass
class Config:
    env: dict[str, str]
    benchmarks: list[Benchmark]

    def get(self, name: str) -> Benchmark:
        for b in self.benchmarks:
            if b.name == name:
                return b
        known = ", ".join(b.name for b in self.benchmarks) or "(none)"
        raise ConfigError(f"no benchmark named {name!r} in the config. Known: {known}")


@dataclass
class RunMeta:
    benchmark: str
    description: str
    dataset: str
    command: str
    status: str  # running | passed | failed | timeout
    exit_code: int | None
    started_at: str
    duration_s: float | None
    git_commit: str
    git_ref: str
    model: str
    runner: str
    run_url: str


# ------------------------------------------------------------------ config


def _env_table(value: object, where: str) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ConfigError(f'{where}: env must be a table, e.g. env = {{ KEY = "value" }}')
    out = {}
    for k, v in value.items():
        if not isinstance(v, str | int | float | bool):
            raise ConfigError(f"{where}: env value of {k} must be text or a number")
        out[str(k)] = str(v).lower() if isinstance(v, bool) else str(v)
    return out


def _benchmark(raw: object, index: int) -> Benchmark:
    where = f"[[benchmark]] #{index}"
    if not isinstance(raw, dict):
        raise ConfigError(f"{where}: not a table")
    unknown = set(raw) - BENCHMARK_KEYS
    if unknown:
        raise ConfigError(
            f"{where}: unknown field(s) {', '.join(sorted(unknown))}. "
            f"Allowed: {', '.join(sorted(BENCHMARK_KEYS))}"
        )
    name = raw.get("name")
    if not isinstance(name, str) or not NAME_RX.match(name):
        raise ConfigError(f"{where}: name must be lowercase letters, digits, - or _ (got {name!r})")
    where = f"benchmark {name!r}"
    command = raw.get("command")
    if not isinstance(command, str) or not command.strip():
        raise ConfigError(f"{where}: command is missing or empty")
    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ConfigError(f"{where}: enabled must be true or false (no quotes)")
    timeout = raw.get("timeout_minutes", 60)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
        raise ConfigError(f"{where}: timeout_minutes must be a whole number > 0")
    for key in ("description", "dataset"):
        if not isinstance(raw.get(key, ""), str):
            raise ConfigError(f"{where}: {key} must be text in quotes")
    return Benchmark(
        name=name,
        command=command.strip(),
        enabled=enabled,
        timeout_minutes=timeout,
        description=raw.get("description", ""),
        dataset=raw.get("dataset", ""),
        env=_env_table(raw.get("env", {}), where),
    )


def load_config(path: Path) -> Config:
    """Read and validate the benchmark config; raise ConfigError with a readable message."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise ConfigError(f"config file not found: {path}") from e
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path.name} is not valid TOML: {e}") from e
    unknown = set(data) - TOP_LEVEL_KEYS
    if unknown:
        raise ConfigError(
            f"unknown top-level entry {', '.join(sorted(unknown))}. "
            "Did you forget the double brackets in [[benchmark]]?"
        )
    raw_list = data.get("benchmark", [])
    if not isinstance(raw_list, list):
        raise ConfigError("use [[benchmark]] (double brackets) for each benchmark")
    benchmarks = [_benchmark(raw, i) for i, raw in enumerate(raw_list, start=1)]
    seen: set[str] = set()
    for b in benchmarks:
        if b.name in seen:
            raise ConfigError(f"benchmark name {b.name!r} is used twice")
        seen.add(b.name)
    return Config(env=_env_table(data.get("env", {}), "[env]"), benchmarks=benchmarks)


# ------------------------------------------------------------------ helpers


def _git(*args: str) -> str:
    try:
        out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True)
        return out.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def _github_output(key: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{key}={value}\n")


def _run_url() -> str:
    server, repo, run_id = (
        os.environ.get("GITHUB_SERVER_URL"),
        os.environ.get("GITHUB_REPOSITORY"),
        os.environ.get("GITHUB_RUN_ID"),
    )
    return f"{server}/{repo}/actions/runs/{run_id}" if server and repo and run_id else ""


def _build_env(cfg: Config, bench: Benchmark, result_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    for key, value in {**cfg.env, **bench.env}.items():
        if not env.get(key):  # already set and non-empty (secret, runner .env) wins
            env[key] = value
    env["RESULT_DIR"] = str(result_dir)
    env["BENCHMARK_NAME"] = bench.name
    env.setdefault("PYTHONUNBUFFERED", "1")  # live log output from Python benchmarks
    return env


def read_metrics(result_dir: Path) -> tuple[dict[str, float], str]:
    """Read the optional $RESULT_DIR/metrics.json ({"name": number, ...}).

    Returns the valid metrics and a human-readable problem ("" if none). Also used by
    scripts/build_report.py, so the run page and the status page agree.
    """
    path = result_dir / METRICS_FILE
    if not path.is_file():
        return {}, ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return {}, f"{METRICS_FILE} is not valid JSON: {e}"
    if not isinstance(data, dict):
        return {}, f'{METRICS_FILE} must be an object like {{"tokens_per_s": 22.7}}'
    metrics: dict[str, float] = {}
    bad: list[str] = []
    for key, value in data.items():
        is_number = isinstance(value, int | float) and not isinstance(value, bool)
        if METRIC_NAME_RX.match(str(key)) and is_number and math.isfinite(value):
            metrics[str(key)] = value
        else:
            bad.append(str(key)[:40])
    problems = []
    if bad:
        problems.append(
            f"ignored {', '.join(bad)} (names: letters, digits, _ . - ; values: plain numbers)"
        )
    if len(metrics) > MAX_METRICS:
        problems.append(f"only the first {MAX_METRICS} of {len(metrics)} metrics are kept")
        metrics = dict(list(metrics.items())[:MAX_METRICS])
    return metrics, "; ".join(problems)


def _write_meta(result_dir: Path, meta: RunMeta) -> None:
    text = json.dumps(asdict(meta), indent=2, ensure_ascii=False)
    (result_dir / "meta.json").write_text(text + "\n", encoding="utf-8")


def _write_summary(result_dir: Path, meta: RunMeta) -> None:
    icon = {"passed": "✅", "failed": "❌", "timeout": "⏱️"}.get(meta.status, "❔")
    detail = {"failed": f", exit code {meta.exit_code}"}
    lines = [
        f"## {icon} {meta.benchmark}: {meta.status} ({meta.duration_s:.1f} s"
        f"{detail.get(meta.status, '')})",
        "",
    ]
    if meta.description:
        lines += [meta.description, ""]
    lines += [
        "| | |",
        "|---|---|",
        f"| Commit | `{meta.git_commit[:10]}` |",
        f"| Model | `{meta.model or 'not set (LLM_MODEL)'}` |",
        f"| Runner | `{meta.runner}` |",
        f"| Result files | download `{meta.benchmark}` under *Artifacts* below |",
        "",
    ]
    metrics, problem = read_metrics(result_dir)
    if metrics:
        lines += ["| Metric | Value |", "|---|---|"]
        lines += [f"| `{k}` | {v:g} |" for k, v in metrics.items()]
        lines += [""]
    if problem:
        lines += [f"> ⚠️ {METRICS_FILE}: {problem}", ""]
    own = result_dir / "summary.md"
    if own.is_file():
        lines += [own.read_text(encoding="utf-8", errors="replace")]
    elif meta.status != "passed":
        lines += ["See the job log for the error output."]
    text = "\n".join(lines) + "\n"

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as f:
            f.write(text)


def _kill_group(proc: subprocess.Popen[str], grace_s: float = 10.0) -> None:
    """Stop the command and everything it started (it runs in its own process group)."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(timeout=grace_s)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


# ------------------------------------------------------------------ commands


def run_benchmark(cfg: Config, name: str) -> int:
    """Run one benchmark, write meta.json/output.log/summary; return its exit code."""
    bench = cfg.get(name)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    result_dir = RESULTS / bench.name / stamp
    result_dir.mkdir(parents=True, exist_ok=True)
    _github_output("result_dir", str(result_dir.relative_to(ROOT)))

    meta = RunMeta(
        benchmark=bench.name,
        description=bench.description,
        dataset=bench.dataset,
        command=bench.command,
        status="running",
        exit_code=None,
        started_at=datetime.now(UTC).isoformat(timespec="seconds"),
        duration_s=None,
        git_commit=os.environ.get("GITHUB_SHA") or _git("rev-parse", "HEAD"),
        git_ref=os.environ.get("GITHUB_REF_NAME") or _git("rev-parse", "--abbrev-ref", "HEAD"),
        model=os.environ.get("LLM_MODEL") or cfg.env.get("LLM_MODEL", ""),
        runner=os.environ.get("RUNNER_NAME", "local"),
        run_url=_run_url(),
    )
    _write_meta(result_dir, meta)
    print(f"==> {bench.name}  (timeout {bench.timeout_minutes} min)")
    print(f"==> results: {result_dir.relative_to(ROOT)}/")
    print(f"==> command:\n{bench.command}\n", flush=True)

    proc = subprocess.Popen(
        ["bash", "-eo", "pipefail", "-c", bench.command],
        cwd=ROOT,
        env=_build_env(cfg, bench, result_dir),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        start_new_session=True,
    )
    timed_out = threading.Event()

    def on_timeout() -> None:
        timed_out.set()
        _kill_group(proc)

    def on_signal(signum: int, _frame: object) -> None:  # job cancelled in GitHub / Ctrl+C
        _kill_group(proc, grace_s=5)
        sys.exit(128 + signum)

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    timer = threading.Timer(bench.timeout_minutes * 60, on_timeout)
    t0 = time.monotonic()
    timer.start()
    try:
        with open(result_dir / "output.log", "w", encoding="utf-8") as log:
            assert proc.stdout is not None
            for line in proc.stdout:
                sys.stdout.write(line)
                sys.stdout.flush()
                log.write(line)
        code = proc.wait()
    finally:
        timer.cancel()

    if timed_out.is_set():
        meta.status, code = "timeout", EXIT_TIMEOUT
    else:
        meta.status = "passed" if code == 0 else "failed"
    meta.exit_code = code
    meta.duration_s = round(time.monotonic() - t0, 1)
    _write_meta(result_dir, meta)
    _write_summary(result_dir, meta)
    _, problem = read_metrics(result_dir)
    if problem:
        prefix = "::warning title=metrics.json::" if os.environ.get("GITHUB_ACTIONS") else ""
        print(f"{prefix}{METRICS_FILE}: {problem}")
    print(f"\n==> {bench.name}: {meta.status} in {meta.duration_s} s (exit code {code})")
    return code


def print_matrix(cfg: Config, only: str) -> None:
    """CI: print the benchmark names to run as JSON and hand them to the workflow."""
    names = [cfg.get(only).name] if only else [b.name for b in cfg.benchmarks if b.enabled]
    if not names:
        raise ConfigError("no enabled benchmark in the config, nothing to run")
    value = json.dumps(names)
    print(value)
    _github_output("benchmarks", value)


def print_list(cfg: Config) -> None:
    print(f"{'NAME':<24} {'ENABLED':<8} {'TIMEOUT':<8} DESCRIPTION")
    for b in cfg.benchmarks:
        enabled = "yes" if b.enabled else "no"
        print(f"{b.name:<24} {enabled:<8} {b.timeout_minutes:>4} min {b.description}")
    if cfg.env:
        print("\n[env] " + ", ".join(f"{k}={v}" for k, v in cfg.env.items()))


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("name", nargs="?", help="benchmark to run (see --list)")
    ap.add_argument("--list", action="store_true", help="check the config and list benchmarks")
    ap.add_argument(
        "--matrix",
        nargs="?",
        const="",
        metavar="NAME",
        help="CI: JSON list of enabled benchmarks (or only NAME, even if disabled)",
    )
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help=argparse.SUPPRESS)
    args = ap.parse_args()

    try:
        cfg = load_config(args.config)
        if args.matrix is not None:
            print_matrix(cfg, args.matrix.strip())
            return 0
        if args.list or not args.name:
            print_list(cfg)
            return 0
        return run_benchmark(cfg, args.name)
    except ConfigError as e:
        # In GitHub Actions this becomes a red annotation on the run page.
        prefix = "::error title=benchmarks/ci.toml::" if os.environ.get("GITHUB_ACTIONS") else ""
        print(f"{prefix}config error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
