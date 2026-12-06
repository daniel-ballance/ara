"""Slash commands, extension handler streaming, status chips, and plugin descriptions."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import AsyncIterator, Callable
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import anyio
from ag_ui.core import ActivitySnapshotEvent, BaseEvent, CustomEvent

from ara.core.a2ui import STATUS_ACTIVITY_TYPE, STATUS_MESSAGE_ID, StatusChip, active_surface_store
from ara.core.a2ui.custom_components import active_custom_ui_components
from ara.core.plugins import (
    CommandSpec,
    PluginGeneration,
    PluginLoadError,
    PluginSummary,
    SlashCommand,
    bind_active_hosts,
)
from ara.core.protocol import NOTICE_EVENT_NAME
from ara.core.runtime.types import _ACTIVE_STREAM_VAR
from ara.telemetry import reset_thread_id_context, set_thread_id_context

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


class Commands:
    """Slash command resolution/execution and extension status reporting."""

    def __init__(self, rt: AraRuntime) -> None:
        self._rt = rt

    def status_chips(self) -> list[StatusChip]:
        rt = self._rt
        return rt.plugins.status_chips()

    def status_snapshot_event(self) -> ActivitySnapshotEvent:
        rt = self._rt
        return ActivitySnapshotEvent(
            message_id=STATUS_MESSAGE_ID,
            activity_type=STATUS_ACTIVITY_TYPE,
            content={"chips": [c.model_dump(mode="json") for c in rt.status_chips()]},
            replace=True,
        )

    @staticmethod
    def resolve_command(raw: str) -> tuple[str, str]:
        parts = raw.strip().split(maxsplit=1)
        if not parts or parts[0] == "/":
            return "", ""
        return "/" + parts[0].removeprefix("/").lower(), parts[1] if len(parts) > 1 else ""

    def commands(self) -> dict[str, SlashCommand]:
        rt = self._rt
        return rt.plugins.commands()

    def list_commands(self) -> list[CommandSpec]:
        rt = self._rt
        return rt.plugins.command_specs()

    def describe_plugins(self) -> list[PluginSummary]:
        rt = self._rt
        return rt.plugins.summaries()

    def describe_plugin_errors(self) -> list[PluginLoadError]:
        rt = self._rt
        return list(rt.plugins.errors)

    def untrusted_workspace_items(self) -> tuple[bool, list[str]]:
        rt = self._rt
        gen = rt.plugins.current
        return gen.untrusted_workspace, list(gen.untrusted_items)

    async def stream_handler_events(
        self,
        *,
        generation: PluginGeneration,
        thread_id: str | None,
        runner: Callable[[], Any],
        err_out: list[BaseException] | None = None,
    ) -> AsyncIterator[BaseEvent]:
        """Run a command or A2UI action handler in a child task, streaming AG-UI events live."""
        rt = self._rt
        generation.acquire()
        queue: asyncio.Queue[BaseEvent | None] = asyncio.Queue()
        err_box = err_out if err_out is not None else []

        async def _worker() -> None:
            t_tok = set_thread_id_context(thread_id) if thread_id is not None else None
            s_tok = _ACTIVE_STREAM_VAR.set((thread_id, queue))
            try:
                with (
                    bind_active_hosts(generation.hosts_map()),
                    active_custom_ui_components(generation.custom_ui_components),
                    active_surface_store(rt._canvas.surface_store(thread_id or rt._thread_id)),
                ):
                    outcome = runner()
                    if inspect.isawaitable(outcome):
                        await outcome
            except BaseException as exc:
                err_box.append(exc)
            finally:
                _ACTIVE_STREAM_VAR.reset(s_tok)
                if t_tok is not None:
                    reset_thread_id_context(t_tok)
                queue.put_nowait(None)

        task = asyncio.create_task(_worker(), name="ara-ext-handler")
        try:
            while (ev := await queue.get()) is not None:
                yield ev
            await task
            if err_box:
                exc = err_box[0]
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    raise exc
                err_ev = CustomEvent(
                    name=NOTICE_EVENT_NAME,
                    value={
                        "id": f"err-{uuid4().hex[:10]}",
                        "text": f"Extension error: {type(exc).__name__}: {exc}",
                        "level": "error",
                    },
                )
                if thread_id is not None:
                    rt._record_journal_event(thread_id, err_ev)
                yield err_ev
            status_ev = rt.status_snapshot_event()
            if thread_id is not None:
                rt._record_journal_event(thread_id, status_ev)
            yield status_ev
        finally:
            if not task.done():
                task.cancel()
                try:
                    await task
                except BaseException:
                    pass
            with anyio.CancelScope(shield=True):
                generation.release()

    async def execute_command(
        self, raw: str, *, thread_id: str | None = None
    ) -> AsyncIterator[BaseEvent]:
        """Execute a core extension command or prompt template, streaming AG-UI events live."""
        rt = self._rt
        await rt.start()
        cmd_name, arg = rt.resolve_command(raw)
        gen = rt.plugins.current
        cmds = gen.commands()
        if cmd_name not in cmds:
            raise KeyError(cmd_name)

        cmd = cmds[cmd_name]
        owner = gen.get(cmd.extension_name) if cmd.extension_name else None
        if owner is None or owner.host is None:
            owner = gen.get("ara")
        if owner is None or owner.host is None:
            raise KeyError(cmd_name)
        host = owner.host
        target_tid = thread_id or rt._thread_id

        async for ev in self.stream_handler_events(
            generation=gen,
            thread_id=target_tid,
            runner=lambda: cmd.handler(host, arg),
        ):
            yield ev
