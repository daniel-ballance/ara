"""Per-run model-facing Dynamic Canvas tool backend.

`build_canvas_capability(rt, thread_id)` returns a `CanvasCapability` whose tools
dispatch to one `ThreadCanvasBackend` (the `CanvasToolBackend` protocol) bound to the
thread. Model-authored transitions run through `CanvasService.canvas_txn` and are
committed with `publish_live=False`: the capability re-emits each commit as an
already-journaled `CanvasCommitEvent` on the active AG-UI stream instead.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from ara.core.a2ui import (
    CanvasCapability,
    CanvasPageToolResult,
    CanvasReadResult,
    CanvasToolResult,
    QueryRecipeRunResult,
    SurfaceActionTestResult,
    SurfaceToolResult,
    current_client_ui_capabilities,
    format_client_ui_manifest,
)
from ara.core.a2ui.client_catalog import unsupported_client_features
from ara.core.a2ui_catalog import BUILTIN_COMPONENT_NAMES
from ara.core.canvas import (
    UNSET as _CANVAS_UNSET,
    A2UIPayload,
    CanvasCommit,
    CanvasError,
    SurfaceRecord,
    ThreadSurfaceState,
    TileSize,
    TranscriptAnchor,
    collect_component_ids,
)
from ara.core.runtime.delegate import delegate
from ara.core.runtime.template_service import ThreadTemplateTools
from ara.core.sessions import list_user_turns

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


PageAction = Literal["create", "rename", "reorder", "remove", "move_tile"]


def _component_ids(rec: SurfaceRecord) -> list[str]:
    return collect_component_ids(rec.payload.components) if isinstance(rec.payload, A2UIPayload) else []


def _page_tile_ids(state: ThreadSurfaceState) -> list[dict[str, Any]]:
    return [
        {
            "id": p.id,
            "title": p.title,
            "tile_ids": [state.surfaces[iid].surface_id for iid in p.order if iid in state.surfaces],
        }
        for p in state.layout.pages
    ]


def _page_transition(
    state: ThreadSurfaceState,
    *,
    action: PageAction,
    page_id: str | None,
    title: str | None,
    page_order: list[str] | None,
    surface_id: str | None,
    target_page_id: str | None,
    target_page_title: str | None,
    move_tiles_to: str | None,
    after_page_id: str | None,
) -> tuple[ThreadSurfaceState, CanvasCommit | None, str | None]:
    """Validate and apply one `manage_canvas_pages` action -> `(next_state, commit, page_id)`."""
    if action == "create":
        if not title or not title.strip():
            raise CanvasError("invalid_page_title", "Provide `title` when creating a page.")
        next_state, commit, created = state.create_page(
            title=title, page_id=page_id, after_page_id=after_page_id, actor="model",
        )
        return next_state, commit, created.id
    if action == "rename":
        if not page_id or not title:
            raise CanvasError("invalid_args", "Provide `page_id` and `title` to rename a page.")
        next_state, commit, renamed = state.rename_page(page_id=page_id, title=title, actor="model")
        return next_state, commit, renamed.id
    if action == "reorder":
        if not page_order:
            raise CanvasError("invalid_args", "Provide `page_order` to reorder pages.")
        next_state, commit = state.reorder_pages(page_order=page_order, actor="model")
        return next_state, commit, page_id
    if action == "remove":
        if not page_id:
            raise CanvasError("invalid_args", "Provide `page_id` to remove a page.")
        next_state, commit = state.remove_page(page_id=page_id, move_tiles_to=move_tiles_to, actor="model")
        return next_state, commit, page_id
    if action == "move_tile":
        if not surface_id or not target_page_id:
            raise CanvasError("invalid_args", "Provide `surface_id` and `target_page_id` to move a tile.")
        next_state, commit, moved = state.move_tile_to_page(
            surface_ref=surface_id, target_page_id=target_page_id,
            target_page_title=target_page_title, actor="model",
        )
        return next_state, commit, moved.page_id
    return state, None, page_id


class ThreadCanvasBackend:
    """`CanvasToolBackend` for one thread: model Canvas ops, reads, dry-runs, and templates."""

    def __init__(self, rt: AraRuntime, thread_id: str) -> None:
        self._rt = rt
        self._thread_id = thread_id
        self._template_tools = ThreadTemplateTools(rt, thread_id)

    async def _model_txn(self, transition: Any) -> tuple[Any, ...]:
        """Model-authored `canvas_txn`: commit without live publish (the tool re-emits it)."""
        return await self._rt._canvas.canvas_txn(self._thread_id, transition, publish_live=False)

    async def render(
        self,
        *,
        surface_id: str,
        target: Literal["inline", "canvas"],
        title: str | None,
        components: list[dict[str, Any]],
        data_model: dict[str, Any] | None = None,
        size: TileSize,
        page_id: str | None = None,
        page_title: str | None = None,
        after_id: str | None,
        anchor: TranscriptAnchor | None,
        op_id: str | None,
        handler_code: str | None = None,
        tool_bindings: dict[str, dict[str, Any]] | None = None,
        recipe_binding: dict[str, Any] | None = None,
    ) -> tuple[SurfaceToolResult, CanvasCommit | None]:
        if reason := unsupported_client_features(components):
            return SurfaceToolResult(ok=False, code="unsupported_client_feature", message=reason), None
        try:
            next_state, commit, rec, _ = await self._model_txn(
                lambda state: state.render_surface(
                    surface_id=surface_id,
                    target=target,
                    owner_kind="model",
                    actor="model",
                    title=title,
                    components=components,
                    data_model=data_model,
                    handler_code=handler_code,
                    tool_bindings=tool_bindings,
                    recipe_binding=recipe_binding,
                    trusted_template=False,
                    size=size,
                    page_id=page_id,
                    page_title=page_title,
                    after_id=after_id,
                    anchor=anchor,
                    op_id=op_id,
                )
            )
        except CanvasError as exc:
            return SurfaceToolResult(**exc.to_dict()), None
        return (
            SurfaceToolResult(
                ok=True,
                instance_id=rec.instance_id,
                surface_id=rec.surface_id,
                placement=rec.placement,
                page_id=rec.page_id if rec.placement == "canvas" else None,
                content_rev=rec.content_rev,
                layout_rev=next_state.layout.layout_rev,
                component_ids=_component_ids(rec),
            ),
            commit,
        )

    async def update(
        self,
        *,
        surface_id: str,
        expected_content_rev: int,
        title: str | None,
        components: list[dict[str, Any]] | None = None,
        data_model: dict[str, Any] | None = None,
        data_model_path: str | None = None,
        data_model_value: Any = None,
        has_data_model_path: bool = False,
        remove_component_ids: list[str] | None = None,
        handler_code: str | None = None,
        has_handler_code: bool = False,
        tool_bindings: dict[str, dict[str, Any]] | None = None,
        has_tool_bindings: bool = False,
        recipe_binding: dict[str, Any] | None = None,
        has_recipe_binding: bool = False,
    ) -> tuple[SurfaceToolResult, CanvasCommit | None]:
        if reason := unsupported_client_features(components):
            return SurfaceToolResult(ok=False, code="unsupported_client_feature", message=reason), None
        try:
            next_state, commit, rec = await self._model_txn(
                lambda state: state.update_surface(
                    surface_ref=surface_id,
                    actor="model",
                    expected_content_rev=expected_content_rev,
                    title=title,
                    components=components,
                    data_model=data_model,
                    data_model_path=data_model_path,
                    data_model_value=data_model_value if has_data_model_path else _CANVAS_UNSET,
                    handler_code=handler_code if has_handler_code else _CANVAS_UNSET,
                    tool_bindings=tool_bindings if has_tool_bindings else _CANVAS_UNSET,
                    recipe_binding=recipe_binding if has_recipe_binding else _CANVAS_UNSET,
                    remove_component_ids=remove_component_ids,
                )
            )
        except CanvasError as exc:
            return SurfaceToolResult(**exc.to_dict()), None
        return (
            SurfaceToolResult(
                ok=True,
                instance_id=rec.instance_id,
                surface_id=rec.surface_id,
                placement=rec.placement,
                content_rev=rec.content_rev,
                layout_rev=next_state.layout.layout_rev,
                component_ids=_component_ids(rec),
            ),
            commit,
        )

    async def promote(
        self,
        *,
        surface_id: str,
        size: TileSize | None,
        page_id: str | None = None,
        page_title: str | None = None,
        after_id: str | None,
        before_id: str | None,
    ) -> tuple[SurfaceToolResult, CanvasCommit | None]:
        try:
            next_state, commit, rec, already = await self._model_txn(
                lambda state: state.promote_surface(
                    surface_ref=surface_id,
                    actor="model",
                    size=size,
                    page_id=page_id,
                    page_title=page_title,
                    after_id=after_id,
                    before_id=before_id,
                )
            )
        except CanvasError as exc:
            return SurfaceToolResult(**exc.to_dict()), None
        return (
            SurfaceToolResult(
                ok=True,
                instance_id=rec.instance_id,
                surface_id=rec.surface_id,
                placement=rec.placement,
                page_id=rec.page_id,
                content_rev=rec.content_rev,
                layout_rev=next_state.layout.layout_rev,
                component_ids=_component_ids(rec),
                already_on_canvas=already,
            ),
            commit,
        )

    async def arrange(
        self,
        *,
        expected_layout_rev: int,
        order: list[str] | None,
        sizes: dict[str, TileSize] | None,
        page_id: str | None = None,
        move_tiles: dict[str, str] | None = None,
    ) -> tuple[CanvasToolResult, CanvasCommit | None]:
        try:
            next_state, commit = await self._model_txn(
                lambda state: state.arrange_canvas(
                    actor="model",
                    expected_layout_rev=expected_layout_rev,
                    order=order,
                    sizes=sizes,
                    page_id=page_id,
                    move_tiles=move_tiles,
                )
            )
        except CanvasError as exc:
            return CanvasToolResult(**exc.to_dict()), None
        return (
            CanvasToolResult(
                ok=True,
                layout_rev=next_state.layout.layout_rev,
                order=[
                    next_state.surfaces[iid].surface_id
                    for iid in next_state.layout.order
                    if iid in next_state.surfaces
                ],
            ),
            commit,
        )

    async def manage_pages(
        self,
        *,
        action: PageAction,
        page_id: str | None = None,
        title: str | None = None,
        page_order: list[str] | None = None,
        surface_id: str | None = None,
        target_page_id: str | None = None,
        target_page_title: str | None = None,
        move_tiles_to: str | None = None,
        after_page_id: str | None = None,
    ) -> tuple[CanvasPageToolResult, CanvasCommit | None]:
        try:
            next_state, commit, res_page_id = await self._model_txn(
                lambda state: _page_transition(
                    state,
                    action=action,
                    page_id=page_id,
                    title=title,
                    page_order=page_order,
                    surface_id=surface_id,
                    target_page_id=target_page_id,
                    target_page_title=target_page_title,
                    move_tiles_to=move_tiles_to,
                    after_page_id=after_page_id,
                )
            )
        except CanvasError as exc:
            return (
                CanvasPageToolResult(ok=False, code=exc.code, message=exc.message, hint=exc.hint, action=action),
                None,
            )
        return (
            CanvasPageToolResult(
                ok=True,
                action=action,
                page_id=res_page_id,
                layout_rev=next_state.layout.layout_rev,
                pages=_page_tile_ids(next_state),
            ),
            commit,
        )

    async def remove(self, *, surface_id: str) -> tuple[SurfaceToolResult, CanvasCommit | None]:
        try:
            next_state, commit, rec, _ = await self._model_txn(
                lambda state: state.remove_surface(surface_ref=surface_id, actor="model")
            )
        except CanvasError as exc:
            return SurfaceToolResult(**exc.to_dict()), None
        return (
            SurfaceToolResult(
                ok=True,
                instance_id=rec.instance_id if rec else None,
                surface_id=rec.surface_id if rec else surface_id,
                placement="removed",
                layout_rev=next_state.layout.layout_rev,
            ),
            commit,
        )

    async def read(
        self,
        *,
        surface_id: str | None,
        offset: int,
        limit: int,
    ) -> CanvasReadResult:
        rt, thread_id = self._rt, self._thread_id
        state = rt.get_surface_state(thread_id)
        if surface_id is not None:
            rec = state.get_active(surface_id)
            if rec is None:
                return CanvasReadResult(
                    ok=False,
                    code="not_found",
                    message=f"Surface {surface_id!r} not found.",
                    canvas_rev=state.canvas_rev,
                    layout_rev=state.layout.layout_rev,
                    user_arranged=state.layout.user_arranged,
                )
            return CanvasReadResult(
                ok=True,
                canvas_rev=state.canvas_rev,
                layout_rev=state.layout.layout_rev,
                user_arranged=state.layout.user_arranged,
                total_canvas_tiles=len(state.layout.order),
                surface=rec.model_dump(mode="json", exclude_none=True),
            )
        canvas_recs = state.active_canvas_records()
        capped_limit = max(1, min(limit, 50))
        page = canvas_recs[max(0, offset) : max(0, offset) + capped_limit]
        tiles = [
            {
                "instance_id": r.instance_id,
                "surface_id": r.surface_id,
                "owner_kind": r.owner_kind,
                "title": r.payload.title,
                "size": r.size,
                "page_id": r.page_id,
                "content_rev": r.content_rev,
                "stale": r.stale,
                "component_ids": _component_ids(r),
            }
            for r in page
        ]
        pages_info = _page_tile_ids(state)
        recent_inline = [
            {
                "instance_id": r.instance_id,
                "surface_id": r.surface_id,
                "owner_kind": r.owner_kind,
                "title": r.payload.title,
            }
            for r in state.active_inline_records()[-10:]
        ]
        return CanvasReadResult(
            ok=True,
            canvas_rev=state.canvas_rev,
            layout_rev=state.layout.layout_rev,
            user_arranged=state.layout.user_arranged,
            total_canvas_tiles=len(canvas_recs),
            pages=pages_info,
            tiles=tiles,
            recent_inline=recent_inline,
        )

    async def test_action(
        self,
        *,
        surface_id: str,
        action: str,
        state: dict[str, Any] | None = None,
        context: dict[str, Any] | None = None,
    ) -> SurfaceActionTestResult:
        rt, thread_id = self._rt, self._thread_id
        from ara.core.surface_runtime import SurfaceHandlerError

        cur_state = rt.get_surface_state(thread_id)
        rec = cur_state.get_active(surface_id)
        if rec is None:
            return SurfaceActionTestResult(ok=False, error=f"Surface {surface_id!r} not found.")
        if not isinstance(rec.payload, A2UIPayload):
            return SurfaceActionTestResult(ok=False, error=f"Surface {surface_id!r} is not an A2UI surface.")
        if not rec.payload.handler_code:
            return SurfaceActionTestResult(
                ok=True,
                mode="prompt",
                handled=False,
                message="No handler_code attached; this action dispatches as a prompt-only turn.",
            )
        test_state = state if isinstance(state, dict) else dict(rec.payload.data_model)
        try:
            outcome = await rt._surface_handler_runner.execute(
                rec.payload.handler_code,
                action=action,
                state=test_state,
                context=dict(context or {}),
            )
        except SurfaceHandlerError as exc:
            return SurfaceActionTestResult(ok=False, handled=True, valid_update=False, error=str(exc))

        if not outcome.handled:
            return SurfaceActionTestResult(
                ok=True,
                mode="prompt",
                handled=False,
                message="Handler returned None; this action falls through to a prompt-only turn.",
            )

        if outcome.has_state_mutation and rec.placement == "canvas":
            try:
                cur_state.update_surface(
                    surface_ref=rec.instance_id,
                    actor="user",
                    components=outcome.components,
                    remove_component_ids=outcome.remove_component_ids,
                    data_model=outcome.data_model,
                    title=outcome.title,
                )
            except CanvasError as exc:
                return SurfaceActionTestResult(
                    ok=False,
                    mode="code+prompt" if outcome.prompt else "code",
                    handled=True,
                    data_model=outcome.data_model,
                    title=outcome.title,
                    message=outcome.message,
                    prompt=outcome.prompt,
                    valid_update=False,
                    error=exc.message,
                )

        return SurfaceActionTestResult(
            ok=True,
            mode="code+prompt" if outcome.prompt else "code",
            handled=True,
            data_model=outcome.data_model,
            title=outcome.title,
            message=outcome.message,
            prompt=outcome.prompt,
            valid_update=True,
        )

    # Template tools live with the template service (`ThreadTemplateTools`).
    search_templates = delegate("_template_tools", ThreadTemplateTools.search_templates)
    describe_template = delegate("_template_tools", ThreadTemplateTools.describe_template)
    apply_template = delegate("_template_tools", ThreadTemplateTools.apply_template)
    save_template = delegate("_template_tools", ThreadTemplateTools.save_template)

    async def run_recipe(
        self,
        *,
        name: str,
        recipe: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> QueryRecipeRunResult:
        from ara.core.recipes.spec import RecipeError

        try:
            res = await self._rt.run_query_recipe(
                self._thread_id,
                name,
                recipe=recipe,
                params=params,
                actor="model",
            )
        except (RecipeError, CanvasError) as exc:
            return QueryRecipeRunResult(ok=False, code=exc.code, message=exc.message, recipe_name=name)
        except LookupError as exc:
            return QueryRecipeRunResult(ok=False, code="not_found", message=str(exc), recipe_name=name)
        return QueryRecipeRunResult(
            ok=res.ok,
            recipe_name=res.recipe_name,
            as_of=res.as_of,
            last_complete_as_of=res.last_complete_as_of,
            degraded=res.degraded,
            output=res.output,
            error=res.error,
        )

    def manifest(self) -> str:
        rt, thread_id = self._rt, self._thread_id
        parts: list[str] = []
        client_manifest = format_client_ui_manifest(
            current_client_ui_capabilities(),
            builtin_names=BUILTIN_COMPONENT_NAMES,
            plugin_components=rt.plugins.current.custom_ui_components,
        )
        if client_manifest:
            parts.append(client_manifest)
        surface_manifest = rt.get_surface_state(thread_id).format_agent_manifest()
        if surface_manifest:
            parts.append(surface_manifest)
        presence_manifest = rt._canvas_presence.format_presence_manifest(thread_id)
        if presence_manifest:
            parts.append(presence_manifest)
        try:
            tpls, _errs = rt.list_canvas_templates()
        except Exception:
            tpls = []
        if tpls:
            preview = ", ".join(t.name for t in tpls[:12])
            extra = f" (+{len(tpls) - 12} more)" if len(tpls) > 12 else ""
            parts.append(
                f"Canvas templates available ({len(tpls)}): {preview}{extra}. "
                "Use `describe_canvas_template` / `apply_canvas_template`."
            )
        return "\n".join(parts)

    def turn_index(self) -> int:
        rt, thread_id = self._rt, self._thread_id
        return len(list_user_turns(rt._sessions.get_canonical_history(thread_id) or ()))


class CanvasTools:
    """Builds per-thread `CanvasCapability` instances (seam: `AraRuntime._build_canvas_capability`)."""

    def __init__(self, rt: AraRuntime) -> None:
        self._rt = rt

    def build_canvas_capability(self, thread_id: str) -> CanvasCapability:
        rt = self._rt
        return CanvasCapability(
            thread_id=thread_id,
            backend=ThreadCanvasBackend(rt, thread_id),
            allow_save_templates=rt._allow_extensions,
        )
