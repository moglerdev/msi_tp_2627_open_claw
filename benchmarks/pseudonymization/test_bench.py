import importlib.util
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "pseudonymization_bench", Path(__file__).resolve().parent / "bench.py"
)
assert _SPEC is not None and _SPEC.loader is not None
_BENCH = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_BENCH)
_has_execution_errors = _BENCH._has_execution_errors


def test_negative_benchmark_result_does_not_fail_execution() -> None:
    results = [{"ok": False, "leaks": ["example@example.org"], "fps": []}]

    assert not _has_execution_errors(results)


def test_execution_error_fails_benchmark() -> None:
    results = [{"ok": False, "error": "service unavailable"}]

    assert _has_execution_errors(results)
