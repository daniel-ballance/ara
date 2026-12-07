"""`ara bots` CLI subcommands (bots, users, routines, and Slack Socket Mode configuration)."""

from __future__ import annotations

import json
from typing import Annotated, Literal

import typer
from rich.markup import escape
from rich.table import Table

from ara.cli.app import app, console

bots_app = typer.Typer(
    help="Manage personal & shared specialist bots, users, routines, and Slack Socket Mode bridges.",
    no_args_is_help=False,
)
app.add_typer(bots_app, name="bots")


@bots_app.callback(invoke_without_command=True)
def list_bots_cmd(ctx: typer.Context) -> None:
    """List configured Ara personal and specialist bots."""
    if ctx.invoked_subcommand is not None:
        return
    from ara.core.bots.registry import BotRegistry

    bots = BotRegistry().list()
    if not bots:
        console.print("[dim]No bots configured yet. Run `ara bots templates` or `ara bots create`.[/dim]")
        return
    table = Table(title="Configured Ara Bots")
    table.add_column("Handle", style="bold cyan", no_wrap=True)
    table.add_column("Name")
    table.add_column("Kind", style="magenta")
    table.add_column("Owner", style="dim")
    table.add_column("Model", style="green")
    table.add_column("Wake", style="yellow")
    table.add_column("Slack")
    for bot in bots:
        slack_label = (
            "enabled" if (bot.slack.enabled and bot.slack.has_bot_token and bot.slack.has_app_token)
            else ("needs tokens" if bot.slack.enabled else "off")
        )
        table.add_row(
            f"@{bot.handle}",
            bot.display_name,
            bot.kind,
            bot.owner_user_id or "shared",
            bot.model or "(default)",
            bot.wake_policy.mode,
            slack_label,
        )
    console.print(table)


@bots_app.command("templates")
def list_templates_cmd() -> None:
    """List built-in starter templates for personal and specialist bots."""
    from ara.core.bots.models import list_bot_templates

    table = Table(title="Built-in Bot Templates")
    table.add_column("Template", style="bold cyan")
    table.add_column("Kind", style="magenta")
    table.add_column("Default Handle", style="green")
    table.add_column("Description")
    for tpl in list_bot_templates():
        table.add_row(tpl.id, tpl.kind, f"@{tpl.default_handle}", tpl.description)
    console.print(table)


@bots_app.command("create")
def create_bot_cmd(
    handle: Annotated[str, typer.Argument(help="Bot handle (e.g. meals, family, home).")],
    name: Annotated[str | None, typer.Option("--name", "-n", help="Display name.")] = None,
    template: Annotated[str | None, typer.Option("--template", "-t", help="Template: personal, meals, family, home-ops.")] = None,
    kind: Annotated[Literal["personal", "specialist"] | None, typer.Option("--kind", help="personal or specialist.")] = None,
    owner: Annotated[str | None, typer.Option("--owner", help="Owner user id (for personal bots).")] = None,
    members: Annotated[str | None, typer.Option("--members", help="Comma-separated member user ids.")] = None,
    model: Annotated[str | None, typer.Option("--model", "-m", help="Optional model override (provider:model).")] = None,
    agent: Annotated[str, typer.Option("--agent", "-a", help="Agent YAML name (default: bot).")] = "bot",
) -> None:
    """Create a new isolated bot profile."""
    from ara.core.bots.registry import BotRegistry

    member_list = [m.strip() for m in members.split(",") if m.strip()] if members else None
    try:
        bot = BotRegistry().create(
            handle=handle,
            display_name=name,
            template=template,
            kind=kind,
            owner_user_id=owner,
            member_user_ids=member_list,
            model=model,
            agent=agent,
        )
    except ValueError as exc:
        console.print(f"[bold red]{escape(str(exc))}[/bold red]")
        raise typer.Exit(code=1) from None
    console.print(f"[green]Created bot @{escape(bot.handle)}[/green] ({escape(bot.display_name)}) at {escape(bot.path)}")


@bots_app.command("remove")
def remove_bot_cmd(
    handle: Annotated[str, typer.Argument(help="Bot handle or ID to remove from registry.")],
) -> None:
    """Unregister a bot profile (preserves its workspace files on disk)."""
    from ara.core.bots.registry import BotRegistry

    removed = BotRegistry().remove(handle)
    if removed is None:
        console.print(f"[bold red]Bot not found: {escape(handle)}[/bold red]")
        raise typer.Exit(code=1) from None
    console.print(f"[yellow]Removed bot @{escape(removed.handle)} from registry.[/yellow]")


@bots_app.command("users")
def list_users_cmd() -> None:
    """List configured Tailscale/Slack user identities."""
    from ara.core.bots.registry import UserRegistry

    users = UserRegistry().list()
    if not users:
        console.print("[dim]No users configured. Run `ara bots user-add` to map Tailscale/Slack logins.[/dim]")
        return
    table = Table(title="Ara Users")
    table.add_column("ID", style="bold cyan")
    table.add_column("Display Name")
    table.add_column("Role", style="magenta")
    table.add_column("UI Preset", style="green")
    table.add_column("Tailscale Login")
    table.add_column("Slack User ID")
    for u in users:
        table.add_row(u.id, u.display_name, u.role, u.ui_preset, u.tailscale_login or "—", u.slack_user_id or "—")
    console.print(table)


@bots_app.command("user-add")
def add_user_cmd(
    user_id: Annotated[str, typer.Argument(help="Short user id slug.")],
    display_name: Annotated[str, typer.Option("--name", "-n", help="Human display name.")],
    tailscale_login: Annotated[str | None, typer.Option("--tailscale", help="Tailscale login email.")] = None,
    slack_user_id: Annotated[str | None, typer.Option("--slack", help="Slack member ID (e.g. U01234567).")] = None,
    ui_preset: Annotated[Literal["workbench", "consumer"], typer.Option("--ui", help="Default UI preset.")] = "consumer",
    role: Annotated[Literal["admin", "member"], typer.Option("--role", help="admin or member.")] = "member",
) -> None:
    """Add or update a user identity mapping."""
    from ara.core.bots.registry import UserRegistry

    user = UserRegistry().upsert(
        user_id=user_id,
        display_name=display_name,
        tailscale_login=tailscale_login,
        slack_user_id=slack_user_id,
        ui_preset=ui_preset,
        role=role,
    )
    console.print(f"[green]Saved user {escape(user.id)}[/green] ({escape(user.display_name)}, {user.role}/{user.ui_preset})")


@bots_app.command("slack-manifest")
def slack_manifest_cmd(
    handle: Annotated[str, typer.Argument(help="Bot handle or ID.")],
) -> None:
    """Print a ready-to-paste Slack Socket Mode App Manifest JSON for a bot."""
    from ara.core.bots.registry import BotRegistry
    from ara.core.slack.manifest import generate_slack_manifest

    bot = BotRegistry().get(handle)
    if bot is None:
        console.print(f"[bold red]Bot not found: {escape(handle)}[/bold red]")
        raise typer.Exit(code=1) from None
    console.print_json(json.dumps(generate_slack_manifest(bot), indent=2))


@bots_app.command("slack-configure")
def slack_configure_cmd(
    handle: Annotated[str, typer.Argument(help="Bot handle or ID.")],
    enable: Annotated[bool | None, typer.Option("--enable/--disable", help="Enable or disable Slack bridge.")] = None,
    channels: Annotated[str | None, typer.Option("--channels", help="Comma-separated Slack channel IDs.")] = None,
    allowed_users: Annotated[str | None, typer.Option("--allowed-users", help="Comma-separated allowed Slack user IDs.")] = None,
    flat_dm: Annotated[bool | None, typer.Option("--flat-dm/--threaded-dm", help="Flat DM timeline vs threaded DMs.")] = None,
    prompt_tokens: Annotated[bool, typer.Option("--tokens", help="Prompt interactively (hidden) for xoxb-/xapp- tokens.")] = False,
) -> None:
    """Configure Slack Socket Mode settings and store tokens securely at 0600."""
    from ara.core.bots.registry import BotRegistry

    registry = BotRegistry()
    bot = registry.get(handle)
    if bot is None:
        console.print(f"[bold red]Bot not found: {escape(handle)}[/bold red]")
        raise typer.Exit(code=1) from None

    if prompt_tokens:
        bot_tok = typer.prompt("Slack Bot Token (xoxb-..., blank to keep)", default="", hide_input=True)
        app_tok = typer.prompt("Slack App-Level Token (xapp-..., blank to keep)", default="", hide_input=True)
        registry.write_slack_secrets(bot, bot_token=bot_tok or None, app_token=app_tok or None)

    patch: dict[str, object] = {}
    if enable is not None:
        patch["enabled"] = enable
    if channels is not None:
        patch["channel_ids"] = [c.strip() for c in channels.split(",") if c.strip()]
    if allowed_users is not None:
        patch["allowed_slack_user_ids"] = [u.strip() for u in allowed_users.split(",") if u.strip()]
    if flat_dm is not None:
        patch["flat_dm_timeline"] = flat_dm
    updated = registry.update(bot.id, slack=bot.slack.model_copy(update=patch))
    console.print(
        f"[green]Updated Slack config for @{escape(updated.handle)}[/green] "
        f"(enabled={updated.slack.enabled}, tokens={'set' if (updated.slack.has_bot_token and updated.slack.has_app_token) else 'missing'})"
    )
