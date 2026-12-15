"""Canvas Template discovery, application (model/user/extension), save/export, and deletion."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from ara.core.a2ui import (
    CanvasTemplateApplyResult,
    CanvasTemplateDescribeResult,
    CanvasTemplateSaveResult,
    CanvasTemplateSearchResult,
)
from ara.core.a2ui.custom_components import active_custom_ui_components
from ara.core.canvas import (
    A2UIPayload,
    CanvasCommit,
    CanvasError,
    ExtensionBinding,
    RevealHint,
    SurfaceRecord,
)
from ara.core.canvas.binding_spec import binding_inputs_changed
from ara.core.template_library.spec import frozen_components
from ara.trust import is_workspace_trusted

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


class CanvasTemplateService:
    """Canvas Template operations bound to one runtime workspace."""

    def __init__(self, rt: AraRuntime) -> None:
        self._rt = rt

    def template_workspace_dir(self) -> Path:
        rt = self._rt
        return rt.workspace_dir

    def list_canvas_templates(
        self,
        *,
        query: str = "",
        tag: str | None = None,
    ) -> tuple[list[Any], list[Any]]:
        from ara.core.canvas_templates import discover_canvas_templates, search_canvas_templates

        templates, errors = discover_canvas_templates(self.template_workspace_dir())
        summaries = search_canvas_templates(templates, query=query, tag=tag)
        return summaries, errors

    def get_canvas_template(self, name: str) -> Any:
        from ara.core.canvas_templates import (
            CanvasTemplateError,
            discover_canvas_templates,
            normalize_template_name,
        )

        norm = normalize_template_name(name)
        with active_custom_ui_components(self._rt.plugins.current.custom_ui_components):
            templates, _errors = discover_canvas_templates(self.template_workspace_dir())
        loaded = templates.get(norm)
        if loaded is None:
            raise CanvasTemplateError(
                "not_found",
                f"Canvas template {norm!r} not found.",
                hint="Call `search_canvas_templates()` or `/canvas templates` to list available templates.",
            )
        return loaded

    async def apply_canvas_template(
        self,
        thread_id: str,
        *,
        name: str,
        actor: Literal["model", "user"] = "user",
        data: Mapping[str, Any] | None = None,
        recipe_params: Mapping[str, Any] | None = None,
        mode: Literal["replace", "append", "new_page"] | None = None,
        tile_ids: Sequence[str] | None = None,
        page_id: str | None = None,
        page_title: str | None = None,
        on_conflict: Literal["replace", "suffix", "error"] = "suffix",
        reveal_hint: RevealHint = "auto",
        via_active_stream: bool = True,
        publish_live: bool = True,
        only_if_pristine: bool = False,
        wait_for_hydration: bool = False,
        owner_kind: Literal["model", "module"] = "model",
    ) -> tuple[CanvasCommit | None, list[SurfaceRecord], Any]:
        from ara.core.canvas_templates import resolve_template_pages_and_data

        rt = self._rt
        async with rt._canvas.surface_lock(thread_id):
            if rt._closed:
                raise CanvasError("closed", "The runtime has closed.")
            state = rt.get_surface_state(thread_id)
            if only_if_pristine and (state.layout.order or state.layout.layout_rev or state.layout.user_arranged):
                return None, [], None
            loaded = rt.get_canvas_template(name)
            template_trusted = loaded.spec.authored_by == "user" and (
                loaded.source in {"user", "package"} or is_workspace_trusted(rt.workspace_dir)
            )
            resolved_groups = resolve_template_pages_and_data(
                loaded.spec,
                data=data,
                tile_ids=tile_ids,
            )
            effective_mode = mode or loaded.spec.default_mode
            frozen = loaded.spec.kind == "snapshot"
            pages_spec, tile_inputs = _template_tile_inputs(
                loaded,
                resolved_groups,
                lambda tile, merged_data: {
                    "surface_id": tile.id,
                    "title": tile.title,
                    "size": tile.size,
                    "catalog_id": tile.catalog_id,
                    "components": frozen_components(tile.components) if frozen else tile.components,
                    "data_model": merged_data,
                    "handler_code": tile.handler_code,
                    "tool_bindings": tile.tool_bindings,
                    "recipe_binding": tile.recipe_binding,
                    "trusted_template": template_trusted and (
                        actor == "user" or not binding_inputs_changed(
                            tile.tool_bindings, tile.data_model, merged_data, components=tile.components,
                        )
                    ),
                    "send_data_model": tile.send_data_model,
                },
            )
            default_new_page_title = (
                page_title or loaded.spec.title or loaded.spec.name.replace("-", " ").replace("_", " ").title()
                if effective_mode == "new_page" and not loaded.spec.is_multipage
                else page_title
            )
            default_new_page_id = (
                page_id or loaded.spec.name
                if effective_mode == "new_page" and not loaded.spec.is_multipage
                else page_id
            )
            with active_custom_ui_components(rt.plugins.current.custom_ui_components):
                next_state, commit, created = state.apply_template(
                    tiles=tile_inputs,
                    pages_spec=pages_spec,
                    recipes=loaded.spec.recipes,
                    frozen=frozen,
                    owner_kind=owner_kind,
                    actor=actor,
                    mode=effective_mode,
                    on_conflict=on_conflict,
                    target_page_id=default_new_page_id,
                    target_page_title=default_new_page_title,
                    reveal_hint=reveal_hint,
                )
            await rt._commit_surface_state(
                thread_id,
                next_state,
                commit,
                via_active_stream=via_active_stream,
                publish_live=publish_live,
            )
        await self._hydrate_created_tiles(
            thread_id,
            created,
            recipe_params=recipe_params,
            wait_for_hydration=wait_for_hydration,
        )
        return commit, created, loaded

    async def _hydrate_created_tiles(
        self,
        thread_id: str,
        created: Sequence[SurfaceRecord],
        *,
        recipe_params: Mapping[str, Any] | None = None,
        wait_for_hydration: bool = False,
    ) -> None:
        rt = self._rt
        created_ids = [rec.instance_id for rec in created]
        has_tool_onload = any(
            isinstance(rec.payload, A2UIPayload)
            and any(b.on_load for b in rec.payload.tool_bindings.values())
            for rec in created
        )
        has_recipe_onload = any(
            isinstance(rec.payload, A2UIPayload)
            and rec.payload.recipe_binding is not None
            and rec.payload.recipe_binding.on_load
            for rec in created
        )
        if not has_tool_onload and not has_recipe_onload:
            return
        if wait_for_hydration:
            coros: list[Any] = []
            if has_tool_onload:
                coros.append(rt._canvas_bindings.hydrate_on_load(thread_id, created_ids))
            if has_recipe_onload:
                coros.append(rt._recipes.hydrate_on_load(thread_id, created_ids, params=recipe_params))
            await asyncio.gather(*coros)
            return
        if has_tool_onload:
            rt._spawn_bg_task(rt._canvas_bindings.hydrate_on_load(thread_id, created_ids))
        if has_recipe_onload:
            rt._spawn_bg_task(rt._recipes.hydrate_on_load(thread_id, created_ids, params=recipe_params))

    async def commit_extension_apply_template(
        self,
        *,
        thread_id: str,
        template_name: str,
        data: Mapping[str, Any] | None = None,
        mode: Literal["replace", "append", "new_page"] | None = None,
        tile_ids: Sequence[str] | None = None,
        page_id: str | None = None,
        page_title: str | None = None,
        scope_prefix: str | None = None,
        reveal_hint: RevealHint = "auto",
        binding: ExtensionBinding,
    ) -> list[SurfaceRecord]:
        from ara.core.canvas_templates import resolve_template_pages_and_data

        rt = self._rt
        if not rt._canvas.is_active_extension_uid(binding.ext_instance_uid):
            raise CanvasError(
                "retired_extension",
                f"Retired extension instance {binding.extension_name!r} cannot apply canvas templates.",
            )
        loaded = rt.get_canvas_template(template_name)
        resolved_groups = resolve_template_pages_and_data(
            loaded.spec,
            data=data,
            tile_ids=tile_ids,
        )
        effective_mode = mode or loaded.spec.default_mode
        frozen = loaded.spec.kind == "snapshot"
        # Extension tiles are namespaced `<extension>:<tile>` and never carry MCP tool bindings.
        pages_spec, tile_inputs = _template_tile_inputs(
            loaded,
            resolved_groups,
            lambda tile, merged_data: {
                "surface_id": f"{binding.extension_name}:{tile.id}",
                "title": tile.title,
                "size": tile.size,
                "catalog_id": tile.catalog_id,
                "components": frozen_components(tile.components) if frozen else tile.components,
                "data_model": merged_data,
                "handler_code": tile.handler_code,
                "send_data_model": tile.send_data_model,
            },
        )
        async with rt._canvas.surface_lock(thread_id):
            if not rt._canvas.is_active_extension_uid(binding.ext_instance_uid):
                raise CanvasError(
                    "retired_extension",
                    f"Retired extension instance {binding.extension_name!r} cannot apply canvas templates.",
                )
            state = rt.get_surface_state(thread_id)
            live_binding = binding.model_copy(
                update={"generation_id": rt.plugins.current.generation_id}
            )
            next_state, commit, created = state.apply_template(
                tiles=tile_inputs,
                pages_spec=pages_spec,
                frozen=frozen,
                owner_kind="extension",
                actor="extension",
                mode=effective_mode,
                on_conflict="replace",
                target_page_id=page_id,
                target_page_title=page_title,
                extension_binding=live_binding,
                scope_prefix=scope_prefix,
                reveal_hint=reveal_hint,
            )
            await rt._commit_surface_state(thread_id, next_state, commit)
            return created

    async def save_canvas_template(
        self,
        thread_id: str,
        *,
        name: str,
        title: str | None = None,
        description: str = "",
        tags: Sequence[str] = (),
        scope: Literal["workspace", "user"] = "workspace",
        tile_ids: Sequence[str] | None = None,
        page_id: str | None = None,
        include_data: bool = True,
        live_module: bool = False,
        snapshot: bool = False,
        default_mode: Literal["replace", "append", "new_page"] = "replace",
        prompt_hint: str | None = None,
        inputs_schema: dict[str, Any] | None = None,
        overwrite: bool = False,
        authored_by: Literal["user", "model"] = "user",
        operator_reviewed: bool = False,
    ) -> dict[str, Any]:
        from ara.core.canvas_templates import (
            export_canvas_state_to_template,
            save_canvas_template_file,
        )

        rt = self._rt
        async with rt._canvas.surface_lock(thread_id):
            state = rt.get_surface_state(thread_id, create_cache=False).model_copy(deep=True)
        source_schema_digests: dict[str, str] = {}
        if live_module and state.recipes:
            tool_specs = sorted({src.tool for r in state.recipes.values() for src in r.sources.values()})
            for spec_name in tool_specs:
                try:
                    resolved = await rt._extensions.resolve_mcp_tool_for_canvas(spec_name)
                except Exception:
                    resolved = None
                if resolved is not None and resolved.schema_digest:
                    source_schema_digests[spec_name] = resolved.schema_digest
        exported = await asyncio.to_thread(
            export_canvas_state_to_template,
            state,
            name=name,
            authored_by=authored_by,
            operator_reviewed=operator_reviewed,
            title=title,
            description=description,
            tags=tags,
            default_mode=default_mode,
            prompt_hint=prompt_hint,
            tile_ids=tile_ids,
            page_id=page_id,
            include_data=include_data,
            live_module=live_module,
            snapshot=snapshot,
            inputs_schema=inputs_schema,
            source_schema_digests=source_schema_digests or None,
        )
        saved_path = await asyncio.to_thread(
            save_canvas_template_file,
            exported.spec,
            scope=scope,
            workspace_dir=self.template_workspace_dir(),
            overwrite=overwrite,
        )
        return {
            "ok": True,
            "name": exported.spec.name,
            "kind": exported.spec.kind,
            "scope": scope,
            "path": str(saved_path),
            "pageCount": len(exported.spec.pages) if exported.spec.pages else 1,
            "tileCount": len(exported.spec.all_tiles()),
            "recipeCount": len(exported.spec.recipes),
            "skippedExtensionTiles": exported.skipped_extension_tiles,
        }

    async def run_query_recipe(
        self,
        thread_id: str,
        name: str,
        *,
        recipe: Any = None,
        params: Mapping[str, Any] | None = None,
        actor: Literal["user", "model"] = "user",
    ) -> Any:
        from ara.core.recipes.spec import QueryRecipe, RecipeError, normalize_recipe_name

        try:
            norm_name = normalize_recipe_name(name)
        except ValueError as exc:
            raise RecipeError("invalid_recipe_name", str(exc)) from exc
        rt = self._rt
        if recipe is not None:
            if isinstance(recipe, QueryRecipe):
                validated = recipe
            elif isinstance(recipe, Mapping):
                raw_dict = dict(recipe)
                if actor == "model":
                    raw_dict["authored_by"] = "model"
                try:
                    validated = QueryRecipe.model_validate(raw_dict)
                except Exception as exc:
                    raise RecipeError("invalid_recipe", str(exc)) from exc
            else:
                raise RecipeError("invalid_recipe", "`recipe` must be a QueryRecipe object.")
            async with rt._canvas.surface_lock(thread_id):
                if rt._closed:
                    raise CanvasError("closed", "The runtime has closed.")
                state = rt.get_surface_state(thread_id)
                next_state = state.register_recipe(norm_name, validated)
                await rt._commit_surface_state(thread_id, next_state)
        return await rt._recipes.run_recipe(thread_id, norm_name, params=params, actor=actor)

    async def mount_module_template(
        self,
        module_id: str,
        *,
        template_name: str,
        data: Mapping[str, Any] | None = None,
        recipe_params: Mapping[str, Any] | None = None,
        wait_for_hydration: bool = False,
    ) -> tuple[Any, CanvasCommit | None, list[SurfaceRecord], Any]:
        """Mount a saved Live Module or template into a persistent `owner_kind="module"` scope."""
        from ara.core.modules.state import ModuleDescriptor, module_scope_id, normalize_module_id

        norm_mod = normalize_module_id(module_id)
        scope_id = module_scope_id(norm_mod)
        commit, created, loaded = await self.apply_canvas_template(
            scope_id,
            name=template_name,
            actor="user",
            data=data,
            recipe_params=recipe_params,
            mode="replace",
            on_conflict="replace",
            reveal_hint="user",
            wait_for_hydration=wait_for_hydration,
            owner_kind="module",
        )
        descriptor = ModuleDescriptor(
            module_id=norm_mod,
            scope_id=scope_id,
            template_name=loaded.spec.name,
            title=loaded.spec.title or loaded.spec.name,
        )
        self._rt._modules.mounted[norm_mod] = descriptor
        return descriptor, commit, created, loaded

    def delete_canvas_template(
        self,
        *,
        name: str,
        scope: Literal["workspace", "user"] = "workspace",
    ) -> Path:
        from ara.core.canvas_templates import delete_canvas_template_file

        return delete_canvas_template_file(
            name,
            scope=scope,
            workspace_dir=self.template_workspace_dir(),
        )


def _template_tile_inputs(
    loaded: Any,
    resolved_groups: Sequence[tuple[str | None, str | None, Sequence[tuple[Any, Any]]]],
    tile_input: Callable[[Any, Any], dict[str, Any]],
) -> tuple[list[dict[str, Any]] | None, list[dict[str, Any]]]:
    """Shape resolved template tiles as `(pages_spec, tile_inputs)` for `ThreadSurfaceState.apply_template`.

    Multi-page templates keep their page grouping; single-page templates flatten every tile.
    """
    if loaded.spec.is_multipage:
        pages_spec = [
            {
                "id": p_id,
                "title": p_title,
                "tiles": [tile_input(tile, merged_data) for tile, merged_data in pairs],
            }
            for p_id, p_title, pairs in resolved_groups
        ]
        return pages_spec, []
    return None, [
        tile_input(tile, merged_data)
        for _pid, _ptitle, pairs in resolved_groups
        for tile, merged_data in pairs
    ]


class ThreadTemplateTools:
    """Model-facing Canvas template tools for one thread (typed `CanvasTemplate*Result`s)."""

    def __init__(self, rt: AraRuntime, thread_id: str) -> None:
        self._rt = rt
        self._thread_id = thread_id

    async def search_templates(
        self,
        *,
        query: str = "",
        tag: str | None = None,
    ) -> Any:
        rt = self._rt

        summaries, errors = rt.list_canvas_templates(query=query, tag=tag)
        return CanvasTemplateSearchResult(
            ok=True,
            templates=[s.model_dump(mode="json", by_alias=True) for s in summaries],
            errors=[e.model_dump(mode="json") for e in errors],
        )

    async def describe_template(self, *, name: str) -> Any:
        rt = self._rt

        try:
            loaded = rt.get_canvas_template(name)
        except CanvasError as exc:
            return CanvasTemplateDescribeResult(
                ok=False,
                code=exc.code,
                message=exc.message,
            )
        return CanvasTemplateDescribeResult(
            ok=True,
            template=loaded.to_detail_dict(),
        )

    async def apply_template(
        self,
        *,
        name: str,
        data: dict[str, Any] | None = None,
        mode: Literal["replace", "append", "new_page"] | None = None,
        tile_ids: list[str] | None = None,
        page_id: str | None = None,
        page_title: str | None = None,
    ) -> tuple[Any, CanvasCommit | None]:
        rt, thread_id = self._rt, self._thread_id

        try:
            commit, created, loaded = await rt.apply_canvas_template(
                thread_id,
                name=name,
                actor="model",
                data=data,
                mode=mode,
                tile_ids=tile_ids,
                page_id=page_id,
                page_title=page_title,
                via_active_stream=False,
                publish_live=False,
            )
        except CanvasError as exc:
            return (
                CanvasTemplateApplyResult(
                    ok=False,
                    code=exc.code,
                    message=exc.message,
                    hint=exc.hint,
                    template_name=name,
                ),
                None,
            )
        return (
            CanvasTemplateApplyResult(
                ok=True,
                template_name=loaded.spec.name,
                mode=mode or loaded.spec.default_mode,
                layout_rev=commit.layout.layout_rev if commit is not None else 0,
                tiles=[
                    {
                        "instance_id": r.instance_id,
                        "surface_id": r.surface_id,
                        "page_id": r.page_id,
                        "title": r.payload.title,
                        "size": r.size,
                        "content_rev": r.content_rev,
                    }
                    for r in created
                ],
            ),
            commit,
        )

    async def save_template(
        self,
        *,
        name: str,
        title: str | None = None,
        description: str = "",
        tags: list[str] | None = None,
        scope: Literal["workspace", "user"] = "workspace",
        tile_ids: list[str] | None = None,
        page_id: str | None = None,
        include_data: bool = True,
        live_module: bool = False,
        snapshot: bool = False,
        default_mode: Literal["replace", "append", "new_page"] = "replace",
        prompt_hint: str | None = None,
        inputs_schema: dict[str, Any] | None = None,
        overwrite: bool = False,
    ) -> Any:
        rt, thread_id = self._rt, self._thread_id

        try:
            saved = await rt.save_canvas_template(
                thread_id,
                name=name,
                authored_by="model",
                title=title,
                description=description,
                tags=tags or (),
                scope=scope,
                tile_ids=tile_ids,
                page_id=page_id,
                include_data=include_data,
                live_module=live_module,
                snapshot=snapshot,
                default_mode=default_mode,
                prompt_hint=prompt_hint,
                inputs_schema=inputs_schema,
                overwrite=overwrite,
            )
        except CanvasError as exc:
            return CanvasTemplateSaveResult(
                ok=False,
                code=exc.code,
                message=exc.message,
                hint=exc.hint,
                name=name,
                scope=scope,
            )
        return CanvasTemplateSaveResult(
            ok=True,
            name=saved["name"],
            kind=saved.get("kind"),
            scope=saved["scope"],
            path=saved["path"],
            tile_count=saved["tileCount"],
            recipe_count=int(saved.get("recipeCount", 0)),
            skipped_extension_tiles=list(saved["skippedExtensionTiles"]),
        )
