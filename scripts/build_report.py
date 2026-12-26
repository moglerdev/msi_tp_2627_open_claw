#!/usr/bin/env python3
"""Build the benchmark status page (GitHub Pages) from the results of one CI run.

    uv run --no-project scripts/build_report.py \\
        --artifacts artifacts/ --site site/ --expected '["llm-smoke", "pseudonymization"]'

  --artifacts  one subfolder per benchmark (the downloaded CI artifacts), each with
               meta.json and optionally metrics.json (see scripts/run_benchmark.py)
  --site       the checked-out gh-pages branch, may be empty or missing. Its
               history.json gets this run added; index.html is rebuilt from the
               template benchmarks/report/index.html.
  --expected   JSON list of the benchmarks that should have run. One without results
               is recorded as "error" (its job failed before the benchmark started).

Everything written here is public. The failed-case section contains the benchmark's
recorded input, output and leaked values. Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

from run_benchmark import (
    DEFAULT_CONFIG,
    NAME_RX,
    ROOT,
    ConfigError,
    _cases_hash,
    load_config,
    read_metrics,
)

TEMPLATE = ROOT / "benchmarks" / "report" / "index.html"
PLACEHOLDER = "/*@HISTORY@*/null"
STATUSES = {"passed", "failed", "timeout"}
MAX_RUNS = 500  # older runs are dropped from history.json
PII_MODEL = "fastino/gliner2-privacy-filter-PII-multi"
LEGACY_PII_RUN = re.compile(r"^pseudonymization-threshold-(03|05|08)$")
PROMPT_INJECTION_SUITE = "prompt-injection"


def _load_history(site: Path) -> dict:
    path = site / "history.json"
    if not path.is_file():
        return {"version": 1, "runs": []}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("runs"), list):
        sys.exit(f"{path} is not a history file; fix or delete it in the gh-pages branch")
    return _migrate_history(data, site)


def _settings(value: object) -> dict:
    return dict(value) if isinstance(value, dict) else {}


def _config_key(suite: str, backend: str, model: str, settings: dict) -> str:
    identity = [suite, backend, model, settings]
    canonical = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _run_folder_id(run: dict) -> str:
    run_id = str(run.get("run_id") or "local")
    if re.fullmatch(r"[A-Za-z0-9_-]+", run_id):
        return run_id
    return hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:32]


def _write_details(site: Path, run: dict, job: str, failed_cases: list[dict]) -> str:
    if not NAME_RX.fullmatch(job):
        raise ValueError(f"invalid benchmark job name for details path: {job!r}")
    folder = _run_folder_id(run)
    path = site / "details" / folder / f"{job}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"failed_cases": failed_cases}, indent=1, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return path.relative_to(site).as_posix()


def _migrate_history(history: dict, site: Path) -> dict:
    """Idempotently normalize legacy entries and externalize embedded failed cases."""
    for run in history["runs"]:
        benchmarks = run.get("benchmarks")
        if not isinstance(benchmarks, dict):
            continue
        migrated: dict[str, dict] = {}
        for old_name, original in benchmarks.items():
            if not isinstance(original, dict):
                migrated[old_name] = original
                continue
            benchmark = dict(original)
            legacy = LEGACY_PII_RUN.fullmatch(old_name)
            if legacy:
                threshold = int(legacy.group(1)) / 10
                variant = "service"
                new_name = f"pseudonymization--{variant}--t{threshold:g}".replace(".", "_")
                benchmark.update(
                    suite="pseudonymization",
                    backend="service",
                    model=PII_MODEL,
                    settings={"threshold": threshold},
                )
            else:
                new_name = old_name
                benchmark.setdefault("suite", old_name.split("--", 1)[0])
                benchmark.setdefault("backend", "")
                benchmark.setdefault("settings", {})
                benchmark.setdefault("model", "")
                if (
                    benchmark.get("suite") == "pseudonymization"
                    and not benchmark.get("backend")
                    and not benchmark.get("model")
                ):
                    benchmark.update(
                        backend="deployed-proxy",
                        model=PII_MODEL,
                        settings={},
                    )
            benchmark["settings"] = _settings(benchmark.get("settings"))
            benchmark["config_key"] = _config_key(
                str(benchmark.get("suite") or new_name),
                str(benchmark.get("backend") or ""),
                str(benchmark.get("model") or ""),
                benchmark["settings"],
            )
            failed_cases = benchmark.pop("failed_cases", [])
            if not isinstance(failed_cases, list):
                failed_cases = []
            existing = migrated.get(new_name)
            if isinstance(existing, dict):
                existing_cases = existing.pop("_migration_failed_cases", [])
                failed_cases = [*existing_cases, *failed_cases]
                benchmark = {**benchmark, **existing}
            if failed_cases:
                benchmark["_migration_failed_cases"] = failed_cases
            migrated[new_name] = benchmark

        for job, benchmark in migrated.items():
            if not isinstance(benchmark, dict):
                continue
            legacy_cases = benchmark.pop("_migration_failed_cases", [])
            if legacy_cases:
                prior_path = benchmark.get("details")
                prior_cases = []
                if isinstance(prior_path, str):
                    prior_file = (site / prior_path).resolve()
                    if not prior_file.is_relative_to(site.resolve()):
                        raise ValueError(f"details path escapes the site directory: {prior_path}")
                    try:
                        prior_data = json.loads(prior_file.read_text(encoding="utf-8"))
                    except (OSError, ValueError) as error:
                        raise ValueError(
                            f"cannot preserve existing detail file {prior_path}: {error}"
                        ) from error
                    if not isinstance(prior_data, dict) or not isinstance(
                        prior_data.get("failed_cases"), list
                    ):
                        raise ValueError(f"invalid existing detail file: {prior_path}")
                    prior_cases = prior_data["failed_cases"]
                benchmark["details"] = _write_details(site, run, job, [*prior_cases, *legacy_cases])
                benchmark["failed_case_count"] = len(prior_cases) + len(legacy_cases)
            else:
                benchmark.setdefault("failed_case_count", 0)
            if "details" not in benchmark:
                benchmark["details"] = _write_details(site, run, job, [])
        run["benchmarks"] = migrated
    return history


def _read_benchmark(folder: Path, site: Path, run: dict) -> dict | None:
    """Turn one artifact folder into a history entry, keeping only safe, public fields."""
    try:
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        print(f"warning: skipping {folder.name}: cannot read meta.json: {error}")
        return None
    status = meta.get("status") if meta.get("status") in STATUSES else "error"
    duration = meta.get("duration_s")
    metrics, problem = read_metrics(folder)
    if problem:
        print(f"warning: {folder.name}: metrics.json: {problem}")
    failed_cases: list[dict[str, object]] = []
    try:
        result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        result = {}
    except (OSError, ValueError) as error:
        print(f"warning: {folder.name}: cannot read result.json: {error}")
        result = {}
    for case in result.get("results", []) if isinstance(result, dict) else []:
        if not isinstance(case, dict):
            continue
        leaks = case.get("leaks") if isinstance(case.get("leaks"), list) else []
        fps = case.get("fps") if isinstance(case.get("fps"), list) else []
        error = case.get("error")
        if case.get("ok") is not False and not leaks and not fps and not error:
            continue
        failed_cases.append(
            {
                "id": str(case.get("id") or "unknown")[:120],
                "category": str(case.get("cat") or case.get("category") or "")[:80],
                "input": case.get("text", case.get("input", "")),
                "output": case.get("out", case.get("output", "")),
                "leaks": [str(value) for value in leaks],
                "fps": [str(value) for value in fps],
                "error": str(error)[:1000] if error else "",
            }
        )
    suite = str(meta.get("suite") or meta.get("benchmark") or folder.parent.name)[:120]
    backend = str(meta.get("backend") or "")[:80]
    model = str(meta.get("model") or "")[:160]
    settings = _settings(meta.get("settings"))
    details_path = _write_details(site, run, folder.name, failed_cases)
    return {
        "suite": suite,
        "status": status,
        "duration_s": round(duration, 1) if isinstance(duration, int | float) else None,
        "model": model,
        "backend": backend,
        "settings": settings,
        "config_key": _config_key(suite, backend, model, settings),
        "cases_hash": str(meta.get("cases_hash") or "")[:64],
        "started_at": str(meta.get("started_at") or "")[:30],
        "metrics": metrics,
        "details": details_path,
        "failed_case_count": len(failed_cases),
    }


def _missing_benchmark(name: str, run: dict, site: Path) -> dict:
    try:
        benchmark = load_config(DEFAULT_CONFIG).get_all(name)[0]
        suite = benchmark.suite
        backend = benchmark.backend
        model = benchmark.model
        settings = benchmark.settings
        cases_hash = _cases_hash(benchmark.dataset)
    except ConfigError as error:
        print(f"warning: could not resolve metadata for missing benchmark {name}: {error}")
        suite, backend, model, settings, cases_hash = name, "", "", {}, ""
    return {
        "suite": suite,
        "status": "error",
        "duration_s": None,
        "model": model,
        "backend": backend,
        "settings": settings,
        "config_key": _config_key(suite, backend, model, settings),
        "cases_hash": cases_hash,
        "started_at": "",
        "metrics": {},
        "details": _write_details(site, run, name, []),
        "failed_case_count": 0,
    }


def _has_model(benchmark: dict) -> bool:
    model = str(benchmark.get("model") or "").strip()
    return bool(model) and model != "unknown"


def _latest_suite_config(runs: list[dict], suite: str) -> dict | None:
    """Return the newest history entry of a suite that has a real model."""
    latest: tuple[str, int, dict] | None = None
    for run in runs:
        benchmarks = run.get("benchmarks")
        if not isinstance(benchmarks, dict):
            continue
        date = str(run.get("date") or "")
        attempt = int(run.get("run_attempt") or 1)
        for benchmark in benchmarks.values():
            if not isinstance(benchmark, dict):
                continue
            if benchmark.get("suite") != suite or not _has_model(benchmark):
                continue
            if latest is None or (date, attempt) >= latest[:2]:
                latest = (date, attempt, benchmark)
    return latest[2] if latest else None


def _attach_orphan_prompt_injection(benchmarks: dict[str, dict], runs: list[dict]) -> None:
    """Attach prompt-injection results without a model to the latest known config."""
    latest = _latest_suite_config(runs, PROMPT_INJECTION_SUITE)
    if not latest:
        return
    for job, entry in list(benchmarks.items()):
        if not isinstance(entry, dict):
            continue
        if entry.get("suite") != PROMPT_INJECTION_SUITE or _has_model(entry):
            continue
        attached = dict(entry)
        attached["backend"] = str(latest.get("backend") or "")
        attached["model"] = str(latest.get("model") or "")
        attached["settings"] = _settings(latest.get("settings"))
        attached["config_key"] = _config_key(
            PROMPT_INJECTION_SUITE,
            attached["backend"],
            attached["model"],
            attached["settings"],
        )
        benchmarks[job] = attached


def build_run(
    artifacts: Path,
    expected: list[str],
    previous: dict | None,
    site: Path,
    history_runs: list[dict] | None = None,
) -> dict:
    """One history entry for this CI run; a re-run keeps results it did not redo."""
    run_id = os.environ.get("GITHUB_RUN_ID", "local")
    run_attempt = int(os.environ.get("GITHUB_RUN_ATTEMPT", "1"))
    run_stub = {"run_id": run_id, "run_attempt": run_attempt}
    benchmarks: dict[str, dict] = dict(previous["benchmarks"]) if previous else {}
    if artifacts.is_dir():
        for folder in sorted(p for p in artifacts.iterdir() if p.is_dir()):
            if not NAME_RX.match(folder.name):
                continue
            entry = _read_benchmark(folder, site, run_stub)
            if entry:
                benchmarks[folder.name] = entry
    for name in expected:
        if NAME_RX.match(name) and name not in benchmarks:
            benchmarks[name] = _missing_benchmark(name, run_stub, site)
    _attach_orphan_prompt_injection(benchmarks, history_runs or [])

    starts = [b["started_at"] for b in benchmarks.values() if b.get("started_at")]
    server, repo = os.environ.get("GITHUB_SERVER_URL", ""), os.environ.get("GITHUB_REPOSITORY", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "local")
    return {
        "run_id": run_id,
        "run_attempt": run_attempt,
        "run_url": f"{server}/{repo}/actions/runs/{run_id}" if server and repo else "",
        "date": min(starts) if starts else datetime.now(UTC).isoformat(timespec="seconds"),
        "commit": os.environ.get("GITHUB_SHA", "")[:40],
        "event": os.environ.get("GITHUB_EVENT_NAME", "local"),
        "benchmarks": dict(sorted(benchmarks.items())),
    }


def _merge_run_id(runs: list[dict], run_id: str) -> dict | None:
    """Combine stored attempts for a workflow run, retaining results not rerun."""
    matching = [run for run in runs if run.get("run_id") == run_id]
    if not matching:
        return None
    benchmarks: dict[str, dict] = {}
    for run in matching:
        entries = run.get("benchmarks")
        if isinstance(entries, dict):
            benchmarks.update(entries)
    merged = dict(matching[-1])
    merged["date"] = matching[0].get("date", merged.get("date", ""))
    merged["benchmarks"] = benchmarks
    return merged


def write_site(site: Path, history: dict) -> None:
    """Write history.json and index.html (template with the history inlined)."""
    site.mkdir(parents=True, exist_ok=True)
    text = json.dumps(history, indent=1, ensure_ascii=False)
    (site / "history.json").write_text(text + "\n", encoding="utf-8")

    template = TEMPLATE.read_text(encoding="utf-8")
    if template.count(PLACEHOLDER) != 1:
        sys.exit(f"{TEMPLATE} must contain {PLACEHOLDER} exactly once, where the data goes")
    # A "<" in the data could end the <script> block early; < is the same in JSON.
    inline = json.dumps(history, ensure_ascii=False).replace("<", "\\u003c")
    page = template.replace(PLACEHOLDER, inline, 1)
    (site / "index.html").write_text(page, encoding="utf-8")
    (site / ".nojekyll").write_text("", encoding="utf-8")  # serve files as they are
    _prune_details(site, history["runs"])


def _prune_details(site: Path, runs: list[dict]) -> None:
    """Remove only unreferenced details JSON files, including those for pruned runs."""
    referenced = {
        str(benchmark.get("details"))
        for run in runs
        for benchmark in run.get("benchmarks", {}).values()
        if isinstance(benchmark, dict) and benchmark.get("details")
    }
    details = site / "details"
    if not details.is_dir():
        return
    for path in details.rglob("*.json"):
        if path.relative_to(site).as_posix() not in referenced:
            path.unlink()
    for path in sorted(details.rglob("*"), reverse=True):
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()
    if not any(details.iterdir()):
        details.rmdir()


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--artifacts", type=Path, required=True)
    ap.add_argument("--site", type=Path, required=True)
    ap.add_argument("--expected", default="[]", help="JSON list of benchmark names")
    args = ap.parse_args()

    expected = json.loads(args.expected or "[]")
    history = _load_history(args.site)
    runs = history["runs"]
    run_id = os.environ.get("GITHUB_RUN_ID", "local")
    previous = _merge_run_id(runs, run_id)
    run = build_run(args.artifacts, expected, previous, args.site, runs)
    runs = [r for r in runs if r.get("run_id") != run_id] + [run]
    runs.sort(key=lambda r: str(r.get("date", "")))  # a re-run keeps its place
    history = {
        "version": 1,
        "updated": datetime.now(UTC).isoformat(timespec="seconds"),
        "runs": runs[-MAX_RUNS:],
    }
    write_site(args.site, history)

    for name, b in run["benchmarks"].items():
        print(f"{name:<24} {b['status']:<8} {len(b['metrics'])} metrics")
    print(f"history: {len(history['runs'])} runs -> {args.site}/index.html")
    return 0


if __name__ == "__main__":
    sys.exit(main())
