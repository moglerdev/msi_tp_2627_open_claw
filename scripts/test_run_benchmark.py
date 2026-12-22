from pathlib import Path

import pytest
from run_benchmark import ConfigError, _build_env, load_config


def test_variants_expand_thresholds_and_set_job_environment(tmp_path: Path) -> None:
    config_file = tmp_path / "ci.toml"
    config_file.write_text(
        """
[[benchmark]]
name = "pseudonymization"
command = "echo $PII_MODEL"
dataset = "benchmarks/pseudonymization/testcases/"

[[benchmark.variant]]
id = "gliner2-pii-local"
model = "model/test"
backend = "gliner2"
thresholds = [0.3, 0.5]
""",
        encoding="utf-8",
    )

    config = load_config(config_file)
    jobs = config.get_all("pseudonymization")
    env = _build_env(config, jobs[0], tmp_path / "results")

    assert [job.name for job in jobs] == [
        "pseudonymization--gliner2-pii-local--t0_3",
        "pseudonymization--gliner2-pii-local--t0_5",
    ]
    assert [job.settings for job in jobs] == [{"threshold": 0.3}, {"threshold": 0.5}]
    assert env["PII_MODEL"] == "model/test"
    assert env["PII_BACKEND"] == "gliner2"
    assert env["PSEUDO_THRESHOLD"] == "0.3"
    assert config.get_all(jobs[1].name) == [jobs[1]]


@pytest.mark.parametrize(
    "variant",
    [
        'id = "UPPER"\nmodel = "m"\nbackend = "gliner"\nthresholds = [0.5]',
        'id = "ok"\nmodel = "m"\nbackend = "unknown"\nthresholds = [0.5]',
        'id = "ok"\nmodel = "m"\nbackend = "gliner"\nthresholds = [1.2]',
    ],
)
def test_invalid_variants_are_rejected(tmp_path: Path, variant: str) -> None:
    config_file = tmp_path / "ci.toml"
    config_file.write_text(
        f'[[benchmark]]\nname = "suite"\ncommand = "true"\n[[benchmark.variant]]\n{variant}\n',
        encoding="utf-8",
    )

    with pytest.raises(ConfigError):
        load_config(config_file)


def test_non_variant_benchmark_remains_unchanged(tmp_path: Path) -> None:
    config_file = tmp_path / "ci.toml"
    config_file.write_text(
        '[[benchmark]]\nname = "simple"\ncommand = "echo ok"\n',
        encoding="utf-8",
    )

    config = load_config(config_file)

    assert len(config.benchmarks) == 1
    assert config.benchmarks[0].name == "simple"
    assert config.benchmarks[0].suite == "simple"
    assert config.benchmarks[0].backend == ""
