"""UI-framework-free MCP 2.0 Core Extension (`create_mcp_extension` / `AraMCPPlugin`).

Discovers MCP servers from `~/.config/ara/mcp.json` (always trusted) and
`<workspace>/.mcp.json` (gated via `ara.trust.is_project_mcp_trusted`), and
wires all four MCP 2.0 extension shims cleanly through the public `Extension`
and `Host` APIs (zero `ag_ui.core` imports, zero private `runtime._*` access,
zero eager `fastmcp` imports when no MCP servers are configured).
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import logging
import re
from collections import deque
from collections.abc import AsyncIterator, Sequence
from typing import Any, Literal

from pydantic import BaseModel, Field
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.toolsets import ToolsetTool
from pydantic_core import to_json

from ara.core.a2ui import ActionEvent, StatusChip, ui
from ara.core.mcp_config import (
    MCPServerConfig,
    _sanitize_mcp_target,
    has_untrusted_project_mcp,
    list_mcp_server_entries,
    load_mcp_server_configs,
    servers_fingerprint,
    set_mcp_server_enabled,
)
from ara.core.mcp_connection import _ServerConnection
from ara.core.mcp_toolset import (
    _DIRECT_CANVAS_MCP_CALL,
    _make_direct_run_ctx,
    _match_task_tool_name,
    _MCPCapability,
    _PersistentMCPToolset,
)
from ara.core.plugins import Extension, Host
from ara.telemetry import reset_thread_id_context, set_thread_id_context
from ara.trust import trust_project_mcp

logger = logging.getLogger("ara.mcp.plugin")


class _RecentEventRecord(BaseModel):
    server: str
    event_name: str
    event_id: str
    data: dict[str, Any] = Field(default_factory=dict)


def _md_escape_inline(text: str) -> str:
    """Escape untrusted remote MCP text before interpolating into Markdown."""
    cleaned = str(text).replace("\r", " ").replace("\n", " ")
    for ch in ("\\", "`", "*", "_", "[", "]", "<", ">", "|"):
        cleaned = cleaned.replace(ch, f"\\{ch}")
    return cleaned


def _task_surface_id(server_name: str, correlation_id: str) -> str:
    raw = f"{server_name}-{correlation_id}"
    slug = re.sub(r"[^A-Za-z0-9_.-]", "-", raw)[:64]
    if slug != raw:
        digest = hashlib.sha256(to_json([server_name, correlation_id])).hexdigest()[:12]
        slug = f"{slug}-{digest}"
    return f"task-{slug}"


class _MCPState:
    """Runtime-scoped state held inside the MCP extension's `@ext.lifespan`."""

    def __init__(
        self,
        host: Host[Any],
        servers: Sequence[MCPServerConfig],
        *,
        untrusted_project_file: bool,
    ) -> None:
        self.host = host
        self.configs = list(servers)
        self.untrusted_project_file = untrusted_project_file
        prefix_tools = len(self.configs) > 1
        self.connections: dict[str, _ServerConnection] = {
            cfg.name: _ServerConnection(cfg, self, prefix_tools=prefix_tools)
            for cfg in self.configs
        }
        self.recent_events: deque[_RecentEventRecord] = deque(maxlen=50)
        self.task_threads: dict[tuple[str, str], str] = {}
        self.completed_tasks: set[tuple[str, str]] = set()
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self.tool_call_observer: Any = None
        self.capability: _MCPCapability | None = (
            _MCPCapability(state=self) if self.connections else None
        )

    def status_snapshot(self) -> list[dict[str, Any]]:
        """Return a serializable status snapshot for all configured MCP connections."""
        rows: list[dict[str, Any]] = []
        for name, conn in self.connections.items():
            state_label = (
                "connected"
                if conn.connected
                else (f"error: {conn.last_error}" if conn.last_error else "lazy")
            )
            rows.append(
                {
                    "name": name,
                    "connected": conn.connected,
                    "state": state_label,
                    "last_error": conn.last_error,
                    "pending_count": conn.pending_count,
                    "events": list(conn.config.events),
                    "transport": conn.transport_kind,
                }
            )
        return rows

    async def resolve_tool(
        self, tool_spec: str
    ) -> tuple[_ServerConnection, str, ToolsetTool[Any], Any] | None:
        """Resolve a Canvas binding tool spec across connected MCP servers."""
        from ara.core.canvas_bindings import ResolvedMCPToolInfo, tool_name_matches

        ctx = _make_direct_run_ctx()
        for srv_name, conn in self.connections.items():
            if not await conn.ensure_connected() or conn.toolset is None:
                continue
            try:
                tools = await conn.toolset.get_tools(ctx)
            except Exception:
                continue
            for exposed_name, tool in tools.items():
                raw_name = conn.raw_tool_name(exposed_name)
                if tool_name_matches(
                    tool_spec,
                    server_name=srv_name,
                    raw_tool_name=raw_name,
                    exposed_name=exposed_name,
                ):
                    meta = tool.tool_def.metadata or {}
                    annotations = meta.get("annotations") if isinstance(meta, dict) else None
                    ann_dict = dict(annotations) if isinstance(annotations, dict) else {}
                    info = ResolvedMCPToolInfo(
                        server_name=srv_name,
                        raw_tool_name=raw_name,
                        exposed_name=exposed_name,
                        title=str(ann_dict["title"]) if ann_dict.get("title") else None,
                        read_only=bool(ann_dict.get("readOnlyHint") is True),
                        destructive=bool(ann_dict.get("destructiveHint") is True),
                        annotations=ann_dict,
                    )
                    return conn, exposed_name, tool, info
        return None

    async def invoke_tool_direct(
        self,
        tool_spec: str,
        args: dict[str, Any],
        *,
        thread_id: str,
    ) -> Any:
        """Invoke a connected MCP tool directly (0 LLM tokens) through `_PersistentMCPToolset`."""
        resolved = await self.resolve_tool(tool_spec)
        if resolved is None:
            raise LookupError(f"MCP tool {tool_spec!r} is not connected.")
        conn, exposed_name, tool, _info = resolved
        ctx = _make_direct_run_ctx()
        tok_tid = set_thread_id_context(thread_id)
        tok_direct = _DIRECT_CANVAS_MCP_CALL.set(True)
        try:
            return await _PersistentMCPToolset(conn, self).call_tool(
                exposed_name, dict(args), ctx, tool
            )
        finally:
            _DIRECT_CANVAS_MCP_CALL.reset(tok_direct)
            reset_thread_id_context(tok_tid)

    def has_pending_work(self) -> bool:
        """Return True while background MCP `fire_and_wake` jobs or state tasks are active."""
        return bool(self._bg_tasks) or any(
            conn.pending_count > 0 for conn in self.connections.values()
        )

    def spawn_task(self, coro: Any) -> None:
        try:
            task = asyncio.create_task(coro, context=contextvars.Context())
        except RuntimeError:
            coro.close()
            return
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def schedule_status_refresh(self) -> None:
        self.spawn_task(self.host.refresh_status())

    async def aclose(self) -> None:
        for task in list(self._bg_tasks):
            task.cancel()
        if self._bg_tasks:
            await asyncio.gather(*self._bg_tasks, return_exceptions=True)
        self._bg_tasks.clear()
        for conn in self.connections.values():
            try:
                await conn.aclose()
            except Exception:
                pass

    async def _prune_completed_task_tiles(self, thread_id: str | None, *, keep: int = 8) -> None:
        """Keep at most `keep` completed MCP task tiles so background jobs never fill the 24-tile cap."""
        completed_list = getattr(self, "_completed_task_surface_ids", None)
        if completed_list is None:
            completed_list = []
            self._completed_task_surface_ids: list[tuple[str, str | None]] = completed_list
        while len(completed_list) > keep:
            old_local_id, old_tid = completed_list.pop(0)
            try:
                await self.host.remove_surface(old_local_id, thread_id=old_tid)
            except Exception:
                pass

    async def emit_task_started(
        self,
        server_name: str,
        *,
        tool_name: str,
        handle: dict[str, Any],
        thread_id: str | None,
    ) -> None:
        from ara.core.canvas import CanvasError

        corr = str(handle.get("correlation_id") or handle.get("task_id") or "job")
        await self._prune_completed_task_tiles(thread_id, keep=7)
        try:
            await self.host.surface(
                _task_surface_id(server_name, corr),
                title=f"MCP Task · {server_name}/{tool_name}",
                root=ui.Card(
                    child=ui.Column(
                        children=[
                            ui.Text(text=f"### MCP Task · `{server_name}/{tool_name}`"),
                            ui.Text(text=f"**Status:** running (`{corr}`) — waiting for push event"),
                            ui.Text(
                                text=f"- **server:** `{server_name}`\n- **correlation_id:** `{corr}`",
                                variant="caption",
                            ),
                        ]
                    )
                ),
                data_model={
                    "server": server_name,
                    "tool": tool_name,
                    "correlation_id": corr,
                    "status": "running",
                },
                target="canvas",
                size="compact",
                replace=True,
                reveal_hint="auto",
                thread_id=thread_id,
            )
        except (CanvasError, ValueError) as exc:
            logger.warning("Skipping MCP task start tile: %s", exc)
        await self.host.refresh_status()

    def on_push_event(self, server_name: str, event_name: str, occ: Any) -> None:
        data = dict(getattr(occ, "data", {}) or {})
        event_id = str(getattr(occ, "event_id", ""))
        self.recent_events.append(
            _RecentEventRecord(
                server=server_name,
                event_name=event_name,
                event_id=event_id,
                data=data,
            )
        )

    def on_task_wake(self, server_name: str, occ: Any) -> None:
        data = dict(getattr(occ, "data", {}) or {})
        corr = str(
            data.get("job_id")
            or data.get("correlation_id")
            or getattr(occ, "event_id", "job")
        )
        status = str(data.get("status") or "completed")
        summary = str(data.get("summary") or data.get("error") or status)
        self.completed_tasks.add((server_name, corr))
        origin_thread = self.task_threads.pop((server_name, corr), None)
        self.spawn_task(
            self._deliver_task_completion(
                server_name=server_name,
                corr=corr,
                status=status,
                summary=summary,
                data=data,
                origin_thread=origin_thread,
            )
        )

    async def _deliver_task_completion(
        self,
        *,
        server_name: str,
        corr: str,
        status: str,
        summary: str,
        data: dict[str, Any],
        origin_thread: str | None,
    ) -> None:
        from ara.core.canvas import CanvasError

        # Bound entries so large MCP task payloads never exceed 128 KiB or block auto-wake.
        compact_items: dict[str, str] = {}
        for idx, (k, v) in enumerate(data.items()):
            if v is None or idx >= 20:
                continue
            s = str(v)
            compact_items[str(k)] = s if len(s) <= 256 else s[:253] + "..."
        detail_lines = [
            f"- **{_md_escape_inline(k)}:** {_md_escape_inline(v)}"
            for k, v in compact_items.items()
        ]
        children: list[Any] = [
            ui.Text(text=f"### MCP Task · {_md_escape_inline(server_name)} ({_md_escape_inline(status)})"),
            ui.Text(text=f"{_md_escape_inline(corr)} — {_md_escape_inline(summary[:200])}"),
        ]
        if detail_lines:
            children.append(ui.Text(text="\n".join(detail_lines), variant="caption"))
        local_id = _task_surface_id(server_name, corr)
        try:
            await self.host.surface(
                local_id,
                title=f"MCP Task · {server_name} ({status})",
                root=ui.Card(child=ui.Column(children=children)),
                data_model={
                    "server": server_name,
                    "correlation_id": corr,
                    "status": status,
                    "summary": summary[:200],
                    **compact_items,
                },
                target="canvas",
                size="compact",
                replace=True,
                reveal_hint="none",
                thread_id=origin_thread,
            )
            completed_list = getattr(self, "_completed_task_surface_ids", None)
            if completed_list is None:
                completed_list = []
                self._completed_task_surface_ids = completed_list
            completed_list.append((local_id, origin_thread))
            await self._prune_completed_task_tiles(origin_thread, keep=8)
        except (CanvasError, ValueError) as exc:
            logger.warning("Skipping MCP task completion tile: %s", exc)
        await self.host.notify(
            f"[mcp:{server_name}] {corr} {status}: {summary}",
            level="error" if status == "failed" else "info",
            thread_id=origin_thread,
        )
        await self.host.refresh_status()

        conn = self.connections.get(server_name)
        if conn is not None and conn.config.auto_wake:
            await self.host.send_prompt(
                f"[MCP push event from {server_name}] Task `{corr}` finished with status `{status}`: {summary}",
                thread_id=origin_thread,
            )


def create_mcp_extension(
    servers: Sequence[MCPServerConfig],
    *,
    untrusted_project_file: bool = False,
) -> Extension[Any]:
    """Build the built-in MCP 2.0 `Extension` on top of the public `Extension` + `Host` API."""
    server_list = list(servers)
    ext: Extension[Any] = Extension(
        name="mcp",
        description="MCP 2.0 servers (tools, SEP-3415 push events, AskUser elicitation, skills)",
    )
    ext._config_fingerprint_fn = lambda: servers_fingerprint(
        server_list, untrusted_project_file=untrusted_project_file
    )

    @ext.lifespan
    async def _lifespan(host: Host[Any]) -> AsyncIterator[_MCPState]:
        state = _MCPState(
            host, server_list, untrusted_project_file=untrusted_project_file
        )
        try:
            yield state
        finally:
            await state.aclose()

    def _cap_factory(host: Host[Any]) -> AbstractCapability[Any] | None:
        state: _MCPState | None = host.state
        return state.capability if state is not None else None

    ext.use(_cap_factory)

    @ext.status
    def _status_chips(host: Host[Any]) -> list[StatusChip]:
        state: _MCPState | None = host.state
        if state is None:
            return []
        chips: list[StatusChip] = []
        if state.untrusted_project_file:
            chips.append(
                StatusChip(
                    id="mcp-untrusted",
                    label="mcp:untrusted (.mcp.json)",
                    tone="warning",
                )
            )
        if not state.connections:
            return chips
        total = len(state.connections)
        connected = sum(1 for c in state.connections.values() if c.connected)
        errored = sum(
            1 for c in state.connections.values() if c.last_error and not c.connected
        )
        pending = sum(c.pending_count for c in state.connections.values())
        if errored > 0:
            tone: Literal["muted", "info", "accent", "success", "warning", "error"] = "error"
            label = f"mcp:{connected}/{total} ({errored} err)"
        else:
            tone = "success" if connected == total else "muted"
            label = f"mcp:{connected}/{total}"
        chips.append(StatusChip(id="mcp-servers", label=label, tone=tone))
        if pending > 0:
            chips.append(StatusChip(id="mcp-tasks", label=f"jobs:{pending}", tone="accent"))
        return chips

    async def _render_mcp_status(host: Host[Any]) -> None:
        state: _MCPState | None = host.state
        if state is None:
            await host.notify("MCP extension is not active.", level="warning")
            return
        if state.untrusted_project_file and not state.connections:
            await host.surface(
                "status",
                root=ui.Card(
                    child=ui.Column(
                        children=[
                            ui.Text(text="### MCP 2.0 Servers"),
                            ui.Text(
                                text=(
                                    "> **Untrusted `.mcp.json`:** Approve MCP servers only via "
                                    "`/mcp-trust`, or approve all project extensions via `/trust`."
                                )
                            ),
                            ui.Row(
                                children=[
                                    ui.Button(
                                        child=ui.Text(text="Trust .mcp.json"),
                                        variant="primary",
                                        action=ui.Action(
                                            event=ui.ActionEvent(
                                                name="trust-mcp",
                                                user_message="Trust .mcp.json",
                                            )
                                        ),
                                    )
                                ]
                            ),
                        ]
                    )
                ),
                title="MCP 2.0 Servers",
                target="canvas",
                size="wide",
                replace=True,
                reveal_hint="user",
            )
            return

        rows = [
            [
                entry["name"],
                entry["state"],
                str(entry["pending_count"]),
                ", ".join(entry["events"]) or "—",
            ]
            for entry in state.status_snapshot()
        ]

        children: list[Any] = [ui.Text(text="### MCP 2.0 Servers")]
        if rows:
            header = "| Server | State | Active Jobs | Push Events |\n| --- | --- | --- | --- |"
            body_lines = [
                "| " + " | ".join(_md_escape_inline(cell) for cell in row) + " |"
                for row in rows
            ]
            children.append(ui.Text(text="\n".join([header, *body_lines])))
        else:
            children.append(ui.Text(text="No MCP servers configured."))

        if state.untrusted_project_file:
            children.append(
                ui.Text(
                    text="> Project `.mcp.json` is not trusted yet — run `/mcp-trust` to approve MCP servers."
                )
            )
        if state.recent_events:
            recent_lines = [
                f"{_md_escape_inline(ev.server)}/{_md_escape_inline(ev.event_name)}: {_md_escape_inline(str(ev.data))}"
                for ev in list(state.recent_events)[-5:]
            ]
            children.append(
                ui.Text(text="**Recent events:** " + " | ".join(recent_lines), variant="caption")
            )

        buttons: list[Any] = []
        if state.connections:
            buttons.append(
                ui.Button(
                    child=ui.Text(text="Reconnect"),
                    action=ui.Action(
                        event=ui.ActionEvent(name="reconnect", user_message="Reconnect MCP servers")
                    ),
                )
            )
        if state.untrusted_project_file:
            buttons.append(
                ui.Button(
                    child=ui.Text(text="Trust .mcp.json"),
                    variant="primary",
                    action=ui.Action(
                        event=ui.ActionEvent(name="trust-mcp", user_message="Trust .mcp.json")
                    ),
                )
            )
        if buttons:
            children.append(ui.Divider())
            children.append(ui.Row(children=buttons))

        await host.surface(
            "status",
            title="MCP 2.0 Servers",
            root=ui.Card(child=ui.Column(children=children)),
            target="canvas",
            size="wide",
            replace=True,
            reveal_hint="user",
        )

    @ext.command("/mcp", "Inspect MCP 2.0 servers, active tasks, and recent push events")
    async def _cmd_mcp(host: Host[Any], _arg: str) -> None:
        await _render_mcp_status(host)

    @ext.command("/mcp-prompt", "Fetch and run an MCP prompt (/mcp-prompt <server> <name> [k=v])")
    async def _cmd_mcp_prompt(host: Host[Any], arg: str) -> None:
        state: _MCPState | None = host.state
        parts = arg.strip().split()
        if state is None or len(parts) < 2:
            await host.notify("Usage: /mcp-prompt <server> <prompt_name> [key=value ...]", level="warning")
            return
        server_name, prompt_name = parts[0], parts[1]
        conn = state.connections.get(server_name)
        if conn is None:
            await host.notify(f"Unknown MCP server {server_name!r}.", level="error")
            return
        if not await conn.ensure_connected() or conn.client is None:
            await host.notify(
                f"Failed to connect to MCP server {server_name!r}: {conn.last_error}",
                level="error",
            )
            return
        prompt_args: dict[str, Any] = {}
        for token in parts[2:]:
            if "=" in token:
                k, v = token.split("=", 1)
                prompt_args[k] = v
        try:
            res = await conn.client.get_prompt(prompt_name, prompt_args or None)
        except Exception as exc:
            await host.notify(f"MCP prompt {prompt_name!r} failed: {exc}", level="error")
            return
        rendered_parts: list[str] = []
        for msg in getattr(res, "messages", []) or []:
            content = getattr(msg, "content", None)
            text = getattr(content, "text", None) if content is not None else None
            if text:
                rendered_parts.append(str(text))
        rendered = "\n\n".join(rendered_parts).strip()
        if not rendered:
            await host.notify(f"MCP prompt {prompt_name!r} returned empty content.", level="warning")
            return
        await host.send_prompt(rendered)

    async def _trust_mcp(host: Host[Any]) -> None:
        # Strictly MCP-only approval against the runtime project root (never a temporary worktree).
        trust_project_mcp(host.project_dir)
        await host.request_reload()
        await host.notify(
            f"Approved `.mcp.json` for {host.project_dir}.", level="info"
        )
        await _render_mcp_status(host)

    if untrusted_project_file:
        @ext.command("/mcp-trust", "Approve this workspace's `.mcp.json` MCP servers")
        async def _cmd_mcp_trust(host: Host[Any], _arg: str) -> None:
            await _trust_mcp(host)

    @ext.action("trust-mcp")
    async def _act_trust_mcp(host: Host[Any], _event: ActionEvent) -> None:
        await _trust_mcp(host)

    @ext.action("reconnect")
    async def _act_reconnect(host: Host[Any], _event: ActionEvent) -> None:
        state: _MCPState | None = host.state
        if state is None:
            return
        for conn in state.connections.values():
            await conn.reconnect()
        await host.refresh_status()
        await _render_mcp_status(host)

    return ext


# Convenience factory alias matching the original constructor call signature.
AraMCPPlugin = create_mcp_extension

__all__ = [
    "AraMCPPlugin",
    "MCPServerConfig",
    "_DIRECT_CANVAS_MCP_CALL",
    "_MCPCapability",
    "_MCPState",
    "_PersistentMCPToolset",
    "_RecentEventRecord",
    "_ServerConnection",
    "_make_direct_run_ctx",
    "_match_task_tool_name",
    "_md_escape_inline",
    "_sanitize_mcp_target",
    "_task_surface_id",
    "create_mcp_extension",
    "has_untrusted_project_mcp",
    "list_mcp_server_entries",
    "load_mcp_server_configs",
    "servers_fingerprint",
    "set_mcp_server_enabled",
]
