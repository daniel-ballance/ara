"""Core `ara` extension (`/plugins`, `/trust`, `/canvas`, `/perf`) and the deferred `ara-extensions` help capability."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

lazy from a2ui.builder.core.base_node import ComponentBuilderNode

from ara.core.a2ui import ActionEvent, ui
from ara.core.canvas import CanvasError
from ara.core.plugins import Extension, Host
from ara.plugin_config import set_plugin_enabled
from ara.telemetry import telemetry_status
from ara.trust import trust_workspace

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


class BuiltinExtension:
    """Builds the reserved core `ara` extension and the deferred extension-authoring capability."""

    def __init__(self, rt: AraRuntime) -> None:
        self._rt = rt

    def build_core_extension(self) -> Extension[Any]:
        """Built-in reserved `ara` extension owning `/perf`, `/plugins`, and `/trust`."""
        rt = self._rt
        ext: Extension[Any] = Extension(
            name="ara",
            description="Core Ara management commands (/plugins, /perf, /trust)",
        )

        @ext.command("/perf", "Show recent runtime performance")
        async def _cmd_perf(host: Host[Any], arg: str) -> None:
            await self.perf_command(host, arg)

        async def _render_plugins_card(host: Host[Any]) -> None:
            gen = rt.plugins.current
            rows: list[list[str]] = []
            for summary in gen.summaries():
                cmds = ", ".join(summary.commands) or "—"
                rows.append([summary.name, summary.source or "builtin", cmds, summary.description or "—"])

            children: list[ComponentBuilderNode] = [
                ui.Text(text="### Core Extensions"),
            ]
            if rows:
                header = "| Extension | Source | Commands | Description |\n| --- | --- | --- | --- |"
                body_lines = [
                    "| " + " | ".join(cell.replace("|", "\\|").replace("\r", " ").replace("\n", " ") for cell in row) + " |"
                    for row in rows
                ]
                children.append(ui.Text(text="\n".join([header, *body_lines])))
            else:
                children.append(ui.Text(text="No core extensions loaded."))

            if gen.prompts:
                prompt_list = ", ".join(f"`/{n}`" for n in sorted(gen.prompts))
                children.append(ui.Text(text=f"**Prompts:** {prompt_list}", variant="caption"))

            if gen.errors:
                err_lines = "\n".join(f"- `{e.source}`: {e.error}" for e in gen.errors)
                children.append(ui.Text(text=f"> **Load errors**\n>\n{err_lines}"))

            if gen.untrusted_workspace and gen.untrusted_items:
                preview = ", ".join(gen.untrusted_items[:8])
                if len(gen.untrusted_items) > 8:
                    preview += f" (+{len(gen.untrusted_items) - 8} more)"
                children.append(
                    ui.Text(
                        text=(
                            f"> **Untrusted project items gated in `{host.project_dir.name}`:** {preview}. "
                            "Run `/trust` or `ara trust` to approve project plugins, MCP, TUI, and Web code."
                        )
                    )
                )

            buttons: list[ComponentBuilderNode] = [
                ui.Button(
                    child=ui.Text(text="Reload"),
                    variant="primary",
                    action=ui.Action(event=ui.ActionEvent(name="reload", user_message="Reload extensions")),
                )
            ]
            if gen.untrusted_workspace and gen.untrusted_items:
                buttons.append(
                    ui.Button(
                        child=ui.Text(text="Trust workspace"),
                        action=ui.Action(event=ui.ActionEvent(name="trust", user_message="Trust workspace")),
                    )
                )
            for summary in gen.summaries():
                if summary.name in ("ara", "mcp"):
                    continue
                buttons.append(
                    ui.Button(
                        child=ui.Text(text=f"Disable {summary.name}"),
                        action=ui.Action(
                            event=ui.ActionEvent(
                                name="disable",
                                context={"name": summary.name},
                                user_message=f"Disable {summary.name}",
                            )
                        ),
                    )
                )
            children.append(ui.Divider())
            children.append(ui.Row(children=buttons))

            await host.surface(
                "plugins",
                title="Core Extensions",
                root=ui.Card(child=ui.Column(children=children)),
                target="canvas",
                size="wide",
                replace=True,
                reveal_hint="user",
            )

        @ext.command("/plugins", "Inspect and manage loaded extensions, prompts, and trust")
        async def _cmd_plugins(host: Host[Any], arg: str) -> None:
            parts = arg.strip().split()
            if len(parts) >= 2 and parts[0].lower() in ("enable", "disable"):
                target = parts[1]
                enabling = parts[0].lower() == "enable"
                if target == "ara":
                    await host.notify("Cannot disable core extension 'ara'.", level="warning")
                    return
                _written, warn = set_plugin_enabled(
                    target, enabling, project_dir=host.project_dir
                )
                if warn:
                    await host.notify(warn, level="warning")
                await rt.request_reload()
                await host.notify(
                    f"{'Enabled' if enabling else 'Disabled'} extension {target!r}.", level="info"
                )
                await _render_plugins_card(host)
                return
            await _render_plugins_card(host)

        @ext.command("/trust", "Approve project-local extensions, MCP, TUI, and Web code for this workspace")
        async def _cmd_trust(host: Host[Any], _arg: str) -> None:
            if not rt._allow_extensions:
                await host.notify("Read-only agent cannot load project extensions.", level="warning")
                return
            trust_workspace(host.project_dir)
            await rt.request_reload()
            await host.notify(
                f"Trusted workspace {host.project_dir} (plugins, MCP, TUI, Web).", level="info"
            )
            await _render_plugins_card(host)

        @ext.action("reload")
        async def _act_reload(host: Host[Any], _event: ActionEvent) -> None:
            res = await rt.request_reload()
            if res.errors:
                await host.notify(
                    f"Reloaded with {len(res.errors)} error(s): {res.errors[0].error}",
                    level="warning",
                )
            else:
                await host.notify(f"Reloaded extensions ({len(res.loaded)} loaded).", level="info")
            await _render_plugins_card(host)

        @ext.action("trust")
        async def _act_trust(host: Host[Any], _event: ActionEvent) -> None:
            await _cmd_trust(host, "")

        @ext.action("disable")
        async def _act_disable(host: Host[Any], event: ActionEvent) -> None:
            target = str(event.context.get("name") or "").strip()
            if not target or target == "ara":
                return
            _written, warn = set_plugin_enabled(target, False, project_dir=host.project_dir)
            if warn:
                await host.notify(warn, level="warning")
            await rt.request_reload()
            await host.notify(f"Disabled extension {target!r}.", level="info")
            await _render_plugins_card(host)

        @ext.action("enable")
        async def _act_enable(host: Host[Any], event: ActionEvent) -> None:
            target = str(event.context.get("name") or "").strip()
            if not target:
                return
            _written, warn = set_plugin_enabled(target, True, project_dir=host.project_dir)
            if warn:
                await host.notify(warn, level="warning")
            await rt.request_reload()
            await host.notify(f"Enabled extension {target!r}.", level="info")
            await _render_plugins_card(host)

        @ext.command(
            "/canvas",
            "List, open, or save reusable Canvas templates (`/canvas templates`, `/canvas open <name>`, `/canvas save <name>`)",
        )
        async def _cmd_canvas(host: Host[Any], arg: str) -> None:
            import shlex

            try:
                parts = shlex.split(arg.strip())
            except ValueError as exc:
                await host.notify(f"Invalid `/canvas` arguments: {exc}", level="warning")
                return

            tid = host.thread_id or rt._thread_id
            if not parts or parts[0].lower() in ("list", "templates", "ls"):
                templates, errors = rt.list_canvas_templates()
                if not templates and not errors:
                    await host.notify(
                        "No Canvas templates found in `.ara/canvases/`, `~/.ara/canvases/`, or installed packages. "
                        "Use `/canvas save <name>` to save the current Canvas.",
                        level="info",
                    )
                    return
                lines = [
                    f"- `{t.name}` — {t.title} ({t.tile_count} tile{'s' if t.tile_count != 1 else ''}, {t.source}"
                    + (", ready out-of-box" if t.ready_out_of_box else ", requires inputs")
                    + ")"
                    for t in templates
                ]
                msg = "Canvas templates:\n" + "\n".join(lines)
                if errors:
                    msg += f"\n({len(errors)} invalid template file(s); run `ara pkg check` for details.)"
                await host.notify(msg, level="info")
                return

            sub = parts[0].lower()
            if sub in ("open", "apply", "load") and len(parts) >= 2:
                tpl_name = parts[1]
                mode_arg: Literal["replace", "append", "new_page"] | None = None
                if "--new-page" in parts[2:]:
                    mode_arg = "new_page"
                elif "--append" in parts[2:]:
                    mode_arg = "append"
                elif "--replace" in parts[2:]:
                    mode_arg = "replace"
                try:
                    _commit, created, loaded = await rt.apply_canvas_template(
                        tid,
                        name=tpl_name,
                        actor="user",
                        mode=mode_arg,
                        reveal_hint="user",
                    )
                except CanvasError as exc:
                    await host.notify(exc.message, level="warning")
                    return
                await host.notify(
                    f"Opened Canvas template `{loaded.spec.name}` ({len(created)} tile{'s' if len(created) != 1 else ''}).",
                    level="info",
                )
                return

            if sub == "pages":
                state = rt.get_surface_state(tid, create_cache=False)
                lines = [
                    f"- `{p.id}` — {p.title} ({len(p.order)} tile{'s' if len(p.order) != 1 else ''})"
                    for p in state.layout.pages
                ]
                await host.notify("Canvas pages:\n" + "\n".join(lines), level="info")
                return

            if sub == "page" and len(parts) >= 2:
                page_op = parts[1].lower()
                try:
                    if page_op in ("new", "add", "create") and len(parts) >= 3:
                        title_str = " ".join(parts[2:])
                        _commit, page = await rt.user_create_canvas_page(
                            tid, title=title_str, via_active_stream=True
                        )
                        await host.notify(f"Created Canvas page `{page.id}` ({page.title}).", level="info")
                        return
                    if page_op == "rename" and len(parts) >= 4:
                        pid = parts[2]
                        title_str = " ".join(parts[3:])
                        _commit, page = await rt.user_rename_canvas_page(
                            tid, page_id=pid, title=title_str, via_active_stream=True
                        )
                        await host.notify(f"Renamed Canvas page `{page.id}` to {page.title!r}.", level="info")
                        return
                    if page_op in ("rm", "remove", "delete") and len(parts) >= 3:
                        pid = parts[2]
                        await rt.user_remove_canvas_page(tid, page_id=pid, via_active_stream=True)
                        await host.notify(f"Removed Canvas page `{pid}`.", level="info")
                        return
                except CanvasError as exc:
                    await host.notify(exc.message, level="warning")
                    return
                await host.notify(
                    "Usage: `/canvas pages` | `/canvas page new <title>` | `/canvas page rename <id> <title>` | `/canvas page rm <id>`",
                    level="info",
                )
                return

            if sub == "save" and len(parts) >= 2:
                tpl_name = parts[1]
                flags = set(parts[2:])
                scope: Literal["workspace", "user"] = "user" if "--user" in flags else "workspace"
                include_data = "--no-data" not in flags
                overwrite = "--overwrite" in flags or "-f" in flags
                try:
                    saved = await rt.save_canvas_template(
                        tid,
                        name=tpl_name,
                        scope=scope,
                        include_data=include_data,
                        overwrite=overwrite,
                    )
                except CanvasError as exc:
                    await host.notify(exc.message, level="warning")
                    return
                await host.notify(
                    f"Saved Canvas template `{saved['name']}` ({saved['tileCount']} tile(s)) to {saved['path']}.",
                    level="info",
                )
                return

            await host.notify(
                "Usage: `/canvas templates` | `/canvas open <name> [--new-page|--append|--replace]` | "
                "`/canvas save <name> [--user] [--no-data] [--overwrite]` | `/canvas pages` | `/canvas page new <title>`",
                level="info",
            )

        return ext

    def build_extension_help_capability(self) -> Any:
        """Deferred `ara-extensions` capability (zero turn-0 schema cost) for agent rt-extension."""
        from pydantic_ai.capabilities import Capability

        rt = self._rt
        instructions = (
            "Ara Extension Authoring Guide:\n"
            "- Core plugins (UI-free Python): place `.py` files in `.ara/plugins/` (workspace, requires `ara trust`) "
            "or `~/.ara/plugins/` (user). Export `ext = Extension(description=..., config=MyBaseModel)` "
            "(or `create_extension()` or a single `AbstractCapability` subclass).\n"
            "- Decorators on `ext`: `@ext.tool`, `@ext.tool_plain`, `@ext.instructions`, `@ext.hooks.on.<hook>`, "
            "`ext.use(cap_or_factory)`, `@ext.command('/name', 'desc')` `(host, arg)`, "
            "`@ext.action('id')` `(host, event)`, `@ext.status` `(host)` -> `list[StatusChip]`, "
            "`@ext.lifespan` `(host)` async generator.\n"
            "- Inside tools use `host = ext.host(ctx)`. Host provides `project_dir`, `workspace_dir`, "
            "`thread_id`, `config`, `state`, `surface(local_id, root=ui.Card(child=ui.Column(children=[...])), data_model=..., "
            "title=..., target='inline'|'canvas', size='compact'|'normal'|'wide', reveal_hint=...)`, "
            "`update_components(...)`, `update_data_model(...)`, `delete_surface(...)`, "
            "`notify(...)`, `refresh_status()`, `ask_user(...)`, `send_prompt(...)`, `request_reload()`.\n"
            "- Unified themes: place a single `.toml` file in `.ara/themes/<slug>.toml` (workspace) or `~/.ara/themes/<slug>.toml` (user); "
            "built-ins `ara`, `t3-slate`, `omarchy`, `paper` are reserved and all color values must be `#RGB`, `#RRGGBB`, or `#RRGGBBAA`.\n"
            "  Prefer defining BOTH `[dark]` and `[light]` palette tables in the same `.toml` file so one theme adapts cleanly to System/Light/Dark "
            "(do NOT split light and dark into two separate `.toml` files). Allowed palette keys inside `[dark]` / `[light]`: "
            "`background`, `surface`, `panel`, `foreground`, `primary`, `secondary`, `accent`, `accent_ink`, `success`, `warning`, `error`, `code_bg` "
            "(top-level metadata: `name`, `label`). Single-mode themes (`[dark]` alone, `[light]` alone, or flat keys with `dark = true|false`) also work.\n"
            "- TUI customizations: `.ara/tui/*.{py,tcss}` (`A2UI_COMPONENTS`, `THEMES`, `CSS`, `KEYBINDINGS`, `setup(app)`).\n"
            "- Web customizations: `.ara/web/*.{css,js,mjs}` (`export function activate(api) { ... }` with `registerComponent`, `registerCommand`, `onEvent`, `runCommand`, `sendPrompt`, `toast`).\n"
            "- Packages & validation via shell: `ara pkg check [path] --json`, `ara pkg list --json`, "
            "`ara pkg install <spec> [-e]`, `ara pkg enable|disable <name> [--workspace]`, `ara trust`.\n"
            "- After writing or editing an extension, run `ara pkg check --json` to verify syntax and tool collisions, "
            "then call `reload_extensions()` to activate changes."
        )

        async def reload_extensions() -> dict[str, Any]:
            """Hot-reload Ara core extensions, prompts, themes, and web/TUI assets."""
            res = await rt.request_reload()
            return res.model_dump(mode="json")

        return Capability(
            id="ara-extensions",
            description="Author, validate, and hot-reload Ara extensions, themes, and interface customizations.",
            instructions=instructions,
            tools=[reload_extensions],
            defer_loading=True,
        )

    async def perf_command(self, host: Host[Any], arg: str) -> None:
        from ara.perf_summary import PerfQuery, from_sample, summarize

        rt = self._rt
        sub = arg.strip().lower()
        if sub not in ("", "slow"):
            await host.notify("Usage: /perf [slow]")
            return

        snapshot = rt.perf.snapshot()
        status = telemetry_status()
        summary = summarize(
            (from_sample(sample, service=status["service_name"]) for sample in rt.perf.recent()),
            (), query=PerfQuery(), viewer_url=status["viewer_url"],
        )
        lines = [f"Recent measured turns: {summary.turns.count} · Active turns: {snapshot.active_turns}"]
        if not summary.turns.count:
            lines.append("No measured turns yet." if snapshot.enabled else "Local performance collection is disabled.")
        elif sub == "slow":
            for turn in summary.slowest:
                target = " / ".join(part for part in (turn.service, turn.agent, turn.model) if part)
                lines.append(
                    f"{turn.duration_ms:.1f} ms · {target} · run {turn.run_id or '—'} · thread {turn.thread_id or '—'}"
                )
                if turn.trace_url:
                    lines.append(turn.trace_url)
        else:
            lines.append("Outcomes: " + ", ".join(f"{key} {n}" for key, n in summary.turns.outcomes.items()))
            for key, label in (("duration_ms", "Duration"), ("ttft_ms", "TTFT")):
                data = summary.turns.metrics[key]
                p50 = "—" if data.p50 is None else f"{data.p50:.1f} ms"
                p95 = "—" if data.p95 is None else f"{data.p95:.1f} ms"
                lines.append(f"{label}: P50 {p50} · P95 {p95} (n={data.n})")
        if not snapshot.enabled:
            lines.append(
                "Set ARA_OTEL_PERF_LOCAL=true or [telemetry] perf_local=true and restart Ara "
                "to collect subsequent turns."
            )
        await host.notify("\n".join(lines))
