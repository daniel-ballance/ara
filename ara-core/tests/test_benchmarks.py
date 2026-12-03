"""Exercise the versioned offline benchmark comparison and its exit codes."""

from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path

import pytest
from typer.testing import CliRunner

# The repo root is outside pytest's test-file import path when using its console script.
pytestmark = pytest.mark.usefixtures("repo_import")


@pytest.fixture
def repo_import(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))


def test_regression_gate_and_diagnostic_cases():
    report = import_module("benchmarks.report")

    def case(name, value, unit="ms", gated=True):
        return report.Case.from_values(name, unit, [value], gated=gated)

    baseline = report.BenchReport(
        schema_version=1, workload_version=report.WORKLOAD_VERSION,
        git_sha="abc", dirty=False, generated_at_utc=datetime.now(UTC), python_version="3",
        node_version="26", platform="Linux", architecture="x86_64", runner_class="test",
        suite_wall_ms=200, repeat=5, fixture_seed=report.FIXTURE_SEED, lockfile_hashes={},
        imports=[], assets=[report.Asset(path="main.js", kind="js", raw_bytes=20_000, gzip_bytes=10_000)],
        checks=[report.Check(name="hygiene", passed=True)],
        cases=[
            case("large", 50), case("small", 20), case("zero", 0),
            case("throughput", 1000, "events/s"), case("local overhead", 1, "ratio", False),
        ],
    )
    current = baseline.model_copy(update={
        "assets": [report.Asset(path="changed.js", kind="js", raw_bytes=31_000, gzip_bytes=10_000 + 9 * 1024)],
        "cases": [
            case("large", 58), case("small", 24), case("zero", 11),
            case("throughput", 830, "events/s"), case("local overhead", 3, "ratio", False),
        ],
    })
    regressions = report.compare_reports(current, baseline)
    assert len(regressions) == 3
    assert [line.split(":")[0] for line in regressions[:2]] == ["large", "throughput"]
    assert "9.00 KiB" in regressions[2]
    assert report.exit_status(current, baseline, fail_on_regression=False)[0] == 0
    assert report.exit_status(current, baseline, fail_on_regression=True)[0] == 1
    assert report.exit_status(baseline, baseline, fail_on_regression=True) == (0, [])

    for incompatible in (
        baseline.model_copy(update={"workload_version": 99}),
        baseline.model_copy(update={"cases": baseline.cases[:-2]}),
        baseline.model_copy(update={"checks": [report.Check(name="hygiene", passed=False)]}),
    ):
        assert report.exit_status(current, incompatible, fail_on_regression=True)[0] == 2
    assert report.exit_status(incompatible, None, fail_on_regression=False)[0] == 2


def test_cli_rejects_malformed_baseline(tmp_path):
    runner = CliRunner()
    baseline = tmp_path / "invalid.json"
    baseline.write_text('{"schema_version": "1"}')
    run = import_module("benchmarks.run")
    result = runner.invoke(run.app, ["--compare", str(baseline)])
    assert result.exit_code == 2
