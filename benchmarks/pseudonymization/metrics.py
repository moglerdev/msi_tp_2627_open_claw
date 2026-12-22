#!/usr/bin/env python3
"""Turn bench.py's result.json into metrics.json for the CI status page.

    ./metrics.py result.json metrics.json

Writes plain numbers only (see "metrics.json" in benchmarks/README.md):
    recall_pct              share of all PII substrings that were caught, in %
    recall_level_<N>_pct    the same per level (levels without PII are left out)
    cases_passed_pct        share of cases without leak or false alarm, in %
    false_alarms            harmless substrings that were wrongly replaced
    seconds                 total time of all cases
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def _pct(part: float, whole: float) -> float | None:
    return round(100 * part / whole, 1) if whole else None


def metrics(result: dict) -> dict[str, float]:
    """Aggregate the per-level summary rows of bench.py into flat metrics."""
    rows = result.get("summary", [])
    out: dict[str, float | None] = {
        "recall_pct": _pct(sum(r["caught"] for r in rows), sum(r["pii"] for r in rows)),
        "cases_passed_pct": _pct(sum(r["passed"] for r in rows), sum(r["cases"] for r in rows)),
        "cases_passed": sum(r["passed"] for r in rows),
        "false_alarms": sum(r["fps"] for r in rows),
        "seconds": round(sum(r["secs"] for r in rows), 1),
    }
    for r in rows:
        if r.get("recall") is not None:
            out[f"recall_level_{r['level']}_pct"] = round(100 * r["recall"], 1)
    return {k: v for k, v in out.items() if v is not None}


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    result = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    Path(sys.argv[2]).write_text(json.dumps(metrics(result), indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
