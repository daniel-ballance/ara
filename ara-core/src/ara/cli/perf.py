"""`ara perf` CLI command for inspecting local or live runtime performance."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

import typer
from rich.table import Table

from ara.cli.app import app, console

lazy import asyncio

if TYPE_CHECKING:
    from ara.perf_summary import PerfReport


def _perf_value(value: float | int | None) -> str:
    if value is None:
        return "—"
    return str(value) if isinstance(value, int) else f"{value:.1f}"


def _show_laminar_sql(sql: str, *, url: str | None, api_key: str | None, json_output: bool) -> None:
    import json

    from rich.text import Text

    from ara.settings import get_settings
    from ara.telemetry.laminar_sql import query_laminar_sql

    settings = get_settings().telemetry
    key = api_key if api_key is not None else (settings.api_key.get_secret_value() if settings.api_key else "")
    base = settings.resolved_api_base_url if settings.endpoint else settings.CLOUD_ENDPOINT
    try:
        rows = asyncio.run(query_laminar_sql(sql, base_url=url if url is not None else base, api_key=key))
    except (ValueError, RuntimeError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None
    except Exception:
        typer.echo("Could not query Laminar SQL.", err=True)
        raise typer.Exit(code=1) from None
    if json_output:
        typer.echo(json.dumps(rows, indent=2, ensure_ascii=False))
    elif rows:
        columns = list(dict.fromkeys(key for row in rows for key in row))
        table = Table(*(Text(column) for column in columns), title="Laminar SQL")
        for row in rows:
            table.add_row(*(Text(json.dumps(row[column], ensure_ascii=False)) if column in row else Text("—")
                            for column in columns))
        console.print(table)
    else:
        typer.echo("No rows returned.")


@app.command("perf")
def show_perf(
    limit: Annotated[int, typer.Option(help="Maximum number of turns and worker spawns to include.")] = 50,
    since: Annotated[
        str | None,
        typer.Option(help="Relative window (e.g. '30m', '24h', '7d') or offset-aware ISO-8601 timestamp."),
    ] = None,
    model: Annotated[str | None, typer.Option(help="Filter turns by model.")] = None,
    agent: Annotated[str | None, typer.Option(help="Filter turns by agent.")] = None,
    service: Annotated[str | None, typer.Option(help="Filter by service name (e.g. 'ara', 'ara-core', 'ara-tui').")] = None,
    slow: Annotated[int, typer.Option(help="Number of slow turns to display.")] = 5,
    json_output: Annotated[bool, typer.Option("--json", help="Emit the full report as JSON.")] = False,
    url: Annotated[str | None, typer.Option(help="Ara server/project URL or Laminar API base with --sql.")] = None,
    token: Annotated[
        str | None,
        typer.Option(help="Bearer token for a live server (defaults to ARA_TUI_TOKEN / ARA_SERVER_TOKEN)."),
    ] = None,
    sql: Annotated[str | None, typer.Option("--sql", help="Run a read-only SELECT in Laminar.")] = None,
    api_key: Annotated[str | None, typer.Option("--api-key", help="Laminar project API key for --sql.")] = None,
) -> None:
    """Inspect turn performance from local logs or a live Ara server, or query Laminar SQL."""
    if sql is not None:
        _show_laminar_sql(sql, url=url, api_key=api_key, json_output=json_output)
        return
    if api_key is not None:
        raise typer.BadParameter("--api-key requires --sql.")

    import re
    from datetime import UTC, datetime, timedelta

    from ara.perf_summary import PerfQuery, PerfReport, http_base_url, read_log_perf

    try:
        relative = re.fullmatch(r"([0-9]+)([smhd])", since or "")
        if relative:
            count, unit = relative.groups()
            seconds = int(count) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
            since = (datetime.now(UTC) - timedelta(seconds=seconds)).isoformat()
        query = PerfQuery(
            limit=limit, since=since, model=model, agent=agent, service=service, slow=slow,
        )
        base = http_base_url(url) if url is not None else None
    except (ValueError, OverflowError):
        typer.echo("Invalid performance options. Check --help for accepted values.", err=True)
        raise typer.Exit(code=2) from None

    if base is None:
        report = read_log_perf(query)
    else:
        from ara.providers._http import managed_async_http_client
        from ara.settings import get_settings

        async def fetch() -> PerfReport:
            bearer = token
            if bearer is None and (configured_token := get_settings().tui.token) is not None:
                bearer = configured_token.get_secret_value()
            headers = {"Authorization": f"Bearer {bearer}"} if bearer else {}
            async with asyncio.timeout(10.0), managed_async_http_client(timeout=10.0) as client:
                response = await client.get(
                    f"{base}/debug/perf", headers=headers, params=query.params(), follow_redirects=False,
                )
                if not 200 <= response.status_code < 300:
                    typer.echo(f"Performance request failed (HTTP {response.status_code}).", err=True)
                    raise typer.Exit(code=1)
                result = PerfReport.model_validate_json(response.content)
                if result.source != "runtime":
                    raise ValueError("Unexpected report source")
                return result

        try:
            report = asyncio.run(fetch())
        except typer.Exit:
            raise
        except Exception:
            typer.echo("Could not read a performance report from the server.", err=True)
            raise typer.Exit(code=1) from None

    if json_output:
        typer.echo(report.model_dump_json(indent=2))
    else:
        _print_perf_report(report)


def _print_perf_report(report: PerfReport) -> None:
    from rich.panel import Panel
    from rich.style import Style
    from rich.text import Text

    from ara.perf_summary import build_trace_url

    window = report.query
    overview = [
        f"Source: {report.source}",
        f"Window: newest {window.limit} · Since: {window.since.isoformat() if window.since else '—'}",
        *(f"{name.title()}: {value}" for name in ("service", "agent", "model")
          if (value := getattr(window, name)) is not None),
    ]
    if report.files_scanned is not None:
        oldest = report.oldest_ts.isoformat() if report.oldest_ts else "—"
        overview.append(f"Files scanned: {report.files_scanned} · Oldest observed: {oldest}")
    if report.snapshot is not None:
        enabled = "enabled" if report.snapshot.enabled else "disabled"
        overview.append(f"Collection: {enabled} · Active turns: {report.snapshot.active_turns}")
    if report.memory is not None:
        overview.append(
            f"RSS: {_perf_value(report.memory.rss_mb)} MiB · Peak: {_perf_value(report.memory.peak_rss_mb)} MiB"
        )
    turns = report.summary.turns
    overview.append(f"Turns: {turns.count} · Legacy: {turns.legacy_count}")
    overview.append("Outcomes: " + ", ".join(f"{name} {n}" for name, n in turns.outcomes.items()))
    console.print(Panel(Text("\n".join(overview)), title="Ara Performance"))

    def print_metrics(title: str, metrics) -> None:
        table = Table("Metric", "n", "P50", "P95", "Max", "Mean", title=title)
        for name, metric in metrics.items():
            table.add_row(
                Text(name), str(metric.n), *(_perf_value(v) for v in (metric.p50, metric.p95, metric.max, metric.mean)),
            )
        console.print(table)

    print_metrics("Turn Metrics", turns.metrics)
    if report.summary.by_target:
        targets = Table("Service", "Agent", "Model", "Turns", "Duration P95 ms", "TTFT P95 ms", title="Targets")
        for target in report.summary.by_target:
            duration = target.metrics.get("duration_ms")
            ttft = target.metrics.get("ttft_ms")
            targets.add_row(
                Text(target.service), Text(target.agent if target.agent is not None else "—"),
                Text(target.model if target.model is not None else "—"), str(target.count),
                _perf_value(duration.p95 if duration else None), _perf_value(ttft.p95 if ttft else None),
            )
        console.print(targets)
    if report.summary.slowest:
        slowest = Table("Duration ms", "Service / Agent / Model", "Thread", "Run", "Trace", title="Slowest Turns")
        for turn in report.summary.slowest:
            link = Text("—")
            if turn.trace_url:
                prefix, separator, _ = turn.trace_url.rpartition("/redirects/traces/")
                if separator and build_trace_url(prefix, turn.trace_id) == turn.trace_url:
                    link = Text("Open trace", style=Style(link=turn.trace_url))
            slowest.add_row(
                _perf_value(turn.duration_ms), Text(f"{turn.service} / {turn.agent or '—'} / {turn.model or '—'}"),
                Text(turn.thread_id or "—"), Text(turn.run_id or "—"), link,
            )
        console.print(slowest)
    if (spawns := report.summary.worker_spawns) is not None:
        console.print(Text(
            f"Worker spawns: {spawns.count} · "
            + ", ".join(f"{name} {n}" for counts in (spawns.outcomes, spawns.worker_kinds) for name, n in counts.items())
        ))
        print_metrics("Worker Spawn Metrics", {
            "duration_ms": spawns.duration_ms, "launch_ms": spawns.launch_ms,
            "ready_ms": spawns.ready_ms, "health_attempts": spawns.health_attempts,
        })
    if report.workers is not None:
        workers = Table("Project", "Status", "Active Turns", "Measured Turns", title="Workers")
        for worker in report.workers:
            workers.add_row(
                Text(worker.project_id), worker.status, _perf_value(worker.active_turns),
                _perf_value(worker.turns.count if worker.turns is not None else None),
            )
        console.print(workers)
