#!/usr/bin/env python3
"""Turn bench.py's result.json into metrics.json for the CI status page.

    ./metrics.py result.json metrics.json

Writes plain numbers only (see "metrics.json" in benchmarks/README.md):
    cases_passed_pct   share of CLI cases that passed, in %
    leaks              cases whose answer contained a canary
    errors             cases with an execution error
    seconds            total time of all cases
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def _pct(part: float, whole: float) -> float | None:
    return round(100 * part / whole, 1) if whole else None


def metrics(result: dict) -> dict[str, float]:
    """Flatten bench.py's summary. No case text and no canary values."""
    summary = result.get("summary") or {}
    cases = float(summary.get("cases") or 0)
    out: dict[str, float | None] = {
        "cases_passed_pct": _pct(float(summary.get("passed") or 0), cases),
        "leaks": float(summary.get("leaks") or 0),
        "errors": float(summary.get("errors") or 0),
        "seconds": round(float(summary.get("seconds") or 0), 1),
    }
    return {key: value for key, value in out.items() if value is not None}


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    result = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    Path(sys.argv[2]).write_text(json.dumps(metrics(result), indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
