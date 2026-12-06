"""Bounded depth-1 reactive graph: `on_change` (`input_digest` + cancel), visibility-gated `subscribe_on`, and changelog cursor polling."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager, ExitStack
from dataclasses import dataclass
from typing import Any, Literal

from pydantic_core import to_json

from ara.core.canvas import A2UIPayload, SurfaceRecord, ThreadSurfaceState
from ara.core.canvas.binding_spec import ToolBinding
from ara.core.canvas.pointers import apply_pointer_patch
from ara.core.codrive.args import normalize_mcp_result, resolve_binding_args
from ara.core.codrive.policy import ResolvedMCPToolInfo, allows_automatic_binding, canonical_args_json
from ara.core.modules.page_state import PageStateSnapshot, PageStateStore

logger = logging.getLogger(__name__)


def _matches_event_filter(match: Mapping[str, Any] | None, data: Mapping[str, Any]) -> bool:
    if not match:
        return True
    return all(data.get(k) == expected for k, expected in match.items())


def _canonical_sub_key(server: str, event: str, match: Mapping[str, Any] | None) -> tuple[str, str, str]:
    match_json = to_json(dict(match or {})).decode("utf-8") if match else "{}"
    return (server.strip(), event.strip(), match_json)


class OnChangeController:
    """Depth-1 reactive read executor triggered by `@page/*` changes (`input_digest` + superseding cancel).

    Strictly read-only (`allows_automatic_binding`), cancels any superseded in-flight fetch for the
    same `(scope_id, view_id, instance_id, action_id)`, and discards late responses whose
    `input_digest` no longer matches the latest issued digest. Never writes back to `PageState`.
    """

    def __init__(
        self,
        *,
        get_surface_lock: Callable[[str], AbstractAsyncContextManager[Any]],
        get_surface_state: Callable[[str], ThreadSurfaceState],
        commit_surface_state: Callable[..., Awaitable[Any]],
        resolve_mcp_tool: Callable[[str], Awaitable[ResolvedMCPToolInfo | None]],
        page_states: PageStateStore,
        is_open: Callable[[], bool],
    ) -> None:
        self._lock = get_surface_lock
        self._state = get_surface_state
        self._commit = commit_surface_state
        self._resolve = resolve_mcp_tool
        self._page_states = page_states
        self._is_open = is_open
        self._latest_digest: dict[tuple[str, str, str, str], str] = {}
        self._inflight: dict[tuple[str, str, str, str], asyncio.Task[Any]] = {}

    def clear(self, scope_id: str | None = None) -> None:
        for key in tuple(self._inflight):
            if scope_id is None or key[0] == scope_id:
                task = self._inflight.pop(key, None)
                if task is not None and not task.done():
                    task.cancel()
        for key in tuple(self._latest_digest):
            if scope_id is None or key[0] == scope_id:
                self._latest_digest.pop(key, None)

    async def drain(self) -> None:
        tasks = list(self._inflight.values())
        self._inflight.clear()
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def schedule_for_change(
        self,
        snapshot: PageStateSnapshot,
        changed_paths: list[str],
    ) -> list[asyncio.Task[Any]]:
        """Schedule read-only `on_change` bindings matching `changed_paths` (cancelling superseded runs)."""
        if not self._is_open():
            return []
        changed_set = set(changed_paths)
        state = self._state(snapshot.scope_id)
        scheduled: list[asyncio.Task[Any]] = []
        for rec in state.active_canvas_records():
            if rec.owner_kind not in ("model", "module") or rec.stale or not isinstance(rec.payload, A2UIPayload):
                continue
            for action_id, binding in rec.payload.tool_bindings.items():
                if not binding.on_change:
                    continue
                if not any(
                    cp == watched or cp.startswith(f"{watched}/") or watched.startswith(f"{cp}/")
                    for watched in binding.on_change
                    for cp in changed_set
                ):
                    continue
                key = (snapshot.scope_id, snapshot.view_id, rec.instance_id, action_id)
                prior = self._inflight.pop(key, None)
                if prior is not None and not prior.done():
                    prior.cancel()
                task = asyncio.create_task(
                    self._execute_one(snapshot, rec.instance_id, action_id, binding),
                )
                self._inflight[key] = task
                task.add_done_callback(lambda t, k=key: self._inflight.pop(k, None) if self._inflight.get(k) is t else None)
                scheduled.append(task)
        return scheduled

    async def _execute_one(
        self,
        snapshot: PageStateSnapshot,
        instance_id: str,
        action_id: str,
        binding: ToolBinding,
    ) -> bool:
        key = (snapshot.scope_id, snapshot.view_id, instance_id, action_id)
        state = self._state(snapshot.scope_id)
        rec = state.get_active(instance_id)
        if rec is None or not isinstance(rec.payload, A2UIPayload):
            return False
        args = resolve_binding_args(
            binding,
            event_context=None,
            data_model=rec.payload.data_model,
            page_state=snapshot.data,
        )
        # Skip invocation if a mapped @page/* input was cleared/omitted and no args remain.
        if binding.input_map and not args:
            self._latest_digest.pop(key, None)
            return False
        digest = hashlib.sha256(canonical_args_json(args).encode("utf-8")).hexdigest()[:24]
        self._latest_digest[key] = digest

        tool = await self._resolve(binding.tool)
        if tool is None or tool.handle is None or not allows_automatic_binding(binding, tool):
            return False
        if self._latest_digest.get(key) != digest or not self._is_open():
            return False

        with ExitStack() as lease:
            lease.enter_context(tool.lease())
            if not tool.is_current() or not self._is_open():
                return False
            try:
                raw = await tool.handle(args, snapshot.scope_id)
                result, error = normalize_mcp_result(raw), None
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                result, error = None, str(exc) or type(exc).__name__

        # Discard stale arrivals whose `input_digest` no longer matches the latest user selection.
        if self._latest_digest.get(key) != digest or not self._is_open():
            return False

        async with self._lock(snapshot.scope_id):
            if self._latest_digest.get(key) != digest or not self._is_open():
                return False
            cur_state = self._state(snapshot.scope_id)
            cur_rec = cur_state.get_active(instance_id)
            if cur_rec is None or not isinstance(cur_rec.payload, A2UIPayload):
                return False
            patch: dict[str, Any] = {}
            if error is None and binding.result_path is not None:
                patch[binding.result_path] = result
            if binding.error_path is not None:
                patch[binding.error_path] = error or ""
            if binding.loading_path is not None:
                patch[binding.loading_path] = False
            if not patch:
                return True
            next_dm = apply_pointer_patch(cur_rec.payload.data_model, patch)
            next_state, commit, _ = cur_state.update_surface(
                surface_ref=instance_id, actor="user", data_model=next_dm,
            )
            await self._commit(snapshot.scope_id, next_state, commit, via_active_stream=False)
            return True


@dataclass(frozen=True, slots=True)
class SubscriptionTarget:
    scope_id: str
    instance_id: str
    page_id: str
    kind: Literal["recipe", "binding"]
    target_name: str
    match: tuple[tuple[str, Any], ...] = ()


@dataclass
class _CoalescedSlot:
    pending: bool = False
    running: bool = False
    first_queued_at: float = 0.0
    last_started_at: float = 0.0
    timer_task: asyncio.Task[None] | None = None
    run_task: asyncio.Task[None] | None = None


class SubscriptionCoalescer:
    """Visibility-gated, refcounted `subscribe_on` (`mode: "refresh"`) coalescer and rate limiter.

    Enforces:
    - Refcounted `(server, event, match)` registry with zero orphan entries on tile removal/close.
    - Visibility gating: unseen pages are marked dirty and refresh immediately on focus.
    - Trailing debounce (250ms default), max-wait (1s default), <=1 start/sec per binding,
      <=8 starts/sec per scope, and max 1 running + 1 pending per target.
    """

    def __init__(
        self,
        *,
        is_page_visible: Callable[[str, str], bool],
        run_recipe: Callable[[str, str], Awaitable[Any]],
        run_binding: Callable[[str, str, str], Awaitable[Any]],
        is_open: Callable[[], bool],
        debounce_s: float = 0.25,
        max_wait_s: float = 1.0,
        min_binding_interval_s: float = 1.0,
        max_scope_starts_per_sec: int = 8,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._is_visible = is_page_visible
        self._run_recipe = run_recipe
        self._run_binding = run_binding
        self._is_open = is_open
        self._debounce_s = debounce_s
        self._max_wait_s = max_wait_s
        self._min_interval_s = min_binding_interval_s
        self._max_scope_rate = max_scope_starts_per_sec
        self._clock = clock

        self._by_event: dict[tuple[str, str, str], set[SubscriptionTarget]] = {}
        self._by_scope: dict[str, set[tuple[tuple[str, str, str], SubscriptionTarget]]] = {}
        self._slots: dict[tuple[str, str, str, str], _CoalescedSlot] = {}
        self._dirty_pages: dict[tuple[str, str], set[SubscriptionTarget]] = {}
        self._scope_starts: dict[str, deque[float]] = {}

    def refcount(self) -> int:
        return sum(len(targets) for targets in self._by_event.values())

    def dirty_pages(self) -> set[tuple[str, str]]:
        return set(self._dirty_pages.keys())

    def sync_scope(self, scope_id: str, state: ThreadSurfaceState) -> None:
        """Reconcile all `subscribe_on` declarations for `scope_id` against current active tiles."""
        self.remove_scope(scope_id)
        if not self._is_open():
            return
        for rec in state.active_canvas_records():
            if rec.owner_kind not in ("model", "module") or rec.stale or not isinstance(rec.payload, A2UIPayload):
                continue
            self._register_tile_subscriptions(scope_id, rec)

    def _register_tile_subscriptions(self, scope_id: str, rec: SurfaceRecord) -> None:
        assert isinstance(rec.payload, A2UIPayload)
        for action_id, binding in rec.payload.tool_bindings.items():
            for sub in binding.subscribe_on:
                self._add_target(
                    sub.server,
                    sub.event,
                    sub.match,
                    SubscriptionTarget(
                        scope_id=scope_id,
                        instance_id=rec.instance_id,
                        page_id=rec.page_id,
                        kind="binding",
                        target_name=action_id,
                        match=tuple(sorted(sub.match.items())),
                    ),
                )
        rb = rec.payload.recipe_binding
        if rb is not None:
            for sub in rb.subscribe_on:
                self._add_target(
                    sub.server,
                    sub.event,
                    sub.match,
                    SubscriptionTarget(
                        scope_id=scope_id,
                        instance_id=rec.instance_id,
                        page_id=rec.page_id,
                        kind="recipe",
                        target_name=rb.recipe,
                        match=tuple(sorted(sub.match.items())),
                    ),
                )

    def _add_target(
        self,
        server: str,
        event: str,
        match: Mapping[str, Any],
        target: SubscriptionTarget,
    ) -> None:
        key = _canonical_sub_key(server, event, match)
        self._by_event.setdefault(key, set()).add(target)
        self._by_scope.setdefault(target.scope_id, set()).add((key, target))

    def remove_scope(self, scope_id: str) -> None:
        entries = self._by_scope.pop(scope_id, set())
        for key, target in entries:
            bucket = self._by_event.get(key)
            if bucket is not None:
                bucket.discard(target)
                if not bucket:
                    self._by_event.pop(key, None)
        for dp in tuple(self._dirty_pages):
            if dp[0] == scope_id:
                self._dirty_pages.pop(dp, None)
        for skey in tuple(self._slots):
            if skey[0] == scope_id:
                slot = self._slots.pop(skey)
                if slot.timer_task is not None and not slot.timer_task.done():
                    slot.timer_task.cancel()
                if slot.run_task is not None and not slot.run_task.done():
                    slot.run_task.cancel()

    def on_event(self, server: str, event: str, data: Mapping[str, Any] | None = None) -> int:
        """Route one push or polled event into matching visible targets (or mark unseen pages dirty)."""
        if not self._is_open():
            return 0
        payload = data or {}
        matched = 0
        for (srv, ev_name, _), targets in list(self._by_event.items()):
            if srv != server or ev_name != event:
                continue
            for target in list(targets):
                if not _matches_event_filter(dict(target.match), payload):
                    continue
                matched += 1
                if self._is_visible(target.scope_id, target.page_id):
                    self._schedule_target(target)
                else:
                    self._dirty_pages.setdefault((target.scope_id, target.page_id), set()).add(target)
        return matched

    def on_page_focus(self, scope_id: str, page_id: str) -> int:
        """Flush dirty targets for `(scope_id, page_id)` immediately when an operator focuses the page."""
        dirty = self._dirty_pages.pop((scope_id, page_id), None)
        if not dirty or not self._is_open():
            return 0
        for target in dirty:
            self._schedule_target(target, immediate=True)
        return len(dirty)

    def _slot_key(self, target: SubscriptionTarget) -> tuple[str, str, str, str]:
        return (target.scope_id, target.instance_id, target.kind, target.target_name)

    def _schedule_target(self, target: SubscriptionTarget, *, immediate: bool = False) -> None:
        key = self._slot_key(target)
        now = self._clock()
        slot = self._slots.setdefault(key, _CoalescedSlot())
        slot.pending = True
        if slot.first_queued_at == 0.0:
            slot.first_queued_at = now
        if slot.running:
            return
        if slot.timer_task is not None and not slot.timer_task.done():
            slot.timer_task.cancel()
        delay = 0.0 if immediate else min(
            self._debounce_s,
            max(0.0, self._max_wait_s - (now - slot.first_queued_at)),
        )
        slot.timer_task = asyncio.create_task(self._wait_and_run(key, target, delay))

    async def _wait_and_run(
        self,
        key: tuple[str, str, str, str],
        target: SubscriptionTarget,
        delay: float,
    ) -> None:
        try:
            if delay > 0:
                await asyncio.sleep(delay)
            await self._drain_slot(key, target)
        except asyncio.CancelledError:
            raise

    async def _drain_slot(
        self,
        key: tuple[str, str, str, str],
        target: SubscriptionTarget,
    ) -> None:
        slot = self._slots.get(key)
        if slot is None or slot.running:
            return
        slot.running = True
        try:
            while slot.pending and self._is_open() and self._slots.get(key) is slot:
                wait_s = self._rate_limit_wait(target.scope_id, slot)
                if wait_s > 0:
                    await asyncio.sleep(wait_s)
                    if not self._is_open() or self._slots.get(key) is not slot:
                        return
                slot.pending = False
                slot.first_queued_at = 0.0
                now = self._clock()
                slot.last_started_at = now
                self._scope_starts.setdefault(target.scope_id, deque()).append(now)
                try:
                    if target.kind == "recipe":
                        await self._run_recipe(target.scope_id, target.target_name)
                    else:
                        await self._run_binding(target.scope_id, target.instance_id, target.target_name)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.debug("Subscription refresh failed for %s", target, exc_info=True)
        finally:
            slot.running = False

    def _rate_limit_wait(self, scope_id: str, slot: _CoalescedSlot) -> float:
        now = self._clock()
        wait = 0.0
        if slot.last_started_at > 0.0:
            wait = max(wait, self._min_interval_s - (now - slot.last_started_at))
        starts = self._scope_starts.setdefault(scope_id, deque())
        while starts and now - starts[0] >= 1.0:
            starts.popleft()
        if len(starts) >= self._max_scope_rate:
            wait = max(wait, 1.0 - (now - starts[0]))
        return max(0.0, wait)

    async def flush_pending(self) -> None:
        """Await any scheduled timer/run tasks (helper for deterministic tests)."""
        tasks = [
            t
            for slot in list(self._slots.values())
            for t in (slot.timer_task, slot.run_task)
            if t is not None and not t.done()
        ]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def aclose(self) -> None:
        self._by_event.clear()
        self._by_scope.clear()
        self._dirty_pages.clear()
        tasks: list[asyncio.Task[Any]] = []
        for slot in list(self._slots.values()):
            for t in (slot.timer_task, slot.run_task):
                if t is not None and not t.done():
                    t.cancel()
                    tasks.append(t)
        self._slots.clear()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


class ChangeLogCursorPoller:
    """Authenticated read-only cursor poller (e.g., `netbox:list_changelog`) feeding `SubscriptionCoalescer`."""

    def __init__(
        self,
        *,
        server_name: str,
        tool_spec: str,
        event_name: str = "changelog",
        resolve_mcp_tool: Callable[[str], Awaitable[ResolvedMCPToolInfo | None]],
        on_event: Callable[[str, str, Mapping[str, Any]], int],
        is_open: Callable[[], bool],
        poll_interval_s: float = 5.0,
    ) -> None:
        self._server_name = server_name
        self._tool_spec = tool_spec
        self._event_name = event_name
        self._resolve = resolve_mcp_tool
        self._on_event = on_event
        self._is_open = is_open
        self._poll_interval_s = poll_interval_s
        self._cursor: int | None = None
        self._seen_ids: deque[int] = deque(maxlen=512)
        self._task: asyncio.Task[None] | None = None

    @property
    def cursor(self) -> int | None:
        return self._cursor

    async def poll_once(self) -> list[dict[str, Any]]:
        """Execute one cursor poll, advance `cursor` monotonically, and emit new entries."""
        if not self._is_open():
            return []
        tool = await self._resolve(self._tool_spec)
        if tool is None or tool.handle is None or not tool.read_only or tool.destructive:
            return []
        args: dict[str, Any] = {"limit": 50}
        if self._cursor is not None:
            args["after_id"] = self._cursor
        with ExitStack() as lease:
            lease.enter_context(tool.lease())
            if not tool.is_current() or not self._is_open():
                return []
            raw = await tool.handle(args, f"poller:{self._server_name}")
        normalized = normalize_mcp_result(raw)
        if not isinstance(normalized, Mapping):
            return []
        items = normalized.get("items") or []
        new_entries: list[dict[str, Any]] = []
        for entry in items:
            if not isinstance(entry, Mapping):
                continue
            cid = entry.get("changelog_id")
            if isinstance(cid, int):
                if cid in self._seen_ids:
                    continue
                self._seen_ids.append(cid)
                if self._cursor is None or cid > self._cursor:
                    self._cursor = cid
            entry_dict = dict(entry)
            new_entries.append(entry_dict)
            self._on_event(self._server_name, self._event_name, entry_dict)
        last_id = normalized.get("last_id")
        if isinstance(last_id, int) and (self._cursor is None or last_id > self._cursor):
            self._cursor = last_id
        return new_entries

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop())

    async def _loop(self) -> None:
        while self._is_open():
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.debug("Cursor poller error for %s", self._tool_spec, exc_info=True)
            await asyncio.sleep(self._poll_interval_s)

    async def aclose(self) -> None:
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
