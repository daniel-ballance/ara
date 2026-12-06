"""`ara pkg` CLI subcommands for Ara's user-level uv overlay and extension checks."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from rich.table import Table

from ara.cli.app import app, console

pkg_app = typer.Typer(
    name="pkg",
    help="Install, inspect, enable, disable, and check Ara extension packages.",
    no_args_is_help=True,
)
app.add_typer(pkg_app, name="pkg")


@pkg_app.command("install")
def pkg_install(
    spec: Annotated[str, typer.Argument(help="Package spec, local path, wheel, or git URL.")],
    editable: Annotated[
        bool,
        typer.Option("-e", "--editable", help="Install a local package in editable mode."),
    ] = False,
    offline: Annotated[
        bool,
        typer.Option("--offline", help="Run uv offline without network access."),
    ] = False,
) -> None:
    """Install a Python package into Ara's user-level uv overlay."""
    from ara.packages import install_package

    res = install_package(spec, editable=editable, cwd=Path.cwd(), offline=offline)
    if res.stdout.strip():
        console.print(res.stdout.strip())
    if not res.ok:
        if res.stderr.strip():
            console.print(f"[bold red]{res.stderr.strip()}[/bold red]")
        raise typer.Exit(code=res.returncode or 1)
    console.print(f"[bold green]Installed[/bold green] {spec} into Ara overlay.")


@pkg_app.command("remove")
def pkg_remove(
    name: Annotated[str, typer.Argument(help="Distribution name to remove from the overlay.")],
    offline: Annotated[
        bool,
        typer.Option("--offline", help="Run uv offline without network access."),
    ] = False,
) -> None:
    """Remove an installed package from Ara's user-level uv overlay."""
    from ara.packages import remove_package

    res = remove_package(name, offline=offline)
    if res.stdout.strip():
        console.print(res.stdout.strip())
    if not res.ok:
        if res.stderr.strip():
            console.print(f"[bold red]{res.stderr.strip()}[/bold red]")
        raise typer.Exit(code=res.returncode or 1)
    console.print(f"[bold green]Removed[/bold green] {name} from Ara overlay.")


@pkg_app.command("update")
def pkg_update(
    name: Annotated[
        str | None,
        typer.Argument(help="Optional package name to upgrade (defaults to all overlay packages)."),
    ] = None,
    offline: Annotated[
        bool,
        typer.Option("--offline", help="Run uv offline without network access."),
    ] = False,
) -> None:
    """Upgrade one or all packages in Ara's user-level uv overlay."""
    from ara.packages import update_package

    res = update_package(name, offline=offline)
    if res.stdout.strip():
        console.print(res.stdout.strip())
    if not res.ok:
        if res.stderr.strip():
            console.print(f"[bold red]{res.stderr.strip()}[/bold red]")
        raise typer.Exit(code=res.returncode or 1)
    console.print(f"[bold green]Updated[/bold green] {name or 'all overlay packages'}.")


@pkg_app.command("list")
def pkg_list(
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Print machine-readable JSON."),
    ] = False,
) -> None:
    """List installed Ara extension packages and entry points."""
    import json

    from ara.packages import list_installed_packages

    pkgs = list_installed_packages(Path.cwd())
    if json_output:
        typer.echo(json.dumps([p.to_dict() for p in pkgs], indent=2))
        return

    if not pkgs:
        console.print("[dim]No Ara extension packages installed.[/dim]")
        return

    table = Table(title="Ara Extension Packages")
    table.add_column("Package", style="bold cyan")
    table.add_column("Version")
    table.add_column("Location")
    table.add_column("Status")
    table.add_column("Entry Points")
    for p in pkgs:
        eps = [
            *(f"plugin:{x}" for x in p.plugins),
            *(f"tui:{x}" for x in p.tui),
            *(f"resources:{x}" for x in p.resources),
        ]
        table.add_row(
            p.name,
            p.version,
            "overlay" if p.in_overlay else "host",
            "[green]enabled[/green]" if p.enabled else "[yellow]disabled[/yellow]",
            ", ".join(eps) or "—",
        )
    console.print(table)


@pkg_app.command("enable")
def pkg_enable(
    name: Annotated[str, typer.Argument(help="Extension name to enable.")],
    workspace: Annotated[
        bool,
        typer.Option("--workspace", help="Write toggle to `<cwd>/.ara.toml` instead of user config."),
    ] = False,
) -> None:
    """Enable an extension in user or workspace config."""
    from ara.plugin_config import set_plugin_enabled

    written, warn = set_plugin_enabled(
        name, True, workspace_scope=workspace, project_dir=Path.cwd()
    )
    console.print(f"[bold green]Enabled[/bold green] {name!r} in {written}")
    if warn:
        console.print(f"[yellow]Warning:[/yellow] {warn}")


@pkg_app.command("disable")
def pkg_disable(
    name: Annotated[str, typer.Argument(help="Extension name to disable.")],
    workspace: Annotated[
        bool,
        typer.Option("--workspace", help="Write toggle to `<cwd>/.ara.toml` instead of user config."),
    ] = False,
) -> None:
    """Disable an extension in user or workspace config (disabled plugins are never imported)."""
    from ara.plugin_config import set_plugin_enabled

    if name == "ara":
        console.print("[bold red]Cannot disable reserved core extension 'ara'.[/bold red]")
        raise typer.Exit(code=1)
    written, warn = set_plugin_enabled(
        name, False, workspace_scope=workspace, project_dir=Path.cwd()
    )
    console.print(f"[yellow]Disabled[/yellow] {name!r} in {written}")
    if warn:
        console.print(f"[yellow]Warning:[/yellow] {warn}")


@pkg_app.command("check")
def pkg_check(
    path: Annotated[
        Path | None,
        typer.Argument(help="Optional specific plugin file or directory to validate."),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Print machine-readable JSON validation report."),
    ] = False,
) -> None:
    """Validate extensions in an isolated Python subprocess (without starting lifespans)."""
    import json

    from ara.packages import check_extensions_isolated

    report = check_extensions_isolated(Path.cwd(), target_path=path)
    if json_output:
        typer.echo(json.dumps(report, indent=2))
    else:
        loaded = report.get("loaded") or []
        canvas_templates = report.get("canvas_templates") or []
        errors = report.get("errors") or []
        console.print(f"Loaded extensions: {', '.join(loaded) or 'none'}")
        if canvas_templates:
            console.print(f"Canvas templates: {', '.join(canvas_templates)}")
        if report.get("untrusted_workspace") and report.get("untrusted_items"):
            console.print(
                f"[yellow]Untrusted project items:[/yellow] {', '.join(report['untrusted_items'])}"
            )
        for err in errors:
            console.print(f"[bold red]Error ({err.get('source', '?')}):[/bold red] {err.get('error', '')}")
        if report.get("ok"):
            console.print("[bold green]All extensions passed validation.[/bold green]")
    if not report.get("ok"):
        raise typer.Exit(code=1)
