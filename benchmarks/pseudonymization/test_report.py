import json
from pathlib import Path

from build_report import (
    MAX_RUNS,
    _config_key,
    _load_history,
    build_run,
    write_site,
)
from metrics import metrics as calculate_metrics
from run_benchmark import _cases_hash


def test_configuration_key_includes_suite_backend_model_and_settings() -> None:
    config = _config_key("pii", "gliner2", "model-a", {"threshold": 0.3})

    assert config == _config_key("pii", "gliner2", "model-a", {"threshold": 0.3})
    assert config != _config_key("pii", "gliner2", "model-a", {"threshold": 0.5})
    assert config != _config_key("pii", "service", "model-a", {"threshold": 0.3})
    assert config != _config_key("other", "gliner2", "model-a", {"threshold": 0.3})


def test_metrics_include_passed_case_count() -> None:
    result = {"summary": [{"caught": 3, "pii": 4, "passed": 2, "cases": 3, "fps": 1, "secs": 1.5}]}

    assert calculate_metrics(result)["cases_passed"] == 2
    assert len(_cases_hash("benchmarks/pseudonymization/testcases")) == 64


def test_legacy_threshold_history_is_migrated_once_with_external_details(tmp_path: Path) -> None:
    failed_case = {
        "id": "case-1",
        "category": "email",
        "input": "demo@example.org",
        "output": "demo@example.org",
        "leaks": ["demo@example.org"],
        "fps": [],
        "error": "",
    }
    history = {
        "version": 1,
        "runs": [
            {
                "run_id": "123",
                "run_attempt": 1,
                "benchmarks": {
                    f"pseudonymization-threshold-{threshold}": {
                        "status": "passed",
                        "duration_s": 12,
                        "model": "legacy-label",
                        "metrics": {"recall_pct": 90},
                        "failed_cases": [{**failed_case, "id": f"case-{threshold}"}],
                    }
                    for threshold in ("03", "05", "08")
                },
            }
        ],
    }
    (tmp_path / "history.json").write_text(json.dumps(history), encoding="utf-8")

    migrated = _load_history(tmp_path)
    expected = {
        "pseudonymization--service--t0_3": 0.3,
        "pseudonymization--service--t0_5": 0.5,
        "pseudonymization--service--t0_8": 0.8,
    }
    entries = migrated["runs"][0]["benchmarks"]
    migrated_again = _load_history(tmp_path)

    assert set(entries) == set(expected)
    for key, threshold in expected.items():
        entry = entries[key]
        details = json.loads((tmp_path / entry["details"]).read_text(encoding="utf-8"))
        assert entry["suite"] == "pseudonymization"
        assert entry["backend"] == "service"
        assert entry["model"] == "fastino/gliner2-privacy-filter-PII-multi"
        assert entry["settings"] == {"threshold": threshold}
        assert details["failed_cases"][0]["id"] == f"case-{int(threshold * 10):02}"
        assert entry["failed_case_count"] == 1
        assert "failed_cases" not in migrated_again["runs"][0]["benchmarks"][key]


def test_build_run_writes_failed_details_and_hashes_case_dataset(tmp_path: Path) -> None:
    artifacts = tmp_path / "artifacts"
    job = "pseudonymization--gliner2-pii-local--t0_3"
    result_dir = artifacts / job
    result_dir.mkdir(parents=True)
    dataset = tmp_path / "testcases"
    dataset.mkdir()
    (dataset / "cases.csv").write_text("id;value\ncase-1;fake\n", encoding="utf-8")
    (result_dir / "meta.json").write_text(
        json.dumps(
            {
                "status": "passed",
                "benchmark": job,
                "suite": "pseudonymization",
                "model": "model-a",
                "backend": "gliner2",
                "settings": {"threshold": 0.3},
                "cases_hash": "a" * 64,
                "dataset": "benchmarks/pseudonymization/testcases/",
                "started_at": "2026-01-01T00:00:00+00:00",
                "duration_s": 1.2,
            }
        ),
        encoding="utf-8",
    )
    (result_dir / "metrics.json").write_text('{"recall_pct": 80}', encoding="utf-8")
    (result_dir / "result.json").write_text(
        json.dumps(
            {
                "results": [
                    {
                        "id": "case-1",
                        "cat": "email",
                        "text": "fake@example.org",
                        "out": "fake@example.org",
                        "leaks": ["fake@example.org"],
                        "fps": ["innocent value"],
                        "error": "",
                        "ok": False,
                    },
                    {"id": "case-2", "ok": False, "error": "service unavailable"},
                ]
            }
        ),
        encoding="utf-8",
    )

    run = build_run(artifacts, [job], None, tmp_path)
    entry = run["benchmarks"][job]
    details = json.loads((tmp_path / entry["details"]).read_text(encoding="utf-8"))

    assert entry["suite"] == "pseudonymization"
    assert entry["model"] == "model-a"
    assert entry["backend"] == "gliner2"
    assert entry["settings"] == {"threshold": 0.3}
    assert entry["cases_hash"] == "a" * 64
    assert entry["failed_case_count"] == 2
    assert "failed_cases" not in entry
    assert details["failed_cases"][0]["input"] == "fake@example.org"
    assert details["failed_cases"][0]["fps"] == ["innocent value"]
    assert details["failed_cases"][1]["error"] == "service unavailable"


def test_pruning_history_removes_details_for_runs_over_the_limit(tmp_path: Path) -> None:
    runs = [
        {
            "run_id": str(index),
            "run_attempt": 1,
            "benchmarks": {"job": {"details": f"details/{index}/job.json"}},
        }
        for index in range(MAX_RUNS)
    ]
    details = tmp_path / "details" / "0"
    details.mkdir(parents=True)
    (details / "job.json").write_text("{}", encoding="utf-8")

    write_site(tmp_path, {"runs": runs[1:], "updated": "", "version": 1})

    assert not (details / "job.json").exists()
