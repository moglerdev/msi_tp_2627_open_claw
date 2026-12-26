#!/usr/bin/env python3
"""Run the benchmarks listed in benchmarks/ci.toml, locally or in GitHub Actions.

    uv run --no-project scripts/run_benchmark.py --list           # check config, list all
    uv run --no-project scripts/run_benchmark.py <name>           # run a suite or one job
    uv run --no-project scripts/run_benchmark.py --matrix [name]  # CI: suite/job matrix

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
import hashlib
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
VARIANT_ID_RX = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
BACKENDS = {"service", "gliner2", "gliner"}
RUNNERS = {"gpu", "hermes"}
BENCHMARK_KEYS = {
    "name",
    "command",
    "enabled",
    "timeout_minutes",
    "description",
    "dataset",
    "env",
    "backend",
    "runner",
    "variant",
}
VARIANT_KEYS = {"id", "model", "backend", "thresholds"}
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
    suite: str
    command: str
    enabled: bool = True
    timeout_minutes: int = 60
    description: str = ""
    dataset: str = ""
    env: dict[str, str] = field(default_factory=dict)
    model: str = ""
    backend: str = ""
    runner: str = "gpu"
    settings: dict[str, int | float] = field(default_factory=dict)


@dataclass
class Variant:
    id: str
    model: str
    backend: str
    thresholds: list[float]


@dataclass
class Config:
    env: dict[str, str]
    benchmarks: list[Benchmark]

    def get_all(self, name: str) -> list[Benchmark]:
        exact = [b for b in self.benchmarks if b.name == name]
        if exact:
            return exact
        suite = [b for b in self.benchmarks if b.suite == name]
        if suite:
            return suite
        known = ", ".join(b.name for b in self.benchmarks) or "(none)"
        raise ConfigError(f"no benchmark named {name!r} in the config. Known: {known}")


@dataclass
class RunMeta:
    benchmark: str
    suite: str
    description: str
    dataset: str
    cases_hash: str
    command: str
    status: str  # running | passed | failed | timeout
    exit_code: int | None
    started_at: str
    duration_s: float | None
    git_commit: str
    git_ref: str
    backend: str
    settings: dict[str, int | float]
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


def _benchmark(raw: object, index: int) -> Benchmark | list[Benchmark]:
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
    for key in ("description", "dataset", "backend"):
        if not isinstance(raw.get(key, ""), str):
            raise ConfigError(f"{where}: {key} must be text in quotes")
    runner = raw.get("runner", "gpu")
    if not isinstance(runner, str) or runner not in RUNNERS:
        raise ConfigError(f"{where}: runner must be one of {', '.join(sorted(RUNNERS))}")
    base = Benchmark(
        name=name,
        suite=name,
        command=command.strip(),
        enabled=enabled,
        timeout_minutes=timeout,
        description=raw.get("description", ""),
        dataset=raw.get("dataset", ""),
        env=_env_table(raw.get("env", {}), where),
        backend=raw.get("backend", "").strip(),
        runner=runner,
    )
    raw_variants = raw.get("variant", [])
    if not isinstance(raw_variants, list):
        raise ConfigError(f"{where}: use [[benchmark.variant]] blocks")
    if not raw_variants:
        return base

    variants: list[Variant] = []
    seen_ids: set[str] = set()
    for variant_index, item in enumerate(raw_variants, start=1):
        variant_where = f"{where}.variant #{variant_index}"
        if not isinstance(item, dict):
            raise ConfigError(f"{variant_where}: not a table")
        unknown_variant = set(item) - VARIANT_KEYS
        if unknown_variant:
            raise ConfigError(
                f"{variant_where}: unknown field(s) {', '.join(sorted(unknown_variant))}. "
                f"Allowed: {', '.join(sorted(VARIANT_KEYS))}"
            )
        variant_id = item.get("id")
        if not isinstance(variant_id, str) or not VARIANT_ID_RX.fullmatch(variant_id):
            raise ConfigError(f"{variant_where}: id must use lowercase letters, digits, - or _")
        if variant_id in seen_ids:
            raise ConfigError(f"{variant_where}: variant id {variant_id!r} is used twice")
        seen_ids.add(variant_id)
        model = item.get("model")
        if not isinstance(model, str) or not model.strip():
            raise ConfigError(f"{variant_where}: model must be non-empty text")
        backend = item.get("backend")
        if not isinstance(backend, str) or backend not in BACKENDS:
            raise ConfigError(
                f"{variant_where}: backend must be one of {', '.join(sorted(BACKENDS))}"
            )
        thresholds = item.get("thresholds")
        if not isinstance(thresholds, list) or not thresholds:
            raise ConfigError(f"{variant_where}: thresholds must be a non-empty array")
        parsed_thresholds: list[float] = []
        for threshold in thresholds:
            if (
                not isinstance(threshold, int | float)
                or isinstance(threshold, bool)
                or not math.isfinite(threshold)
                or not 0 <= threshold <= 1
            ):
                raise ConfigError(f"{variant_where}: thresholds must be numbers from 0 to 1")
            value = float(threshold)
            if value in parsed_thresholds:
                raise ConfigError(f"{variant_where}: threshold {value:g} is repeated")
            parsed_thresholds.append(value)
        variants.append(Variant(variant_id, model.strip(), backend, parsed_thresholds))

    jobs = []
    for variant in variants:
        for threshold in variant.thresholds:
            threshold_name = f"t{threshold:g}".replace(".", "_")
            jobs.append(
                Benchmark(
                    name=f"{name}--{variant.id}--{threshold_name}",
                    suite=name,
                    command=base.command,
                    enabled=base.enabled,
                    timeout_minutes=base.timeout_minutes,
                    description=base.description,
                    dataset=base.dataset,
                    env={
                        **base.env,
                        "PII_MODEL": variant.model,
                        "PII_BACKEND": variant.backend,
                        "PSEUDO_THRESHOLD": str(threshold),
                    },
                    model=variant.model,
                    backend=variant.backend,
                    runner=base.runner,
                    settings={"threshold": threshold},
                )
            )
    return jobs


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
    benchmarks: list[Benchmark] = []
    for i, raw in enumerate(raw_list, start=1):
        parsed = _benchmark(raw, i)
        benchmarks.extend(parsed if isinstance(parsed, list) else [parsed])
    seen: set[str] = set()
    for b in benchmarks:
        if b.name in seen:
            raise ConfigError(f"benchmark name {b.name!r} is used twice")
        seen.add(b.name)
    suite_names = {b.suite for b in benchmarks}
    for suite in suite_names:
        if suite in seen and any(b.name != suite and b.suite == suite for b in benchmarks):
            raise ConfigError(f"suite name {suite!r} conflicts with a generated benchmark job name")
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
    if bench.backend and "threshold" in bench.settings:
        env["PII_MODEL"] = bench.model
        env["PII_BACKEND"] = bench.backend
        env["PSEUDO_THRESHOLD"] = str(bench.settings["threshold"])
    env["RESULT_DIR"] = str(result_dir)
    env["BENCHMARK_NAME"] = bench.name
    env.setdefault("PYTHONUNBUFFERED", "1")  # live log output from Python benchmarks
    return env


def _cases_hash(dataset: str) -> str:
    """Hash a dataset file or directory deterministically, without following symlinks."""
    if not dataset:
        return ""
    path = (ROOT / dataset).resolve()
    if not path.is_relative_to(ROOT):
        return ""
    files = (
        [path]
        if path.is_file()
        else (
            sorted(item for item in path.rglob("*") if item.is_file() and not item.is_symlink())
            if path.is_dir()
            else []
        )
    )
    if not files:
        return ""
    digest = hashlib.sha256()
    for file in files:
        relative = file.relative_to(path) if path.is_dir() else Path(file.name)
        digest.update(relative.as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(file.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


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


def _merge_meta_extra(result_dir: Path, meta: RunMeta) -> None:
    """Merge only model and settings from an optional meta_extra.json."""
    path = result_dir / "meta_extra.json"
    if not path.is_file():
        return
    try:
        extra = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(extra, dict):
        return
    model = extra.get("model")
    if isinstance(model, str) and model.strip():
        meta.model = model.strip()
    settings = extra.get("settings")
    if isinstance(settings, dict):
        merged = dict(meta.settings)
        for key, value in settings.items():
            if (
                isinstance(key, str)
                and isinstance(value, int | float)
                and not isinstance(value, bool)
            ):
                merged[key] = value
        meta.settings = merged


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
    """Run a benchmark job or every job in a suite and return the first failure code."""
    jobs = cfg.get_all(name)
    codes = [_run_one_benchmark(cfg, bench) for bench in jobs]
    return next((code for code in codes if code != 0), 0)


def _run_one_benchmark(cfg: Config, bench: Benchmark) -> int:
    """Run one job, write meta.json/output.log/summary; return its exit code."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    result_dir = RESULTS / bench.name / stamp
    result_dir.mkdir(parents=True, exist_ok=True)
    _github_output("result_dir", str(result_dir.relative_to(ROOT)))

    meta = RunMeta(
        benchmark=bench.name,
        suite=bench.suite,
        description=bench.description,
        dataset=bench.dataset,
        cases_hash=_cases_hash(bench.dataset),
        command=bench.command,
        status="running",
        exit_code=None,
        started_at=datetime.now(UTC).isoformat(timespec="seconds"),
        duration_s=None,
        git_commit=os.environ.get("GITHUB_SHA") or _git("rev-parse", "HEAD"),
        git_ref=os.environ.get("GITHUB_REF_NAME") or _git("rev-parse", "--abbrev-ref", "HEAD"),
        backend=bench.backend,
        settings=bench.settings,
        model=bench.model or os.environ.get("LLM_MODEL") or cfg.env.get("LLM_MODEL", ""),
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
    _merge_meta_extra(result_dir, meta)
    _write_meta(result_dir, meta)
    _write_summary(result_dir, meta)
    _, problem = read_metrics(result_dir)
    if problem:
        prefix = "::warning title=metrics.json::" if os.environ.get("GITHUB_ACTIONS") else ""
        print(f"{prefix}{METRICS_FILE}: {problem}")
    print(f"\n==> {bench.name}: {meta.status} in {meta.duration_s} s (exit code {code})")
    return code


def print_matrix(cfg: Config, only: str) -> None:
    """CI: print the benchmark jobs with their runner as JSON and hand them to the workflow."""
    jobs = cfg.get_all(only) if only else [b for b in cfg.benchmarks if b.enabled]
    if not jobs:
        raise ConfigError("no enabled benchmark in the config, nothing to run")
    entries = [{"name": b.name, "runner": b.runner} for b in jobs]
    names = [b.name for b in jobs]
    value = json.dumps(entries)
    print(value)
    _github_output("benchmarks", value)
    _github_output("expected", json.dumps(names))
    _github_output("gpu", json.dumps([e for e in entries if e["runner"] == "gpu"]))
    _github_output("hermes", json.dumps([e for e in entries if e["runner"] == "hermes"]))


def print_list(cfg: Config) -> None:
    print(f"{'NAME':<58} {'ENABLED':<8} {'RUNNER':<8} {'TIMEOUT':<8} DESCRIPTION")
    for b in cfg.benchmarks:
        enabled = "yes" if b.enabled else "no"
        details = f"{b.backend} · {b.model} · {b.settings}" if b.backend else ""
        print(
            f"{b.name:<58} {enabled:<8} {b.runner:<8} {b.timeout_minutes:>4} min "
            f"{b.description} {details}"
        )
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
        help="CI: JSON list of enabled benchmark jobs with runner (or only NAME)",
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
