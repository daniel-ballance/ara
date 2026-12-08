"""Extension generation lifecycle: start, hot-reload, retire, and shutdown sweep."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from ag_ui.core import CustomEvent

from ara.core.plugins import (
    Extension,
    LifespanHandle,
    LoadedExtension,
    PluginGeneration,
    PluginLoadError,
    ReloadResult,
)
from ara.core.protocol import PLUGINS_RELOADED_EVENT_NAME
from ara.core.runtime.host import RuntimeHost
lazy from ara.core.mcp_plugin import (
    AraMCPPlugin,
    MCPServerConfig,
    has_untrusted_project_mcp,
    load_mcp_server_configs,
)

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


class ExtensionLifecycle:
    """Refcounted extension generations, verified by TLA+ `ExtensionReload`.

    Bodies are moved verbatim from the pre-split `AraRuntime`, keeping the verified lock
    discipline: `start()` takes `rt._start_lock` then `rt._reload_lock`; lifespans are
    started/stopped *outside* `rt._reload_lock`; commits, retirements, and
    `referenced_extension_ids()` run *under* it. TLA+ action names map as:
    `_bind_generation_hosts` -> `bind_generation_hosts`, `_referenced_extension_ids` ->
    `referenced_extension_ids`, `_stop_extensions` -> `stop_extensions`,
    `_start_generation` -> `start_generation` (invoked via the patchable
    `rt._start_generation` seam), `_schedule_generation_retire` ->
    `schedule_generation_retire`, `start`, `request_reload`, and `aclose` ->
    `AraRuntime.aclose` + `cancel_inflight_lifecycles` + `shutdown_sweep`.
    """

    def __init__(self, rt: AraRuntime) -> None:
        self._rt = rt

    def configured_mcp_servers(self, *, include_disabled: bool = False) -> list[MCPServerConfig]:
        rt = self._rt
        if rt._explicit_mcp_servers is not None:
            return list(rt._explicit_mcp_servers)
        return load_mcp_server_configs(rt.workspace_dir, include_disabled=include_disabled)

    def build_managed_builtins(self) -> list[Extension[Any]]:
        rt = self._rt
        builtins: list[Extension[Any]] = [rt._core_extension]
        credentials = rt.mcp_credentials
        resolved_mcp = [
            cfg.model_copy(update={"credential_override": credentials.matching(cfg)})
            if cfg.managed_secrets else cfg
            for cfg in self.configured_mcp_servers()
        ]
        untrusted = rt._explicit_mcp_servers is None and has_untrusted_project_mcp(rt.workspace_dir)
        if resolved_mcp or untrusted:
            builtins.append(AraMCPPlugin(
                resolved_mcp, untrusted_project_file=untrusted, credential_revision=credentials.revision,
            ))
        return builtins

    def bind_generation_hosts(
        self, generation: PluginGeneration, *, update_existing: bool = False
    ) -> None:
        """Bind `RuntimeHost` instances to newly admitted extensions.

        Reused extensions keep their prior `_generation_id` until commit
        (`update_existing=True`) so a losing concurrent reload never corrupts
        the active generation's surface ownership.
        """
        rt = self._rt
        for loaded in generation.extensions:
            if loaded.host is None:
                loaded.host = RuntimeHost(rt, loaded, generation.generation_id)
            elif update_existing:
                loaded.host._generation_id = generation.generation_id
            if loaded.name == "mcp" and loaded.host.state is not None:
                loaded.host.state.tool_call_observer = rt._mcp_tool_observer
                loaded.host.state.autonomy_controller = rt._modules.autonomy
                loaded.host.state.audit_ledger = rt._modules.audit
                loaded.host.state.set_push_listener(rt._modules.subscriptions.on_event)

    def referenced_extension_ids(self, *, exclude_gen_id: int | None = None) -> set[int]:
        """Return object ids of extensions still referenced by any live, retired, or in-flight generation.

        Must be called while holding `rt._reload_lock`.
        """
        rt = self._rt
        ids: set[int] = set()
        if rt.plugins.current.generation_id != exclude_gen_id:
            ids.update(id(ext) for ext in rt.plugins.current.extensions)
        for gid, gen in rt._retired_generations.items():
            if gid != exclude_gen_id:
                ids.update(id(ext) for ext in gen.extensions)
        for gid, gen in rt._inflight_generations.items():
            if gid != exclude_gen_id:
                ids.update(id(ext) for ext in gen.extensions)
        return ids

    async def stop_extensions(self, extensions: Sequence[LoadedExtension]) -> None:
        """Stop lifespans on `extensions`, shielding cleanup from repeated cancellation."""
        cancelled = False
        for loaded in extensions:
            handle = loaded.lifespan
            loaded.lifespan = None
            loaded.started = False
            if handle is None:
                continue
            while True:
                try:
                    await handle.stop()
                    break
                except asyncio.CancelledError:
                    cancelled = True
                except Exception:
                    break
        if cancelled:
            raise asyncio.CancelledError

    async def start_generation(
        self, generation: PluginGeneration
    ) -> tuple[PluginGeneration, list[PluginLoadError]]:
        """Start lifespans and resolve `ext.use(factory)` for not-yet-started extensions."""
        rt = self._rt
        self.bind_generation_hosts(generation, update_existing=False)
        start_errors: list[PluginLoadError] = []
        surviving: list[LoadedExtension] = []
        newly_started: list[LoadedExtension] = []

        for loaded in generation.extensions:
            if rt._closed:
                break
            if loaded.started:
                surviving.append(loaded)
                continue
            try:
                if loaded.extension._lifespan_factory is not None:
                    handle = LifespanHandle(
                        loaded.name,
                        loaded.extension._lifespan_factory,
                        loaded.host,
                    )
                    loaded.lifespan = handle
                    await handle.start()
                resolved_uses: list[Any] = []
                for item in loaded.extension._uses:
                    cap = item(loaded.host) if callable(item) else item
                    if cap is not None:
                        resolved_uses.append(cap)
                loaded.resolved_uses = resolved_uses
                loaded.started = True
                newly_started.append(loaded)
                surviving.append(loaded)
            except asyncio.CancelledError:
                to_clean = [*newly_started]
                if loaded not in to_clean:
                    to_clean.append(loaded)
                try:
                    await self.stop_extensions(to_clean)
                except asyncio.CancelledError:
                    pass
                raise
            except BaseException as exc:
                if isinstance(exc, KeyboardInterrupt):
                    raise
                if loaded.lifespan is not None:
                    try:
                        await loaded.lifespan.stop()
                    except Exception:
                        pass
                    loaded.lifespan = None
                loaded.started = False
                start_errors.append(
                    PluginLoadError(
                        source=loaded.source_label,
                        error=f"Lifespan/startup failed: {type(exc).__name__}: {exc}",
                    )
                )

        if not start_errors:
            return generation, []
        cleaned = PluginGeneration(
            generation_id=generation.generation_id,
            extensions=tuple(surviving),
            prompts=dict(generation.prompts),
            errors=(*generation.errors, *start_errors),
            untrusted_workspace=generation.untrusted_workspace,
            untrusted_items=generation.untrusted_items,
        )
        return cleaned, start_errors

    def schedule_generation_retire(self, old_gen: PluginGeneration) -> None:
        """Retire `old_gen` once drained, stopping only extensions unreferenced everywhere."""
        rt = self._rt
        old_gen.mark_retired()
        rt._retired_generations[old_gen.generation_id] = old_gen

        async def _retire() -> None:
            try:
                await old_gen.wait_drained()
                async with rt._reload_lock:
                    rt._retired_generations.pop(old_gen.generation_id, None)
                    keep_ids = self.referenced_extension_ids()
                    to_stop = [ext for ext in old_gen.extensions if id(ext) not in keep_ids]
                if to_stop:
                    await self.stop_extensions(to_stop)
            except asyncio.CancelledError:
                # `aclose()` cancels background retire tasks and then sweeps all remaining lifespans.
                raise
            finally:
                rt._retired_generations.pop(old_gen.generation_id, None)

        rt._spawn_bg_task(_retire())

    async def start(self) -> None:
        """Start initial extension lifespans (idempotent; safe for server lifespan & TUI mount)."""
        rt = self._rt
        if rt._started or rt._closed:
            return
        async with rt._start_lock:
            if rt._started or rt._closed:
                return
            task = asyncio.current_task()
            async with rt._reload_lock:
                if rt._started or rt._closed:
                    return
                initial_gen = rt.plugins.current
                rt._inflight_generations[initial_gen.generation_id] = initial_gen
                if task is not None:
                    rt._inflight_lifecycle_tasks.add(task)

            cleanup_exts: list[LoadedExtension] = []
            try:
                started_gen, start_errors = await rt._start_generation(initial_gen)
                async with rt._reload_lock:
                    rt._inflight_generations.pop(initial_gen.generation_id, None)
                    if rt._closed or rt.plugins.current.generation_id > initial_gen.generation_id:
                        keep_ids = set() if rt._closed else self.referenced_extension_ids()
                        cleanup_exts = [
                            ext for ext in started_gen.extensions if id(ext) not in keep_ids
                        ]
                    else:
                        if start_errors:
                            rt.plugins.commit(started_gen)
                        self.bind_generation_hosts(rt.plugins.current, update_existing=True)
                        rt._started = True
                if cleanup_exts:
                    await self.stop_extensions(cleanup_exts)
            finally:
                rt._inflight_generations.pop(initial_gen.generation_id, None)
                if task is not None:
                    rt._inflight_lifecycle_tasks.discard(task)

    async def request_reload(self) -> ReloadResult:
        """Reload extensions, prompts, and MCP servers using refcounted generation snapshots.

        Never holds `_reload_lock` across lifespan `start()`/`stop()` so lifespans
        or hooks cannot deadlock on reload. Active turns/commands keep their leased
        generation until they finish; new turns/commands immediately see the new generation.
        """
        rt = self._rt
        task = asyncio.current_task()
        async with rt._reload_lock:
            if rt._closed:
                active_gen = rt.plugins.current
                return ReloadResult(
                    loaded=[],
                    plugins=[],
                    prompts=[],
                    errors=list(active_gen.errors),
                    untrusted_workspace=active_gen.untrusted_workspace,
                    untrusted_items=list(active_gen.untrusted_items),
                    applies_next_turn=False,
                )
            builtins_override = (
                self.build_managed_builtins()
                if (rt._owns_registry and rt._allow_extensions)
                else None
            )
            candidate, _ = rt.plugins.prepare(
                base_tool_names=rt._base_agent_tool_names,
                builtins_override=builtins_override,
            )
            rt._inflight_generations[candidate.generation_id] = candidate
            if task is not None:
                rt._inflight_lifecycle_tasks.add(task)

        old_gen: PluginGeneration | None = None
        cleanup_exts: list[LoadedExtension] = []
        committed = False
        reconcile_task: asyncio.Task[Any] | None = None
        try:
            # Start only new/changed lifespans outside `_reload_lock`.
            started_gen, _start_errors = await rt._start_generation(candidate)

            async with rt._reload_lock:
                rt._inflight_generations.pop(candidate.generation_id, None)
                if rt._closed or rt.plugins.current.generation_id > started_gen.generation_id:
                    # Runtime closed or a newer reload already committed; stop unreferenced lifespans.
                    keep_ids = set() if rt._closed else self.referenced_extension_ids()
                    active_gen = rt.plugins.current
                    cleanup_exts = [
                        ext for ext in started_gen.extensions if id(ext) not in keep_ids
                    ]
                else:
                    if builtins_override is not None:
                        rt.plugins.set_builtins(builtins_override)
                    old_gen = rt.plugins.commit(started_gen)
                    self.bind_generation_hosts(started_gen, update_existing=True)
                    rt._started = True
                    active_gen = started_gen
                    committed = True
                    reconcile_task = rt._spawn_bg_task(rt._reconcile_surfaces_after_reload())
                    if old_gen is not None:
                        self.schedule_generation_retire(old_gen)

            if cleanup_exts:
                await self.stop_extensions(cleanup_exts)
            if reconcile_task is not None:
                await asyncio.shield(reconcile_task)
        finally:
            rt._inflight_generations.pop(candidate.generation_id, None)
            if task is not None:
                rt._inflight_lifecycle_tasks.discard(task)

        result = ReloadResult(
            loaded=[e.name for e in active_gen.extensions] if not rt._closed else [],
            plugins=active_gen.summaries() if not rt._closed else [],
            prompts=sorted(active_gen.prompts.keys()) if not rt._closed else [],
            errors=list(active_gen.errors),
            untrusted_workspace=active_gen.untrusted_workspace,
            untrusted_items=list(active_gen.untrusted_items),
            applies_next_turn=bool(rt._active_queues) if committed else False,
        )

        if rt._closed:
            return result

        # Notify reload listeners (e.g. WebAssetIndex) before broadcasting to clients.
        for cb in list(rt._reload_listeners):
            try:
                res = cb(result)
                if inspect.isawaitable(res):
                    await res
            except Exception:
                pass

        rt.broadcast_event(
            CustomEvent(
                name=PLUGINS_RELOADED_EVENT_NAME,
                value=result.model_dump(mode="json"),
            )
        )
        rt.broadcast_event(rt.status_snapshot_event())
        return result

    def extensions_have_pending_work(self) -> bool:
        rt = self._rt
        gen = rt.plugins.current
        if gen.refcount > 0:
            return True
        for loaded in gen.extensions:
            state = loaded.lifespan.state if loaded.lifespan is not None else None
            checker = getattr(state, "has_pending_work", None)
            if callable(checker):
                try:
                    if checker():
                        return True
                except Exception:
                    continue
        return False

    def active_mcp_state(self) -> Any | None:
        rt = self._rt
        for loaded in rt.plugins.current.extensions:
            if loaded.name == "mcp" and loaded.host is not None and loaded.host.state is not None:
                return loaded.host.state
        return None

    async def resolve_mcp_tool_for_canvas(self, tool_spec: str) -> Any | None:
        from contextlib import contextmanager
        from dataclasses import replace

        rt = self._rt
        await rt.start()
        generation = rt.plugins.current
        mcp_state = self.active_mcp_state()
        if mcp_state is None:
            return None
        generation.acquire()
        try:
            resolved = await mcp_state.resolve_tool(tool_spec)
        finally:
            generation.release()
        if resolved is None:
            return None
        info = resolved[3]

        def is_current() -> bool:
            return not rt._closed and rt.plugins.current is generation and info.is_current()

        @contextmanager
        def lease():
            if not is_current():
                raise LookupError("The resolved MCP tool generation has retired. Retry the action.")
            generation.acquire()
            try:
                yield
            finally:
                generation.release()

        return replace(
            info, generation=(generation.generation_id, *info.generation[1:]),
            is_current=is_current, lease=lease,
        )

    async def cancel_inflight_lifecycles(self, current_task: asyncio.Task[Any] | None) -> None:
        """Cancel & drain in-flight `start()` / `request_reload()` tasks so none can commit or leak after close."""
        rt = self._rt
        inflight = [t for t in list(rt._inflight_lifecycle_tasks) if t is not current_task]
        for task in inflight:
            if not task.done():
                task.cancel()
        if inflight:
            await asyncio.gather(*inflight, return_exceptions=True)
        rt._inflight_lifecycle_tasks.clear()

    async def shutdown_sweep(self) -> None:
        """Stop all current, retired, and any leftover in-flight extension lifespans exactly once."""
        rt = self._rt
        all_gens = [
            rt.plugins.current,
            *list(rt._retired_generations.values()),
            *list(rt._inflight_generations.values()),
        ]
        seen_ext_ids: set[int] = set()
        to_stop: list[LoadedExtension] = []
        for gen in all_gens:
            for loaded in gen.extensions:
                if id(loaded) in seen_ext_ids:
                    continue
                seen_ext_ids.add(id(loaded))
                to_stop.append(loaded)
        if to_stop:
            try:
                await self.stop_extensions(to_stop)
            except asyncio.CancelledError:
                pass
        rt._retired_generations.clear()
        rt._inflight_generations.clear()
