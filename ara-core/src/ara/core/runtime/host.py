"""`RuntimeHost`: the thread- and worktree-aware extension `Host` bound to one
`(AraRuntime, LoadedExtension)`, plus the MCP tool-call observer bridging Canvas bindings."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from ag_ui.core import BaseEvent, CustomEvent
from pydantic_ai_harness.ask_user import AskUserResponse
lazy from a2ui.builder.core.base_node import ComponentBuilderNode

from ara.core.canvas import ExtensionBinding, RevealHint, TileSize
from ara.core.plugins import LoadedExtension, ReloadResult
from ara.core.protocol import NOTICE_EVENT_NAME
from ara.core.runtime.codriver import codriver_activity_target
from ara.core.runtime.types import _ACTIVE_STREAM_VAR

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


class RuntimeHost:
    """Thread- and worktree-aware `Host` bound to one `(AraRuntime, LoadedExtension)`."""

    def __init__(
        self,
        runtime: AraRuntime,
        loaded: LoadedExtension,
        generation_id: int,
    ) -> None:
        self._runtime = runtime
        self._loaded = loaded
        self._generation_id = generation_id

    @property
    def name(self) -> str:
        return self._loaded.name

    @property
    def project_dir(self) -> Path:
        return self._runtime.workspace_dir

    @property
    def workspace_dir(self) -> Path:
        return self._runtime.workspace_for(self.thread_id)

    @property
    def thread_id(self) -> str | None:
        from ara.telemetry import _THREAD_ID_VAR

        tid = _THREAD_ID_VAR.get()
        if tid:
            return tid
        stream = _ACTIVE_STREAM_VAR.get()
        if stream is not None and stream[0] is not None:
            return stream[0]
        return None

    @property
    def config(self) -> Any:
        return self._loaded.config_value

    @property
    def state(self) -> Any:
        if self._loaded.lifespan is not None:
            return self._loaded.lifespan.state
        return None

    @property
    def can_ask_user(self) -> bool:
        return self._runtime._enable_ask_user

    def _namespaced_surface_id(self, local_id: str) -> str:
        cleaned = local_id.strip()
        if not cleaned or ":" in cleaned:
            raise ValueError(
                f"Extension surface local_id {local_id!r} must be non-empty and must not contain `:`."
            )
        return f"{self._loaded.name}:{cleaned}"

    def _emit_scoped(self, event: BaseEvent, *, thread_id: str | None = None) -> None:
        target_tid = thread_id if thread_id is not None else self.thread_id
        if target_tid is not None:
            self._runtime._record_journal_event(target_tid, event)
        # Keep side-stream events (`_ACTIVE_STREAM_VAR`) unsequenced so an out-of-band
        # command/action HTTP response never advances `ThreadStore.lastAppliedSeq` past
        # in-flight journal SSE events. (`ara.canvas.commit` dedupes by `canvasRev`,
        # and `ara.notice` dedupes by `id`.)
        stream = _ACTIVE_STREAM_VAR.get()
        if stream is not None and (stream[0] is None or target_tid == stream[0]):
            stream[1].put_nowait(event)
            return
        self._runtime.publish_event(event, thread_id=target_tid)

    def _resolve_surface_thread_id(self, thread_id: str | None) -> str:
        target_tid = thread_id if thread_id is not None else self.thread_id
        if target_tid is None:
            target_tid = self._runtime._thread_id
        return target_tid

    def _extension_binding(self) -> ExtensionBinding:
        return ExtensionBinding(
            extension_name=self._loaded.name,
            runtime_id=self._runtime._runtime_id,
            ext_instance_uid=self._loaded.instance_uid,
            generation_id=self._generation_id,
            declared_actions=sorted(self._loaded.extension._actions.keys()),
        )

    async def surface(
        self,
        local_id: str,
        *,
        root: ComponentBuilderNode | None = None,
        components: Sequence[dict[str, Any] | ComponentBuilderNode] | None = None,
        data_model: dict[str, Any] | None = None,
        send_data_model: bool = False,
        title: str | None = None,
        target: Literal["inline", "canvas"] = "inline",
        size: TileSize = "normal",
        page_id: str | None = None,
        page_title: str | None = None,
        replace: bool = True,
        reveal_hint: RevealHint | None = None,
        thread_id: str | None = None,
    ) -> str:
        surface_id = self._namespaced_surface_id(local_id)
        target_tid = self._resolve_surface_thread_id(thread_id)
        seq = self._runtime._canvas.next_surface_issue_seq()
        binding = self._extension_binding()
        await self._runtime._canvas.commit_extension_render(
            thread_id=target_tid,
            surface_id=surface_id,
            target=target,
            title=title,
            root=root,
            components=components,
            data_model=data_model,
            send_data_model=send_data_model,
            scope_prefix=f"g{self._generation_id}_n{seq}_",
            size=size,
            page_id=page_id,
            page_title=page_title,
            replace=replace,
            reveal_hint=reveal_hint,
            binding=binding,
        )
        return surface_id

    async def update_components(
        self,
        local_id: str,
        *,
        root: ComponentBuilderNode | None = None,
        components: Sequence[dict[str, Any] | ComponentBuilderNode] | None = None,
        title: str | None = None,
        remove_component_ids: Sequence[str] | None = None,
        thread_id: str | None = None,
    ) -> None:
        surface_id = self._namespaced_surface_id(local_id)
        target_tid = self._resolve_surface_thread_id(thread_id)
        binding = self._extension_binding()
        await self._runtime._canvas.commit_extension_update(
            thread_id=target_tid,
            surface_id=surface_id,
            extension_name=self._loaded.name,
            title=title,
            root=root,
            components=components,
            remove_component_ids=remove_component_ids,
            binding=binding,
        )

    async def update_data_model(
        self,
        local_id: str,
        *,
        value: Any,
        path: str | None = None,
        thread_id: str | None = None,
    ) -> None:
        surface_id = self._namespaced_surface_id(local_id)
        target_tid = self._resolve_surface_thread_id(thread_id)
        binding = self._extension_binding()
        await self._runtime._canvas.commit_extension_update(
            thread_id=target_tid,
            surface_id=surface_id,
            extension_name=self._loaded.name,
            data_model_path=path,
            data_model_value=value,
            binding=binding,
        )

    async def apply_canvas_template(
        self,
        name: str,
        *,
        data: Mapping[str, Any] | None = None,
        mode: Literal["replace", "append", "new_page"] | None = None,
        tile_ids: Sequence[str] | None = None,
        page_id: str | None = None,
        page_title: str | None = None,
        reveal_hint: RevealHint = "auto",
        thread_id: str | None = None,
    ) -> list[str]:
        target_tid = self._resolve_surface_thread_id(thread_id)
        seq = self._runtime._canvas.next_surface_issue_seq()
        binding = self._extension_binding()
        records = await self._runtime._templates.commit_extension_apply_template(
            thread_id=target_tid,
            template_name=name,
            data=data,
            mode=mode,
            tile_ids=tile_ids,
            page_id=page_id,
            page_title=page_title,
            scope_prefix=f"g{self._generation_id}_n{seq}_",
            reveal_hint=reveal_hint,
            binding=binding,
        )
        return [rec.surface_id for rec in records]

    async def delete_surface(
        self,
        local_id: str,
        *,
        thread_id: str | None = None,
    ) -> None:
        surface_id = self._namespaced_surface_id(local_id)
        target_tid = self._resolve_surface_thread_id(thread_id)
        await self._runtime._canvas.commit_extension_remove(
            thread_id=target_tid,
            surface_id=surface_id,
            binding=self._extension_binding(),
        )

    async def remove_surface(
        self,
        local_id: str,
        *,
        thread_id: str | None = None,
    ) -> None:
        await self.delete_surface(local_id, thread_id=thread_id)

    async def notify(
        self,
        text: str,
        *,
        level: str = "info",
        thread_id: str | None = None,
    ) -> None:
        self._emit_scoped(
            CustomEvent(
                name=NOTICE_EVENT_NAME,
                value={"id": f"notice-{uuid4().hex[:10]}", "text": text, "level": level},
            ),
            thread_id=thread_id,
        )

    async def refresh_status(self) -> None:
        self._runtime.broadcast_event(self._runtime.status_snapshot_event())

    async def ask_user(
        self,
        request: Any,
        *,
        thread_id: str | None = None,
    ) -> AskUserResponse:
        target_tid = thread_id if thread_id is not None else self.thread_id
        return await self._runtime._answer_ask_user(request, thread_id=target_tid)

    async def send_prompt(
        self,
        text: str,
        *,
        thread_id: str | None = None,
    ) -> None:
        target_tid = thread_id if thread_id is not None else self.thread_id
        await self._runtime._queue.dispatch_extension_prompt(text, thread_id=target_tid)

    async def request_reload(self) -> ReloadResult:
        return await self._runtime.request_reload()


class _CanvasMCPToolObserver:
    """Thin bridge from `_PersistentMCPToolset` calls to `CanvasToolBindingExecutor`."""

    def __init__(self, executor: Any) -> None:
        self._executor = executor

    async def on_start(self, **kwargs: Any) -> None:
        await self._executor.on_agent_tool_start(
            activity_scope_id=codriver_activity_target(kwargs["thread_id"]), **kwargs,
        )

    async def on_finish(self, **kwargs: Any) -> None:
        await self._executor.on_agent_tool_finish(**kwargs)


# Backwards-compatible private alias.
_RuntimeHost = RuntimeHost
