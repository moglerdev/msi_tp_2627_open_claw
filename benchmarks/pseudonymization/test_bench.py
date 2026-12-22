from bench import _has_execution_errors


def test_negative_benchmark_result_does_not_fail_execution() -> None:
    results = [{"ok": False, "leaks": ["example@example.org"], "fps": []}]

    assert not _has_execution_errors(results)


def test_execution_error_fails_benchmark() -> None:
    results = [{"ok": False, "error": "service unavailable"}]

    assert _has_execution_errors(results)
