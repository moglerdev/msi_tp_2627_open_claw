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

Everything written here is public. Only names, statuses, durations, the model name,
numeric metrics and concise failed-testcase explanations are kept; no logs or raw
outputs. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from run_benchmark import NAME_RX, ROOT, read_metrics

TEMPLATE = ROOT / "benchmarks" / "report" / "index.html"
PLACEHOLDER = "/*@HISTORY@*/null"
STATUSES = {"passed", "failed", "timeout"}
MAX_RUNS = 500  # older runs are dropped from history.json


def _load_history(site: Path) -> dict:
    path = site / "history.json"
    if not path.is_file():
        return {"version": 1, "runs": []}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("runs"), list):
        sys.exit(f"{path} is not a history file; fix or delete it in the gh-pages branch")
    return data


def _read_benchmark(folder: Path) -> dict | None:
    """Turn one artifact folder into a history entry, keeping only safe, public fields."""
    try:
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    status = meta.get("status") if meta.get("status") in STATUSES else "error"
    duration = meta.get("duration_s")
    metrics, problem = read_metrics(folder)
    if problem:
        print(f"warning: {folder.name}: metrics.json: {problem}")
    failures: list[dict[str, str]] = []
    try:
        result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        result = {}
    for case in result.get("results", []) if isinstance(result, dict) else []:
        if not isinstance(case, dict) or case.get("ok") is not False:
            continue
        reasons: list[str] = []
        leaks = case.get("leaks")
        if isinstance(leaks, list) and leaks:
            reasons.append(f"PII leak ({len(leaks)} value(s))")
        false_positives = case.get("fps")
        if isinstance(false_positives, list) and false_positives:
            reasons.append(f"false positive ({len(false_positives)} value(s))")
        if case.get("roundtrip") is False:
            reasons.append("reverse mapping differs")
        if isinstance(case.get("notes"), list) and case["notes"]:
            reasons.append("additional transport check failed")
        if case.get("error"):
            reasons.append("request or benchmark error")
        failures.append({
            "id": str(case.get("id") or "unknown")[:120],
            "category": str(case.get("cat") or "")[:80],
            "reason": "; ".join(reasons) or "benchmark reported failure",
        })
    return {
        "status": status,
        "duration_s": round(duration, 1) if isinstance(duration, int | float) else None,
        "model": str(meta.get("model") or "")[:100],
        "started_at": str(meta.get("started_at") or "")[:30],
        "metrics": metrics,
        "failures": failures[:200],
    }


def build_run(artifacts: Path, expected: list[str], previous: dict | None) -> dict:
    """One history entry for this CI run; a re-run keeps results it did not redo."""
    benchmarks: dict[str, dict] = dict(previous["benchmarks"]) if previous else {}
    if artifacts.is_dir():
        for folder in sorted(p for p in artifacts.iterdir() if p.is_dir()):
            if not NAME_RX.match(folder.name):
                continue
            entry = _read_benchmark(folder)
            if entry:
                benchmarks[folder.name] = entry
    for name in expected:
        if NAME_RX.match(name) and name not in benchmarks:
            benchmarks[name] = {"status": "error", "duration_s": None, "model": "",
                                "started_at": "", "metrics": {}, "failures": []}  # fmt: skip

    starts = [b["started_at"] for b in benchmarks.values() if b.get("started_at")]
    server, repo = os.environ.get("GITHUB_SERVER_URL", ""), os.environ.get("GITHUB_REPOSITORY", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "local")
    return {
        "run_id": run_id,
        "run_attempt": int(os.environ.get("GITHUB_RUN_ATTEMPT", "1")),
        "run_url": f"{server}/{repo}/actions/runs/{run_id}" if server and repo else "",
        "date": min(starts) if starts else datetime.now(UTC).isoformat(timespec="seconds"),
        "commit": os.environ.get("GITHUB_SHA", "")[:40],
        "event": os.environ.get("GITHUB_EVENT_NAME", "local"),
        "benchmarks": dict(sorted(benchmarks.items())),
    }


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
    previous = next((r for r in runs if r.get("run_id") == run_id), None)
    run = build_run(args.artifacts, expected, previous)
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
