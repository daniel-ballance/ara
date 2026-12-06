"""`ara eval` CLI command for running coding-agent benchmarks."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated

import typer
from rich.markup import escape
from rich.table import Table

from ara.cli.app import app, console
from ara.cli.perf import _perf_value

lazy import asyncio


@app.command("eval")
def run_evals(
    agent: Annotated[
        list[str] | None,
        typer.Option(
            "-a",
            "--agent",
            help="Agent YAML name(s) to evaluate (repeatable; defaults to ARA_AGENT / 'ara').",
        ),
    ] = None,
    model: Annotated[
        list[str] | None,
        typer.Option(
            "-m",
            "--model",
            help="Model(s) to evaluate as `<provider:model>` (repeatable).",
        ),
    ] = None,
    cases: Annotated[
        Path | None,
        typer.Option("--cases", help="Optional YAML/JSON file with custom eval cases."),
    ] = None,
    case: Annotated[
        list[str] | None,
        typer.Option("--case", help="Filter to specific case ID(s) (repeatable)."),
    ] = None,
    dataset: Annotated[
        str,
        typer.Option("--dataset", help="Dataset name used in reports and Phoenix uploads."),
    ] = "ara-evals",
    phoenix: Annotated[
        bool,
        typer.Option(
            "--phoenix",
            help="Publish dataset, experiments, evaluations, and trace annotations to Arize Phoenix.",
        ),
    ] = False,
    phoenix_url: Annotated[
        str | None,
        typer.Option(
            "--phoenix-url",
            help="Explicit Arize Phoenix base URL (implies --phoenix; defaults to viewer URL / http://127.0.0.1:6006).",
        ),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit full EvalRunReport JSON to stdout."),
    ] = False,
) -> None:
    """Run coding-agent benchmarks across specs/models and optionally publish to Arize Phoenix."""
    from ara.core.evals import run_eval_suite
    from ara.settings import get_settings

    settings = get_settings()
    resolved_agents = list(agent) if agent else [settings.agent]
    resolved_models: list[str | None] = list(model) if model else [settings.model]
    should_publish = phoenix or bool(phoenix_url)

    try:
        report = asyncio.run(
            run_eval_suite(
                agents=resolved_agents,
                models=resolved_models,
                cases_path=cases,
                case_ids=case,
                dataset_name=dataset,
                publish_phoenix=should_publish,
                phoenix_url=phoenix_url,
            )
        )
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[bold red]{escape(str(exc))}[/bold red]")
        raise typer.Exit(code=1) from None

    if json_output:
        sys.stdout.write(report.model_dump_json(indent=2) + "\n")
        sys.stdout.flush()
    else:
        from rich.text import Text

        table = Table(title=f"Ara Eval Summary ({report.dataset_name})")
        table.add_column("Agent", style="bold cyan")
        table.add_column("Model", style="magenta")
        table.add_column("Pass", justify="right")
        table.add_column("Score", justify="right")
        table.add_column("Latency P50 / P95", justify="right")
        table.add_column("TTFT P50 / P95", justify="right")
        table.add_column("Mean tok/s", justify="right")
        table.add_column("Errors", justify="right")

        for s in report.summaries:
            if s.cases_total == 0:
                pass_cell = "[dim]skipped (0/0)[/dim]"
                score_cell = "—"
            else:
                pass_style = "green" if s.cases_passed == s.cases_total else "yellow"
                pass_cell = f"[{pass_style}]{s.cases_passed}/{s.cases_total} ({s.pass_rate * 100:.0f}%)[/{pass_style}]"
                score_cell = f"{s.avg_score:.2f}"
            err_style = "bold red" if s.errors else "dim"
            table.add_row(
                Text(s.agent),
                Text(s.model),
                pass_cell,
                score_cell,
                f"{s.latency_p50_ms} / {_perf_value(s.latency_p95_ms)} ms",
                f"{_perf_value(s.ttft_p50_ms)} / {_perf_value(s.ttft_p95_ms)} ms (n={s.ttft_cases})",
                f"{_perf_value(s.avg_tokens_per_sec)} (n={s.rate_cases})",
                f"[{err_style}]{s.errors}[/{err_style}]",
            )
        console.print(table)

        if report.results:
            cases_table = Table(
                "Case", "Agent / Model", "Wall ms", "Active ms", "TTFT ms", "First event ms",
                "Lag ms", "In / Out / Total tokens", "Tok/s", "Tools", title="Eval Case Performance",
            )
            for result in report.results:
                cases_table.add_row(
                    Text(result.case_id), Text(f"{result.agent} / {result.model}"),
                    str(result.duration_ms), _perf_value(result.active_duration_ms),
                    _perf_value(result.ttft_ms), _perf_value(result.first_event_ms),
                    _perf_value(result.loop_lag_max_ms),
                    " / ".join(_perf_value(value) for value in (
                        result.input_tokens, result.output_tokens, result.total_tokens,
                    )),
                    _perf_value(result.tokens_per_sec), _perf_value(result.tool_calls_count),
                )
            console.print(cases_table)

        if report.phoenix_dataset_id and not report.phoenix_error:
            console.print(
                f"[green]Published to Phoenix[/green] ({escape(str(report.phoenix_url or ''))}): "
                f"dataset={escape(report.phoenix_dataset_id)}, annotations={report.phoenix_annotations_sent}"
            )
        elif report.phoenix_dataset_id and report.phoenix_error:
            console.print(
                f"[yellow]Partially published to Phoenix[/yellow] "
                f"(dataset={escape(report.phoenix_dataset_id)}, annotations={report.phoenix_annotations_sent}): "
                f"{escape(report.phoenix_error)}"
            )
        elif report.phoenix_error:
            console.print(f"[bold red]Phoenix publish failed:[/bold red] {escape(report.phoenix_error)}")

    if any(not r.passed for r in report.results) or (should_publish and bool(report.phoenix_error)):
        raise typer.Exit(code=1)
