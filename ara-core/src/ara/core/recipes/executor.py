"""Read-only MCP execution, multi-page pagination, and atomic tile projection for Query Recipes."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, ExitStack
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from ara.core.canvas import A2UIPayload, SurfaceRecord, ThreadSurfaceState
from ara.core.canvas.pointers import apply_pointer_patch, get_json_pointer
from ara.core.codrive.activity import CanvasActivityEvent
from ara.core.codrive.args import normalize_mcp_result
from ara.core.codrive.policy import ResolvedMCPToolInfo
from ara.core.recipes.runtime import (
    PureFunctionRunner,
    RecipeRunResult,
    SourceOutcome,
    resolve_source_args,
    run_recipe_transform,
)
from ara.core.recipes.spec import QueryRecipe, RecipeError, RecipeSource, RecipeTileBinding
from ara.core.template_library.validation import validate_against_json_schema

logger = logging.getLogger(__name__)
_MISSING = object()


def _extract_raw_mcp_dict(result: Any) -> Any:
    """Normalize MCP tool outputs while preserving full paginated pages (avoiding premature preview truncation)."""
    if isinstance(result, (dict, list, str, int, float, bool)) or result is None:
        return result
    structured = getattr(result, "structured_content", None)
    if structured is not None:
        return structured
    return normalize_mcp_result(result)


class RecipeExecutor:
    """Executes versioned read-only `QueryRecipe`s once per refresh and projects results onto bound tiles."""

    def __init__(
        self,
        *,
        get_surface_lock: Callable[[str], AbstractAsyncContextManager[Any]],
        get_surface_state: Callable[[str], ThreadSurfaceState],
        commit_surface_state: Callable[..., Awaitable[Any]],
        publish_activity: Callable[[str, CanvasActivityEvent], None],
        resolve_mcp_tool: Callable[[str], Awaitable[ResolvedMCPToolInfo | None]],
        run_pure_function: PureFunctionRunner,
        is_open: Callable[[], bool],
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._lock = get_surface_lock
        self._state = get_surface_state
        self._commit = commit_surface_state
        self._publish = publish_activity
        self._resolve = resolve_mcp_tool
        self._run_pure = run_pure_function
        self._is_open = is_open
        self._clock = clock or (lambda: datetime.now(UTC))
        self._last_complete_as_of: dict[tuple[str, str], str] = {}
        self._inflight: set[asyncio.Task[Any]] = set()
        self._slots = asyncio.Semaphore(4)

    def clear(self, thread_id: str | None = None) -> None:
        if thread_id is None:
            self._last_complete_as_of.clear()
        else:
            for key in tuple(self._last_complete_as_of):
                if key[0] == thread_id:
                    self._last_complete_as_of.pop(key, None)

    async def drain(self) -> None:
        current = asyncio.current_task()
        inflight = self._inflight - {current}
        for task in inflight:
            task.cancel()
        if inflight:
            await asyncio.gather(*inflight, return_exceptions=True)

    async def _track[T](self, op: Awaitable[T]) -> T:
        task = asyncio.current_task()
        assert task is not None
        self._inflight.add(task)
        try:
            return await op
        finally:
            self._inflight.discard(task)

    async def _invoke_source_page(
        self,
        thread_id: str,
        tool_spec: str,
        args: dict[str, Any],
    ) -> tuple[Any, ResolvedMCPToolInfo]:
        tool = await self._resolve(tool_spec)
        if tool is None or tool.handle is None:
            raise RecipeError("missing_tool", f"MCP tool {tool_spec!r} is not connected.")
        if not tool.read_only or tool.destructive:
            raise RecipeError(
                "non_readonly_tool",
                f"Recipe source tool {tool_spec!r} must be read-only (readOnlyHint=True, destructiveHint=False).",
            )
        with ExitStack() as stack:
            stack.enter_context(tool.lease())
            if not tool.is_current() or not self._is_open():
                raise RecipeError("tool_reloaded", f"MCP tool {tool_spec!r} reloaded before invocation.")
            raw = await tool.handle(args, thread_id)
        return _extract_raw_mcp_dict(raw), tool

    @staticmethod
    def _drift_fields(source: RecipeSource, tool: ResolvedMCPToolInfo | None) -> dict[str, Any]:
        expected = source.schema_digest
        actual = tool.schema_digest if tool is not None and tool.schema_digest else None
        if expected and actual and expected != actual:
            return {
                "schema_drifted": True,
                "expected_schema_digest": expected,
                "actual_schema_digest": actual,
            }
        return {}

    async def check_recipe_compatibility(
        self, recipes: Mapping[str, QueryRecipe],
    ) -> list[dict[str, Any]]:
        """Check whether connected MCP tools satisfy every recipe's sources and pinned schema digests."""
        warnings: list[dict[str, Any]] = []
        for recipe_name, recipe in recipes.items():
            for src_name, source in recipe.sources.items():
                tool = await self._resolve(source.tool)
                if tool is None or tool.handle is None:
                    warnings.append({
                        "recipe": recipe_name,
                        "source": src_name,
                        "tool": source.tool,
                        "code": "missing_tool",
                        "message": f"MCP tool {source.tool!r} is not connected.",
                    })
                    continue
                if source.schema_digest and tool.schema_digest and tool.schema_digest != source.schema_digest:
                    warnings.append({
                        "recipe": recipe_name,
                        "source": src_name,
                        "tool": source.tool,
                        "code": "schema_drift",
                        "expectedSchemaDigest": source.schema_digest,
                        "actualSchemaDigest": tool.schema_digest,
                        "message": f"MCP tool {source.tool!r} schema changed since this Live Module was saved.",
                    })
        return warnings

    async def _fetch_source(
        self,
        thread_id: str,
        source: RecipeSource,
        *,
        params: Mapping[str, Any],
        as_of: datetime,
    ) -> SourceOutcome:
        try:
            base_args = resolve_source_args(source.args, params=params, as_of=as_of)
        except RecipeError as exc:
            return SourceOutcome(ok=False, error_code=exc.code, error=exc.message)

        if not source.paginate:
            try:
                data, tool = await self._invoke_source_page(thread_id, source.tool, base_args)
            except RecipeError as exc:
                return SourceOutcome(ok=False, error_code=exc.code, error=exc.message)
            except Exception as exc:
                return SourceOutcome(ok=False, error_code="source_error", error=str(exc) or type(exc).__name__)
            items = list(data.get(source.items_key) or []) if isinstance(data, Mapping) else []
            return SourceOutcome(
                ok=True, data=data, items=items, pages_fetched=1, truncated=False,
                **self._drift_fields(source, tool),
            )

        merged_items: list[Any] = []
        last_data: Any = None
        last_tool: ResolvedMCPToolInfo | None = None
        offset: Any = base_args.get(source.offset_arg, 0)
        pages = 0
        truncated = False
        while pages < source.max_pages:
            page_args = {**base_args, source.limit_arg: source.page_size, source.offset_arg: offset}
            try:
                data, last_tool = await self._invoke_source_page(thread_id, source.tool, page_args)
            except RecipeError as exc:
                return SourceOutcome(
                    ok=False,
                    data=last_data,
                    items=merged_items,
                    pages_fetched=pages,
                    truncated=True,
                    error_code=exc.code,
                    error=exc.message,
                    **self._drift_fields(source, last_tool),
                )
            except Exception as exc:
                return SourceOutcome(
                    ok=False,
                    data=last_data,
                    items=merged_items,
                    pages_fetched=pages,
                    truncated=True,
                    error_code="source_error",
                    error=str(exc) or type(exc).__name__,
                    **self._drift_fields(source, last_tool),
                )
            pages += 1
            last_data = data
            if isinstance(data, Mapping):
                page_items = data.get(source.items_key)
                if isinstance(page_items, list):
                    merged_items.extend(page_items)
                nxt = data.get(source.next_offset_key)
                if nxt is None or nxt == offset:
                    break
                offset = nxt
                if pages >= source.max_pages:
                    truncated = True
                    break
            else:
                break
        if isinstance(last_data, Mapping):
            merged_data = {**dict(last_data), source.items_key: merged_items, "truncated": truncated}
        else:
            merged_data = last_data
        return SourceOutcome(
            ok=True,
            data=merged_data,
            items=merged_items,
            pages_fetched=pages,
            truncated=truncated,
            **self._drift_fields(source, last_tool),
        )

    async def execute_recipe_spec(
        self,
        thread_id: str,
        recipe_name: str,
        recipe: QueryRecipe,
        *,
        params: Mapping[str, Any] | None = None,
    ) -> RecipeRunResult:
        """Fetch all read-only sources once at a single `as_of` and run Monty `transform`."""
        as_of = self._clock()
        as_of_iso = as_of.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
        key = (thread_id, recipe_name)
        last_complete = self._last_complete_as_of.get(key)

        merged_params: dict[str, Any] = {**recipe.defaults, **dict(params or {})}
        if recipe.inputs_schema is not None:
            try:
                validate_against_json_schema(merged_params, recipe.inputs_schema, label=f"Recipe {recipe_name!r} inputs")
            except Exception as exc:
                return RecipeRunResult(
                    ok=False,
                    recipe_name=recipe_name,
                    as_of=as_of_iso,
                    degraded=True,
                    error=str(exc),
                    last_complete_as_of=last_complete,
                )

        source_names = list(recipe.sources.keys())
        fetched = await asyncio.gather(
            *(
                self._fetch_source(thread_id, recipe.sources[name], params=merged_params, as_of=as_of)
                for name in source_names
            )
        )
        outcomes = dict(zip(source_names, fetched, strict=True))
        required_failures = [
            (name, outcomes[name])
            for name in source_names
            if recipe.sources[name].required and not outcomes[name].ok
        ]
        drifted_sources = [name for name in source_names if outcomes[name].schema_drifted]
        degraded = any(not src.ok or src.truncated or src.schema_drifted for src in outcomes.values())

        if required_failures:
            fail_code = (
                "missing_tool"
                if any(src.error_code == "missing_tool" for _, src in required_failures)
                else "source_error"
            )
            return RecipeRunResult(
                ok=False,
                recipe_name=recipe_name,
                as_of=as_of_iso,
                degraded=True,
                output=None,
                error="Required source failure: " + "; ".join(f"{name}: {src.error}" for name, src in required_failures),
                error_code=fail_code,
                sources=outcomes,
                last_complete_as_of=last_complete,
            )

        try:
            output = await run_recipe_transform(
                self._run_pure,
                recipe.transform_code,
                sources=outcomes,
                params=merged_params,
                as_of=as_of,
            )
            if recipe.output_schema is not None:
                validate_against_json_schema(output, recipe.output_schema, label=f"Recipe {recipe_name!r} output")
        except Exception as exc:
            err_code = "schema_drift" if drifted_sources else (exc.code if isinstance(exc, RecipeError) else "transform_failed")
            err_msg = str(exc)
            if drifted_sources:
                drifted_tools = ", ".join(f"{n} ({recipe.sources[n].tool})" for n in drifted_sources)
                err_msg = (
                    f"Upstream MCP tool schema drifted for {drifted_tools}; "
                    f"re-inspect tool schemas or repair this Live Module with CoDriver. Detail: {err_msg}"
                )
            return RecipeRunResult(
                ok=False,
                recipe_name=recipe_name,
                as_of=as_of_iso,
                degraded=True,
                output=None,
                error=err_msg,
                error_code=err_code,
                sources=outcomes,
                last_complete_as_of=last_complete,
            )

        if not degraded:
            self._last_complete_as_of[key] = as_of_iso
            last_complete = as_of_iso
        return RecipeRunResult(
            ok=True,
            recipe_name=recipe_name,
            as_of=as_of_iso,
            degraded=degraded,
            output=output,
            error=None,
            error_code="schema_drift" if drifted_sources else None,
            sources=outcomes,
            last_complete_as_of=last_complete,
        )

    def _bound_records(
        self,
        state: ThreadSurfaceState,
        recipe_name: str,
        instance_ids: set[str] | None = None,
    ) -> list[tuple[SurfaceRecord, RecipeTileBinding]]:
        out: list[tuple[SurfaceRecord, RecipeTileBinding]] = []
        for rec in state.active_canvas_records():
            if instance_ids is not None and rec.instance_id not in instance_ids:
                continue
            if rec.owner_kind not in ("model", "module") or rec.stale or not isinstance(rec.payload, A2UIPayload):
                continue
            rb = rec.payload.recipe_binding
            if rb is not None and rb.recipe == recipe_name:
                out.append((rec, rb))
        return out

    async def _set_loading(
        self,
        thread_id: str,
        recipe_name: str,
        *,
        actor: Literal["user", "model"],
        call_id: str,
        instance_ids: set[str] | None = None,
    ) -> list[tuple[SurfaceRecord, RecipeTileBinding]]:
        async with self._lock(thread_id):
            if not self._is_open():
                return []
            state = self._state(thread_id)
            bound = self._bound_records(state, recipe_name, instance_ids)
            for rec, rb in bound:
                self._publish(
                    thread_id,
                    CanvasActivityEvent(
                        call_id=call_id,
                        thread_id=thread_id,
                        instance_id=rec.instance_id,
                        surface_id=rec.surface_id,
                        page_id=rec.page_id,
                        action_id=rb.refresh_action or f"recipe:{recipe_name}",
                        actor=actor,
                        tool=f"recipe:{recipe_name}",
                        phase="running",
                    ),
                )
                if rb.loading_path is not None:
                    assert isinstance(rec.payload, A2UIPayload)
                    next_data = apply_pointer_patch(rec.payload.data_model, {rb.loading_path: True})
                    state, commit, _ = state.update_surface(
                        surface_ref=rec.instance_id, actor=actor, data_model=next_data,
                    )
                    await self._commit(thread_id, state, commit, via_active_stream=False)
            return bound

    async def _project_result(
        self,
        thread_id: str,
        recipe_name: str,
        result: RecipeRunResult,
        *,
        actor: Literal["user", "model"],
        call_id: str,
        instance_ids: set[str] | None = None,
    ) -> None:
        async with self._lock(thread_id):
            if not self._is_open():
                return
            state = self._state(thread_id)
            bound = self._bound_records(state, recipe_name, instance_ids)
            status_val = result.status_payload()
            for rec, rb in bound:
                assert isinstance(rec.payload, A2UIPayload)
                patch: dict[str, Any] = {}
                if result.ok and result.output is not None:
                    if rb.projections:
                        for tile_ptr, src_ptr in rb.projections.items():
                            val = get_json_pointer(result.output, src_ptr, _MISSING)
                            if val is not _MISSING:
                                patch[tile_ptr] = val
                    elif rb.result_path is not None:
                        patch[rb.result_path] = result.output
                if rb.status_path is not None:
                    patch[rb.status_path] = status_val
                if rb.error_path is not None:
                    patch[rb.error_path] = result.error or ""
                if rb.loading_path is not None:
                    patch[rb.loading_path] = False
                if patch:
                    next_data = apply_pointer_patch(rec.payload.data_model, patch)
                    state, commit, _ = state.update_surface(
                        surface_ref=rec.instance_id, actor=actor, data_model=next_data,
                    )
                    await self._commit(thread_id, state, commit, via_active_stream=False)
                self._publish(
                    thread_id,
                    CanvasActivityEvent(
                        call_id=call_id,
                        thread_id=thread_id,
                        instance_id=rec.instance_id,
                        surface_id=rec.surface_id,
                        page_id=rec.page_id,
                        action_id=rb.refresh_action or f"recipe:{recipe_name}",
                        actor=actor,
                        tool=f"recipe:{recipe_name}",
                        phase="completed" if result.ok else "failed",
                        summary=result.error or f"refreshed {recipe_name}",
                    ),
                )

    async def run_recipe(
        self,
        thread_id: str,
        recipe_name: str,
        *,
        params: Mapping[str, Any] | None = None,
        actor: Literal["user", "model"] = "user",
        instance_ids: Sequence[str] | None = None,
    ) -> RecipeRunResult:
        """Execute a registered thread recipe once and project results onto all bound tiles."""
        async def _execute() -> RecipeRunResult:
            async with self._slots:
                async with self._lock(thread_id):
                    if not self._is_open():
                        raise LookupError("The runtime has closed.")
                    recipe = self._state(thread_id).recipes.get(recipe_name)
                if recipe is None:
                    raise LookupError(f"Query recipe {recipe_name!r} is not registered on this thread.")
                call_id = f"rcp_{uuid4().hex[:10]}"
                allowed = set(instance_ids) if instance_ids is not None else None
                await self._set_loading(thread_id, recipe_name, actor=actor, call_id=call_id, instance_ids=allowed)
                result = await self.execute_recipe_spec(thread_id, recipe_name, recipe, params=params)
                await self._project_result(
                    thread_id, recipe_name, result, actor=actor, call_id=call_id, instance_ids=allowed,
                )
                return result

        return await self._track(_execute())

    async def hydrate_on_load(
        self,
        thread_id: str,
        instance_ids: Sequence[str] | None = None,
        *,
        params: Mapping[str, Any] | None = None,
    ) -> dict[str, RecipeRunResult]:
        """Run every distinct `on_load=True` recipe referenced by created/active Canvas tiles once."""
        if not self._is_open():
            return {}
        allowed = set(instance_ids) if instance_ids is not None else None
        state = self._state(thread_id)
        recipe_names: list[str] = []
        seen: set[str] = set()
        for rec in state.active_canvas_records():
            if allowed is not None and rec.instance_id not in allowed:
                continue
            if rec.owner_kind not in ("model", "module") or rec.stale or not isinstance(rec.payload, A2UIPayload):
                continue
            rb = rec.payload.recipe_binding
            if rb is not None and rb.on_load and rb.recipe in state.recipes and rb.recipe not in seen:
                seen.add(rb.recipe)
                recipe_names.append(rb.recipe)
        if not recipe_names:
            return {}
        per_recipe = bool(
            params
            and all(k in state.recipes and isinstance(v, Mapping) for k, v in params.items())
        )
        results = await asyncio.gather(
            *(
                self.run_recipe(
                    thread_id,
                    name,
                    params=(params.get(name) if per_recipe else params) if params is not None else None,
                    actor="user",
                    instance_ids=instance_ids,
                )
                for name in recipe_names
            )
        )
        return dict(zip(recipe_names, results, strict=True))
