"""Run the offline benchmark suite from the repository's synced environment."""

import hashlib
import platform
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError
from rich.console import Console

if __package__:
    from . import cases
    from .report import FIXTURE_SEED, WORKLOAD_VERSION, BenchReport, exit_status, print_report
else:
    import cases
    from report import FIXTURE_SEED, WORKLOAD_VERSION, BenchReport, exit_status, print_report

app = typer.Typer(add_completion=False, pretty_exceptions_enable=False)


@app.command()
def run(
    output: Annotated[Path | None, typer.Option(help="Write a versioned JSON report.")] = None,
    compare: Annotated[Path | None, typer.Option(help="Compare against a prior JSON report.")] = None,
    fail_on_regression: Annotated[bool, typer.Option(help="Exit 1 when a regression exceeds its threshold.")] = False,
    repeat: Annotated[int, typer.Option(min=1)] = 5,
    threshold_pct: Annotated[float, typer.Option(min=0)] = 15.0,
    min_delta_ms: Annotated[float, typer.Option(min=0)] = 5.0,
    max_bundle_growth_kb: Annotated[float, typer.Option(min=0)] = 8.0,
    skip_web: Annotated[bool, typer.Option(help="Run only Python workloads.")] = False,
) -> None:
    """Measure Ara startup, session storage, streaming, and web rendering offline."""
    console = Console()
    errors = Console(stderr=True)
    try:
        baseline = BenchReport.model_validate_json(compare.read_bytes()) if compare else None
        started = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="ara-bench-") as temporary:
            directory = Path(temporary)
            env = cases.isolated_env(directory)
            timings, imports, checks = cases.cli_cases(directory, env)
            for measurements, assertions in (
                cases.agent_cases(directory, env, repeat),
                cases.session_cases(directory, repeat),
                cases.sse_cases(directory, env, repeat),
            ):
                timings.extend(measurements)
                checks.extend(assertions)
            node_version = None
            assets = []
            if not skip_web:
                _, node = cases.subprocess_run(["node", "--version"], directory, env)
                node_version = node.stdout.strip()
                web, assets, assertions = cases.web_cases(directory, env)
                timings.extend(web)
                checks.extend(assertions)
        _, sha = cases.subprocess_run(["git", "rev-parse", "HEAD"], cases.ROOT, env)
        _, status = cases.subprocess_run(["git", "status", "--porcelain"], cases.ROOT, env)
        lockfile_hashes = {
            name: hashlib.sha256((cases.ROOT / name).read_bytes()).hexdigest()
            for name in ("uv.lock", "pnpm-lock.yaml")
            if (cases.ROOT / name).is_file()
        }
        report = BenchReport(
            schema_version=1, workload_version=WORKLOAD_VERSION,
            git_sha=sha.stdout.strip(), dirty=bool(status.stdout), generated_at_utc=datetime.now(UTC),
            python_version=platform.python_version(), node_version=node_version,
            platform=platform.system(), architecture=platform.machine(), runner_class="local",
            suite_wall_ms=(time.perf_counter() - started) * 1000, repeat=repeat,
            fixture_seed=FIXTURE_SEED, lockfile_hashes=lockfile_hashes, cases=timings,
            imports=imports, assets=assets, checks=checks,
        )
        if output:
            output.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError, ValidationError) as exc:
        errors.print(f"Benchmark failed: {exc}", markup=False)
        raise typer.Exit(2) from exc

    print_report(report, console)
    code, messages = exit_status(
        report, baseline, fail_on_regression=fail_on_regression, threshold_pct=threshold_pct,
        min_delta_ms=min_delta_ms, max_bundle_growth_kb=max_bundle_growth_kb,
    )
    for message in messages:
        console.print(message, markup=False)
    if baseline and not messages:
        console.print("No benchmark regressions.")
    raise typer.Exit(code)


if __name__ == "__main__":
    app()
