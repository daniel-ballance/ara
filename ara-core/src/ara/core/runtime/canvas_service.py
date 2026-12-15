"""Dynamic Canvas state service: per-thread locks, transactions, durable commits, and user/extension operations."""

from __future__ import annotations

import asyncio
import logging
from weakref import WeakValueDictionary
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal

import anyio
from ag_ui.core import CustomEvent, MessagesSnapshotEvent
from pydantic_ai.messages import ModelMessage

from ara.core.a2ui import ThreadSurfaceStore
from ara.core.a2ui.client_catalog import current_client_ui_capabilities
from ara.core.a2ui.custom_components import active_custom_ui_components
from ara.core.canvas import (
    UNSET as _CANVAS_UNSET,
    CANVAS_COMMIT_EVENT_NAME,
    CanvasCommit,
    CanvasError,
    ExtensionBinding,
    RevealHint,
    SurfaceRecord,
    ThreadSurfaceState,
    TileSize,
    TranscriptAnchor,
)
from ara.core.canvas_presence import ClientKind
from ara.core.runtime.types import ACTIVE_STREAM_VAR
from ara.core.sessions import list_user_turns, messages_to_agui_snapshot

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


logger = logging.getLogger("ara.core.session")


class CanvasService:
    """Per-thread Canvas surface state, durable commits, and user / extension operations."""

    def __init__(self, rt: AraRuntime) -> None:
        self._rt = rt
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    def surface_lock(self, thread_id: str) -> asyncio.Lock:
        lock = self._locks.get(thread_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[thread_id] = lock
        return lock

    def get_surface_state(self, thread_id: str, *, create_cache: bool = True) -> ThreadSurfaceState:
        """Return cached (or lazily loaded) `ThreadSurfaceState` for `thread_id`."""
        rt = self._rt
        state = rt._thread_surfaces.get(thread_id)
        if state is not None:
            return state
        if rt._session_store is not None:
            loaded = rt._session_store.load_surfaces(thread_id)
            loaded = loaded.mark_foreign_extensions_stale(rt._runtime_id)
        else:
            loaded = ThreadSurfaceState(thread_id=thread_id)
        if create_cache or loaded.surfaces or loaded.canvas_rev > 0 or loaded.recipes:
            rt._thread_surfaces[thread_id] = loaded
        return loaded

    def persist_surfaces(self, state: ThreadSurfaceState) -> bool:
        rt = self._rt
        if rt._session_store is not None:
            try:
                return rt._session_store.save_surfaces(state) is not False
            except Exception:
                logger.warning("Failed to persist surfaces sidecar for %s", state.thread_id, exc_info=True)
                return False
        return True

    async def commit_surface_state(
        self,
        thread_id: str,
        state: ThreadSurfaceState,
        *commits: CanvasCommit | None,
        via_active_stream: bool = True,
        publish_live: bool = True,
        on_committed: Callable[[], None] | None = None,
    ) -> CustomEvent | None:
        """Join the durable write and publish under the caller's per-thread lock."""
        rt = self._rt
        previous = rt._thread_surfaces.get(thread_id)
        cancelled: asyncio.CancelledError | None = None
        write = asyncio.create_task(asyncio.to_thread(self.persist_surfaces, state))
        with anyio.CancelScope(shield=True):
            while not write.done():
                try:
                    await asyncio.shield(write)
                except asyncio.CancelledError as exc:
                    cancelled = exc
        # Synchronous session deletion may have invalidated this transaction.
        event = None
        if write.result() and rt._thread_surfaces.get(thread_id) is previous:
            rt._thread_surfaces[thread_id] = state
            rt._canvas_presence.reconcile(
                thread_id, page_ids={page.id for page in state.layout.pages},
                focused_pages={record.instance_id: record.page_id for record in state.active_canvas_records()},
            )
            rt._modules.subscriptions.sync_scope(thread_id, state)
            for commit in commits:
                if commit is not None:
                    event = self.emit_canvas_commit(
                        thread_id, commit, via_active_stream=via_active_stream and cancelled is None,
                        publish_live=publish_live or cancelled is not None,
                    )
            if on_committed is not None:
                on_committed()
        if cancelled is not None:
            raise cancelled
        return event

    def emit_canvas_commit(
        self,
        thread_id: str,
        commit: CanvasCommit,
        *,
        via_active_stream: bool = True,
        publish_live: bool = True,
    ) -> CustomEvent:
        rt = self._rt
        ev = CustomEvent(name=CANVAS_COMMIT_EVENT_NAME, value=commit.to_wire_value())
        rt._record_journal_event(thread_id, ev)
        if not publish_live:
            return ev
        stream = ACTIVE_STREAM_VAR.get() if via_active_stream else None
        if stream is not None and (stream[0] is None or thread_id == stream[0]):
            # Side streams stay unsequenced so they never skip in-flight journal SSE events.
            stream[1].put_nowait(ev)
        else:
            rt.publish_event(ev, thread_id=thread_id)
        return ev

    def is_active_extension_uid(self, ext_uid: str) -> bool:
        rt = self._rt
        return not rt._closed and any(ext.instance_uid == ext_uid for ext in rt.plugins.current.extensions)

    def require_live_extension(self, binding: ExtensionBinding | None, message: str) -> None:
        """Reject surface writes from extension instances retired by a hot reload."""
        if binding is not None and not self.is_active_extension_uid(binding.ext_instance_uid):
            raise CanvasError("retired_extension", message)

    async def canvas_txn(
        self,
        thread_id: str,
        transition: Callable[[ThreadSurfaceState], tuple[Any, ...]],
        *,
        create_cache: bool = True,
        via_active_stream: bool = False,
        publish_live: bool = True,
        guard: Callable[[], None] | None = None,
    ) -> tuple[Any, ...]:
        """Run one Canvas transaction under the thread's surface lock.

        Loads the thread state, applies the pure `transition(state) -> (next_state, commit, *extra)`,
        durably commits only when the state actually changed, and returns
        `(next_state, commit, *extra)`. `guard` re-checks preconditions (e.g. a live
        extension binding) after the lock is acquired. Commits go through
        `rt._commit_surface_state` so that test seam stays patchable.
        """
        rt = self._rt
        async with self.surface_lock(thread_id):
            if guard is not None:
                guard()
            state = rt.get_surface_state(thread_id, create_cache=create_cache)
            extra_components = rt.plugins.current.custom_ui_components
            if current_client_ui_capabilities() is None:
                client_custom = rt.ui_capabilities.all_custom_component_specs()
                if client_custom:
                    extra_components = {**client_custom, **extra_components}
            with active_custom_ui_components(extra_components):
                next_state, commit, *extra = transition(state)
            if next_state is not state:
                await rt._commit_surface_state(
                    thread_id, next_state, commit,
                    via_active_stream=via_active_stream, publish_live=publish_live,
                )
            return (next_state, commit, *extra)

    # ── Extension-owned surfaces (via `RuntimeHost`) ─────────────────────────

    async def commit_extension_render(
        self,
        *,
        thread_id: str,
        surface_id: str,
        target: Literal["inline", "canvas"],
        title: str | None,
        root: Any | None = None,
        components: Sequence[Any] | None = None,
        data_model: dict[str, Any] | None = None,
        send_data_model: bool = False,
        scope_prefix: str | None = None,
        size: TileSize,
        page_id: str | None = None,
        page_title: str | None = None,
        replace: bool,
        reveal_hint: RevealHint | None,
        binding: ExtensionBinding,
    ) -> SurfaceRecord:
        rt = self._rt
        message = f"Retired extension instance {binding.extension_name!r} cannot modify surfaces."
        self.require_live_extension(binding, message)

        def render(state: ThreadSurfaceState) -> tuple[Any, ...]:
            anchor: TranscriptAnchor | None = None
            if target == "inline":
                turn_idx = len(list_user_turns(rt._sessions.get_canonical_history(thread_id) or ()))
                anchor = TranscriptAnchor(turn_index=turn_idx)
            # Re-stamp generation_id from current generation to stay linearized with reloads.
            live_binding = binding.model_copy(update={"generation_id": rt.plugins.current.generation_id})
            return state.render_surface(
                surface_id=surface_id,
                target=target,
                owner_kind="extension",
                actor="extension",
                title=title,
                root=root,
                components=components,
                data_model=data_model,
                send_data_model=send_data_model,
                scope_prefix=scope_prefix,
                size=size,
                page_id=page_id,
                page_title=page_title,
                anchor=anchor,
                extension_binding=live_binding,
                replace=replace,
                reveal_hint=reveal_hint,
            )

        _state, _commit, rec, auto_promoted = await self.canvas_txn(
            thread_id, render, via_active_stream=True,
            guard=lambda: self.require_live_extension(binding, message),
        )
        if auto_promoted and surface_id not in rt._deprecated_inline_replace_warned:
            rt._deprecated_inline_replace_warned.add(surface_id)
            logger.warning(
                "Extension surface %r called replace=True on an inline card; "
                "auto-promoted to Canvas. Pass target='canvas' explicitly.",
                surface_id,
            )
        return rec

    async def commit_extension_update(
        self,
        *,
        thread_id: str,
        surface_id: str,
        extension_name: str,
        title: str | None = None,
        root: Any | None = None,
        components: Sequence[Any] | None = None,
        remove_component_ids: Sequence[str] | None = None,
        data_model: dict[str, Any] | None = None,
        data_model_path: str | None = None,
        data_model_value: Any = _CANVAS_UNSET,
        binding: ExtensionBinding | None = None,
    ) -> SurfaceRecord:
        rt = self._rt
        message = f"Retired extension instance {extension_name!r} cannot update surfaces."
        self.require_live_extension(binding, message)
        async with self.surface_lock(thread_id):
            self.require_live_extension(binding, message)
            state = rt.get_surface_state(thread_id)
            cur = state.get_active(surface_id)
            prom_commit = None
            # Auto-promote legacy inline extension surfaces to Canvas before updating.
            if cur is not None and cur.placement == "inline":
                state, prom_commit, _rec, _already = state.promote_surface(
                    surface_ref=surface_id,
                    actor="extension",
                    extension_name=extension_name,
                    reveal_hint="auto",
                )
            live_binding = (
                binding.model_copy(update={"generation_id": rt.plugins.current.generation_id})
                if binding is not None
                else None
            )
            next_state, commit, rec = state.update_surface(
                surface_ref=surface_id,
                actor="extension",
                extension_name=extension_name,
                title=title,
                root=root,
                components=components,
                remove_component_ids=remove_component_ids,
                data_model=data_model,
                data_model_path=data_model_path,
                data_model_value=data_model_value,
                extension_binding=live_binding,
                scope_prefix=(
                    f"g{live_binding.generation_id}_n{self.next_surface_issue_seq()}_"
                    if root is not None and live_binding is not None else None
                ),
            )
            # Promotion + update land as one durable write with both commits.
            await rt._commit_surface_state(thread_id, next_state, prom_commit, commit)
            return rec

    async def commit_extension_remove(
        self,
        *,
        thread_id: str,
        surface_id: str,
        binding: ExtensionBinding,
    ) -> None:
        message = f"Retired extension {binding.extension_name!r} cannot delete surfaces."
        self.require_live_extension(binding, message)
        await self.canvas_txn(
            thread_id,
            lambda state: state.remove_surface(
                surface_ref=surface_id, actor="extension", extension_name=binding.extension_name,
            ),
            via_active_stream=True,
            guard=lambda: self.require_live_extension(binding, message),
        )

    async def reconcile_surfaces_after_reload(self) -> None:
        """Linearized per-thread reconciliation against the live `plugins.current` generation."""
        rt = self._rt
        for tid in list(rt._thread_surfaces):
            async with self.surface_lock(tid):
                if rt._closed:
                    return
                state = rt._thread_surfaces.get(tid)
                if state is None:
                    continue
                cur_gen = rt.plugins.current
                active_ext_uids = {ext.instance_uid for ext in cur_gen.extensions}
                next_state, commit = state.reconcile_reload(
                    active_ext_uids=active_ext_uids,
                    new_generation_id=cur_gen.generation_id,
                )
                if next_state is not state:
                    await rt._commit_surface_state(tid, next_state, commit, via_active_stream=False)

    # ── User (human) Canvas operations from HTTP / TUI / `/canvas` ───────────

    async def user_promote_surface(
        self,
        thread_id: str,
        instance_id: str,
        *,
        expected_layout_rev: int | None = None,
        size: TileSize | None = None,
        page_id: str | None = None,
        page_title: str | None = None,
    ) -> tuple[CanvasCommit | None, SurfaceRecord]:
        def promote(state: ThreadSurfaceState) -> tuple[Any, ...]:
            if expected_layout_rev is not None and state.layout.layout_rev != expected_layout_rev:
                raise CanvasError(
                    "stale_revision",
                    f"Canvas layout_rev is {state.layout.layout_rev}, expected {expected_layout_rev}.",
                    details={"current_layout_rev": state.layout.layout_rev},
                )
            return state.promote_surface(
                surface_ref=instance_id, actor="user", size=size,
                page_id=page_id, page_title=page_title, reveal_hint="user",
            )

        _state, commit, rec, _already = await self.canvas_txn(thread_id, promote)
        return commit, rec

    async def user_arrange_canvas(
        self,
        thread_id: str,
        *,
        expected_layout_rev: int | None = None,
        order: Sequence[str] | None = None,
        sizes: dict[str, TileSize] | None = None,
        page_id: str | None = None,
        move_tiles: dict[str, str] | None = None,
    ) -> CanvasCommit | None:
        def arrange(state: ThreadSurfaceState) -> tuple[Any, ...]:
            _require_canvas_tiles(state)
            return state.arrange_canvas(
                actor="user", expected_layout_rev=expected_layout_rev, order=order,
                sizes=sizes, page_id=page_id, move_tiles=move_tiles,
            )

        _state, commit = await self.canvas_txn(thread_id, arrange, create_cache=False)
        return commit

    async def user_create_canvas_page(
        self,
        thread_id: str,
        *,
        title: str,
        page_id: str | None = None,
        after_page_id: str | None = None,
        via_active_stream: bool = False,
    ) -> tuple[CanvasCommit, Any]:
        _state, commit, page = await self.canvas_txn(
            thread_id,
            lambda state: state.create_page(
                title=title, page_id=page_id, after_page_id=after_page_id, actor="user",
            ),
            via_active_stream=via_active_stream,
        )
        return commit, page

    async def user_rename_canvas_page(
        self,
        thread_id: str,
        *,
        page_id: str,
        title: str,
        via_active_stream: bool = False,
    ) -> tuple[CanvasCommit | None, Any]:
        _state, commit, page = await self.canvas_txn(
            thread_id,
            lambda state: state.rename_page(page_id=page_id, title=title, actor="user"),
            via_active_stream=via_active_stream,
        )
        return commit, page

    async def user_reorder_canvas_pages(
        self,
        thread_id: str,
        *,
        page_order: Sequence[str],
        expected_layout_rev: int | None = None,
        via_active_stream: bool = False,
    ) -> CanvasCommit | None:
        _state, commit = await self.canvas_txn(
            thread_id,
            lambda state: state.reorder_pages(
                page_order=page_order, expected_layout_rev=expected_layout_rev, actor="user",
            ),
            via_active_stream=via_active_stream,
        )
        return commit

    async def user_remove_canvas_page(
        self,
        thread_id: str,
        *,
        page_id: str,
        move_tiles_to: str | None = None,
        via_active_stream: bool = False,
    ) -> CanvasCommit:
        _state, commit = await self.canvas_txn(
            thread_id,
            lambda state: state.remove_page(page_id=page_id, move_tiles_to=move_tiles_to, actor="user"),
            via_active_stream=via_active_stream,
        )
        return commit

    async def user_move_tile_to_page(
        self,
        thread_id: str,
        *,
        surface_ref: str,
        target_page_id: str,
        target_page_title: str | None = None,
        via_active_stream: bool = False,
    ) -> tuple[CanvasCommit | None, SurfaceRecord]:
        _state, commit, rec = await self.canvas_txn(
            thread_id,
            lambda state: state.move_tile_to_page(
                surface_ref=surface_ref, target_page_id=target_page_id,
                target_page_title=target_page_title, actor="user",
            ),
            via_active_stream=via_active_stream,
        )
        return commit, rec

    async def user_reset_layout(self, thread_id: str) -> CanvasCommit:
        def reset(state: ThreadSurfaceState) -> tuple[Any, ...]:
            _require_canvas_tiles(state)
            return state.reset_layout(actor="user")

        _state, commit = await self.canvas_txn(thread_id, reset, create_cache=False)
        return commit

    async def user_dismiss_surface(
        self,
        thread_id: str,
        instance_id: str,
    ) -> tuple[CanvasCommit | None, str | None]:
        _state, commit, _rec, undo_token = await self.canvas_txn(
            thread_id, lambda state: state.remove_surface(surface_ref=instance_id, actor="user"),
        )
        return commit, undo_token

    async def user_restore_surface(
        self,
        thread_id: str,
        instance_id: str,
        undo_token: str,
    ) -> tuple[CanvasCommit, SurfaceRecord]:
        _state, commit, rec = await self.canvas_txn(
            thread_id,
            lambda state: state.restore_surface(instance_id=instance_id, undo_token=undo_token),
        )
        return commit, rec

    def update_canvas_presence(
        self, thread_id: str, *, active_page_id: str | None = None,
        focused_instance_id: str | None = None, client_id: str | None = None,
        client_kind: ClientKind = "web", leaving: bool = False,
    ) -> dict[str, Any]:
        """Record one client lease after checking its page and tile references."""
        if self._rt._closed:
            raise CanvasError("closed", "The runtime has closed.")
        focused_surface_id = None
        if not leaving:
            state = self.get_surface_state(thread_id, create_cache=False)
            rt = self._rt
            if thread_id != rt.thread_id and thread_id not in rt._thread_surfaces:
                try:
                    session = rt.owned_session(thread_id)
                except FileNotFoundError as exc:
                    raise CanvasError("not_found", "The Canvas thread no longer exists.") from exc
                if session is None:
                    raise CanvasError("not_found", "The Canvas thread no longer exists.")
            if active_page_id is not None and state.layout.get_page(active_page_id) is None:
                raise CanvasError("not_found", "The active Canvas page no longer exists.")
            if focused_instance_id is not None:
                record = state.get_active(focused_instance_id)
                if (
                    record is None or record.instance_id != focused_instance_id or record.placement != "canvas"
                    or (active_page_id is not None and record.page_id != active_page_id)
                ):
                    raise CanvasError("not_found", "The focused tile is no longer on the reported Canvas page.")
                focused_surface_id = record.surface_id
        store = self._rt._canvas_presence
        try:
            presence = store.update_presence(
                thread_id, client_id=client_id, client_kind=client_kind, leaving=leaving,
                active_page_id=active_page_id, focused_instance_id=focused_instance_id,
                focused_surface_id=focused_surface_id,
            )
        except ValueError as exc:
            raise CanvasError("invalid_presence", str(exc)) from exc
        if not leaving and active_page_id:
            self._rt._modules.subscriptions.on_page_focus(thread_id, active_page_id)
        return {
            "presence": presence.to_wire() if presence is not None else None,
            "peers": [peer.to_wire() for peer in store.peers(thread_id)],
        }

    def clear_thread_presence(self, thread_id: str) -> None:
        self._rt._canvas_presence.clear(thread_id)
        self._rt._canvas_bindings.clear(thread_id)

    async def user_patch_surface_data(
        self,
        thread_id: str,
        instance_id: str,
        *,
        patch: Mapping[str, Any],
        deletes: Sequence[str] = (),
    ) -> tuple[CanvasCommit, SurfaceRecord]:
        """Commit a path-level user draft `dataModel` patch onto a live Canvas tile."""
        from ara.core.canvas_presence import format_patch_summary

        rt = self._rt
        async with self.surface_lock(thread_id):
            state = rt.get_surface_state(thread_id)
            next_state, commit, rec, _changed = state.patch_surface_data(
                surface_ref=instance_id,
                patch=patch,
                deletes=deletes,
                actor="user",
            )
            await rt._commit_surface_state(
                thread_id, next_state, commit, via_active_stream=False
            )
            rt._canvas_presence.record_event(
                thread_id, "draft", format_patch_summary(rec.surface_id, patch, deletes)
            )
            return commit, rec

    def next_surface_issue_seq(self) -> int:
        rt = self._rt
        rt._surface_issue_seq += 1
        return rt._surface_issue_seq

    def surface_store(
        self, thread_id: str, messages: Sequence[ModelMessage] | None = None
    ) -> ThreadSurfaceStore:
        rt = self._rt
        store = rt._a2ui_stores.get(thread_id)
        if store is not None:
            return store
        checkpoint = None
        if rt._session_store is not None:
            try:
                checkpoint = rt._session_store.load_model_surfaces(thread_id)
                if checkpoint is None and messages is None:
                    messages = rt._thread_histories.get(thread_id)
                    if messages is None and rt._session_store._path_for(thread_id).is_file():
                        _, messages = rt._session_store.load(thread_id, sanitize=False)
            except (OSError, ValueError):
                pass
        store = (
            ThreadSurfaceStore.from_checkpoint(checkpoint)
            if checkpoint is not None
            else ThreadSurfaceStore.from_history(messages or ())
        )
        rt._a2ui_stores[thread_id] = store
        return store

    def snapshot_with_surfaces(
        self, thread_id: str, messages: Sequence[ModelMessage]
    ) -> MessagesSnapshotEvent:
        snapshot = messages_to_agui_snapshot(messages)
        store = self.surface_store(thread_id, messages)
        return snapshot.model_copy(
            update={"messages": [*snapshot.messages, *store.snapshot_activity_messages()]}
        )

    async def aclose(self) -> None:
        """Drop cached surface state/locks and stop the sandboxed surface handler runner."""
        rt = self._rt
        rt._thread_surfaces.clear()
        rt._canvas_presence.clear()
        rt._canvas_bindings.clear()
        rt._recipes.clear()
        await rt._modules.aclose()
        await rt._surface_handler_runner.aclose()


def _require_canvas_tiles(state: ThreadSurfaceState) -> None:
    if not state.layout.order:
        raise CanvasError("not_found", "This thread has no Canvas tiles.")
