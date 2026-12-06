"""Surface content transitions: `render_surface`, `update_surface`, `patch_surface_data`.

Each pure transition takes the current `ThreadSurfaceState` and returns a cloned,
updated state plus the `CanvasCommit` describing the change (bound as methods on
`ThreadSurfaceState`).
"""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import ValidationError
from pydantic_core import to_jsonable_python

from ara.core.a2ui import (
    BASIC_CATALOG_ID,
    build_create_surface,
    extract_button_actions,
    validate_surface_topology,
)
from ara.core.canvas.models import (
    UNSET,
    DEFAULT_PAGE_ID,
    MAX_CANVAS_TILES,
    MAX_INLINE_SURFACES,
    A2UIPayload,
    CanvasCommit,
    CanvasError,
    CanvasPage,
    CommitActor,
    CommitOp,
    ExtensionBinding,
    McpAppPayload,
    OwnerKind,
    RevealHint,
    SurfacePayload,
    SurfaceRecord,
    TileSize,
    TranscriptAnchor,
)
from ara.core.canvas.payloads import (
    apply_v1_data_model_update,
    build_validated_a2ui_payload,
    check_payload_size,
    insert_into_order,
    merge_v1_components,
    new_instance_id,
    validate_data_model_keys,
    collect_component_ids,
)
from ara.core.canvas.binding_spec import binding_inputs_changed, validate_tool_bindings
from ara.core.canvas.data_patch import apply_data_model_patch

if TYPE_CHECKING:
    from ara.core.canvas.state import ThreadSurfaceState


def render_surface(
    state: ThreadSurfaceState,
    *,
    surface_id: str,
    target: Literal["inline", "canvas"],
    owner_kind: OwnerKind,
    actor: CommitActor,
    title: str | None = None,
    root: Any | None = None,
    components: Sequence[Any] | None = None,
    data_model: dict[str, Any] | None = None,
    handler_code: str | None = None,
    tool_bindings: Mapping[str, Any] | None = None,
    recipe_binding: Mapping[str, Any] | Any = None,
    trusted_template: bool = False,
    send_data_model: bool = False,
    catalog_id: str = BASIC_CATALOG_ID,
    scope_prefix: str | None = None,
    payload_override: McpAppPayload | None = None,
    size: TileSize = "normal",
    page_id: str | None = None,
    page_title: str | None = None,
    after_id: str | None = None,
    before_id: str | None = None,
    anchor: TranscriptAnchor | None = None,
    extension_binding: ExtensionBinding | None = None,
    replace: bool = False,
    op_id: str | None = None,
    reveal_hint: RevealHint | None = None,
    now: datetime | None = None,
) -> tuple[ThreadSurfaceState, CanvasCommit | None, SurfaceRecord, bool]:
    """Create a surface (or update/auto-promote an existing extension surface when `replace=True`).

    Returns `(next_state, commit_or_none, record, auto_promoted_legacy)`.
    """
    cleaned_id = surface_id
    if owner_kind == "model" and ":" in cleaned_id:
        raise CanvasError("reserved_namespace", "Model surface IDs cannot use extension namespaces.")
    pattern = r"[A-Za-z0-9_.-]{1,64}"
    if owner_kind == "extension":
        pattern += r":[A-Za-z0-9_.-]{1,96}"
    if not re.fullmatch(pattern, cleaned_id):
        raise CanvasError("invalid_surface_id", "Invalid surface ID. Use a short ASCII slug.")
    if extension_binding is not None and extension_binding.extension_name != cleaned_id.split(":", 1)[0]:
        raise CanvasError("not_owner", "The surface is outside the extension's namespace.")

    # Idempotent op_id retry
    if op_id and op_id in state.op_ids:
        existing_iid = state.op_ids[op_id]
        existing_rec = state.surfaces.get(existing_iid)
        if existing_rec is not None:
            if existing_rec.surface_id != cleaned_id or existing_rec.owner_kind != owner_kind:
                raise CanvasError("op_id_conflict", "The operation ID belongs to another surface.")
            return state, None, existing_rec, False

    ts = now or datetime.now(UTC)
    button_actions: dict[str, str] = {}
    if payload_override is not None:
        payload: SurfacePayload = payload_override.model_copy(deep=True)
        if target != "canvas":
            raise CanvasError(
                "mcp_app_canvas_only",
                "Executable MCP App tiles can only be rendered on Canvas.",
            )
    else:
        payload, button_actions = build_validated_a2ui_payload(
            cleaned_id,
            root=root,
            components=components,
            data_model=data_model,
            send_data_model=send_data_model,
            catalog_id=catalog_id,
            title=title,
            scope_prefix=scope_prefix,
            handler_code=handler_code,
            tool_bindings=tool_bindings,
            recipe_binding=recipe_binding,
            trusted_template=trusted_template,
        )
    check_payload_size(payload)
    resolved_binding = (
        extension_binding.model_copy(update={"button_actions": dict(button_actions), "component_scope_prefix": scope_prefix or ""})
        if extension_binding is not None
        else None
    )

    existing_iid = state.active_by_name.get(cleaned_id)
    if existing_iid is not None:
        return _replace_surface(
            state, existing_iid, cleaned_id, owner_kind, actor, target, replace, extension_binding,
            resolved_binding, payload, size, page_id, page_title, after_id, before_id, reveal_hint, ts,
        )
    return _create_surface(
        state, cleaned_id, owner_kind, actor, target, payload, size, page_id, page_title,
        after_id, before_id, anchor, resolved_binding, op_id, reveal_hint, ts,
    )


def _replace_surface(
    state: ThreadSurfaceState, existing_iid: str, cleaned_id: str, owner_kind: OwnerKind,
    actor: CommitActor, target: Literal["inline", "canvas"], replace: bool,
    extension_binding: ExtensionBinding | None, resolved_binding: ExtensionBinding | None,
    payload: SurfacePayload, size: TileSize, page_id: str | None, page_title: str | None,
    after_id: str | None, before_id: str | None, reveal_hint: RevealHint | None, ts: datetime,
) -> tuple[ThreadSurfaceState, CanvasCommit, SurfaceRecord, bool]:
    existing_rec = state.surfaces[existing_iid]
    if owner_kind == "model":
        raise CanvasError(
            "already_exists",
            f"Surface {cleaned_id!r} already exists ({existing_rec.placement}, rev={existing_rec.content_rev}).",
            hint=(
                "Use `update_surface` to modify a Canvas tile, or `promote_surface` then `update_surface` if inline."
                if existing_rec.placement == "canvas"
                else "Inline cards are immutable. Choose a new surface_id or call `promote_surface` first."
            ),
            details={
                "instance_id": existing_rec.instance_id,
                "placement": existing_rec.placement,
                "content_rev": existing_rec.content_rev,
            },
        )
    # Extension surface with existing active name
    if not replace:
        raise CanvasError(
            "already_exists",
            f"Extension surface {cleaned_id!r} already exists.",
            details={"instance_id": existing_rec.instance_id},
        )
    if (
        existing_rec.extension_binding is not None
        and extension_binding is not None
        and existing_rec.extension_binding.extension_name != extension_binding.extension_name
    ):
        raise CanvasError(
            "not_owner",
            f"Extension {extension_binding.extension_name!r} does not own {cleaned_id!r}.",
        )

    nxt = state.model_copy(deep=True)
    rec = nxt.surfaces[existing_iid]
    auto_promoted = False
    if rec.placement == "inline":
        # Preserve universal inline immutability: auto-promote legacy replace=True to Canvas.
        if len(nxt.layout.order) >= MAX_CANVAS_TILES:
            raise CanvasError(
                "tile_limit_reached",
                f"Canvas already has {MAX_CANVAS_TILES} active tiles.",
                hint="Remove an unused Canvas tile before adding another.",
            )
        target_page = nxt._ensure_page(page_id, page_title=page_title)
        rec.placement = "canvas"
        rec.size = size
        rec.page_id = target_page.id
        target_page.order = insert_into_order(
            target_page.order,
            rec.instance_id,
            after_id=after_id,
            before_id=before_id,
            active_by_name=nxt.active_by_name,
        )
        nxt.layout.sync_order()
        nxt.layout.layout_rev += 1
        op: CommitOp = "promote"
        auto_promoted = target == "inline"
    else:
        op = "update"
        if size != rec.size and target == "canvas":
            rec.size = size

    rec.payload = payload
    rec.content_rev += 1
    rec.stale = False
    if resolved_binding is not None:
        rec.extension_binding = resolved_binding.model_copy(deep=True)
    rec.updated_at = ts
    nxt._archive_payload(rec.instance_id, rec.content_rev, payload)
    nxt.canvas_rev += 1
    hint: RevealHint = reveal_hint if reveal_hint is not None else ("auto" if op == "promote" else "none")
    commit = CanvasCommit(
        thread_id=nxt.thread_id,
        canvas_rev=nxt.canvas_rev,
        op=op,
        actor=actor,
        reveal_hint=hint,
        reveal_page_id=rec.page_id if op == "promote" else None,
        surface=rec.model_copy(deep=True),
        layout=nxt.layout.model_copy(deep=True),
    )
    return nxt, commit, rec, auto_promoted


def _create_surface(
    state: ThreadSurfaceState, cleaned_id: str, owner_kind: OwnerKind, actor: CommitActor,
    target: Literal["inline", "canvas"], payload: SurfacePayload, size: TileSize,
    page_id: str | None, page_title: str | None, after_id: str | None, before_id: str | None,
    anchor: TranscriptAnchor | None, resolved_binding: ExtensionBinding | None, op_id: str | None,
    reveal_hint: RevealHint | None, ts: datetime,
) -> tuple[ThreadSurfaceState, CanvasCommit, SurfaceRecord, bool]:
    # Fresh creation
    if target == "inline" and len(state.active_inline_records()) >= MAX_INLINE_SURFACES:
        raise CanvasError("inline_limit_reached", f"Already at {MAX_INLINE_SURFACES} active inline surfaces.")
    if target == "canvas" and len(state.layout.order) >= MAX_CANVAS_TILES:
        raise CanvasError(
            "tile_limit_reached",
            f"Canvas already has {MAX_CANVAS_TILES} active tiles.",
            hint="Update an existing Canvas tile or call `remove_surface` on one you no longer need.",
            details={"active_tile_count": len(state.layout.order), "max_tiles": MAX_CANVAS_TILES},
        )

    nxt = state.model_copy(deep=True)
    resolved_page_id = DEFAULT_PAGE_ID
    target_page: CanvasPage | None = None
    if target == "canvas":
        target_page = nxt._ensure_page(page_id, page_title=page_title)
        resolved_page_id = target_page.id
    iid = new_instance_id()
    rec = SurfaceRecord(
        instance_id=iid,
        surface_id=cleaned_id,
        owner_kind=owner_kind,
        placement=target,
        content_rev=1,
        size=size,
        page_id=resolved_page_id,
        payload=payload,
        anchor=anchor.model_copy(deep=True) if anchor is not None else None,
        extension_binding=resolved_binding.model_copy(deep=True) if resolved_binding is not None else None,
        stale=False,
        created_at=ts,
        updated_at=ts,
    )
    nxt.surfaces[iid] = rec
    nxt.active_by_name[cleaned_id] = iid
    nxt._archive_payload(iid, 1, payload)
    if op_id:
        nxt._record_op_id(op_id, iid)
    if target == "canvas" and target_page is not None:
        target_page.order = insert_into_order(
            target_page.order,
            iid,
            after_id=after_id,
            before_id=before_id,
            active_by_name=nxt.active_by_name,
        )
        nxt.layout.sync_order()
        nxt.layout.layout_rev += 1
    nxt.canvas_rev += 1
    resolved_hint: RevealHint = (
        reveal_hint
        if reveal_hint is not None
        else ("auto" if target == "canvas" else "none")
    )
    commit = CanvasCommit(
        thread_id=nxt.thread_id,
        canvas_rev=nxt.canvas_rev,
        op="render",
        actor=actor,
        reveal_hint=resolved_hint,
        reveal_page_id=resolved_page_id if target == "canvas" else None,
        surface=rec.model_copy(deep=True),
        layout=nxt.layout.model_copy(deep=True),
    )
    return nxt, commit, rec, False


def update_surface(
    state: ThreadSurfaceState,
    *,
    surface_ref: str,
    actor: CommitActor,
    extension_name: str | None = None,
    expected_content_rev: int | None = None,
    title: str | None = None,
    root: Any | None = None,
    components: Sequence[Any] | None = None,
    remove_component_ids: Sequence[str] | None = None,
    data_model: dict[str, Any] | None = None,
    data_model_path: str | None = None,
    data_model_value: Any = UNSET,
    handler_code: Any = UNSET,
    tool_bindings: Any = UNSET,
    recipe_binding: Any = UNSET,
    extension_binding: ExtensionBinding | None = None,
    scope_prefix: str | None = None,
    reveal_hint: RevealHint = "none",
    now: datetime | None = None,
) -> tuple[ThreadSurfaceState, CanvasCommit, SurfaceRecord]:
    """Update an existing Canvas tile's A2UI v1.0 components or dataModel (forbidden on inline cards)."""
    instance_id = _require_updatable_surface(
        state, surface_ref, actor, extension_name, expected_content_rev,
    )
    nxt = state.model_copy(deep=True)
    rec = nxt.surfaces[instance_id]
    new_payload, prefix = _updated_payload(
        rec, actor, title, root, components, remove_component_ids, data_model, data_model_path,
        data_model_value, handler_code, tool_bindings, recipe_binding, scope_prefix,
    )
    check_payload_size(new_payload)
    ts = now or datetime.now(UTC)
    rec.payload = new_payload
    rec.content_rev += 1
    rec.updated_at = ts
    if actor == "extension":
        rec.stale = False
        btn_actions = extract_button_actions(new_payload.components)
        if extension_binding is not None:
            rec.extension_binding = extension_binding.model_copy(
                deep=True,
                update={"button_actions": btn_actions, "component_scope_prefix": prefix},
            )
        elif rec.extension_binding is not None:
            rec.extension_binding = rec.extension_binding.model_copy(
                update={"button_actions": btn_actions, "component_scope_prefix": prefix}
            )
    nxt._archive_payload(rec.instance_id, rec.content_rev, new_payload)
    nxt.canvas_rev += 1
    commit = CanvasCommit(
        thread_id=nxt.thread_id,
        canvas_rev=nxt.canvas_rev,
        op="update",
        actor=actor,
        reveal_hint=reveal_hint,
        surface=rec.model_copy(deep=True),
        layout=nxt.layout.model_copy(deep=True),
    )
    return nxt, commit, rec



def _require_updatable_surface(
    state: ThreadSurfaceState, surface_ref: str, actor: CommitActor, extension_name: str | None,
    expected_content_rev: int | None,
) -> str:
    iid = state.resolve_instance_id(surface_ref)
    if iid is None or iid not in state.surfaces:
        raise CanvasError(
            "not_found",
            f"Surface {surface_ref!r} not found.",
            hint="Call `read_canvas()` to see active surface ids.",
        )
    cur = state.surfaces[iid]
    if cur.placement == "removed":
        raise CanvasError(
            "not_found",
            f"Surface {cur.surface_id!r} ({cur.instance_id}) was removed.",
            hint="Render a new surface if you want to recreate it.",
        )
    if actor == "model":
        if cur.owner_kind != "model":
            raise CanvasError(
                "not_owner",
                f"Surface {cur.surface_id!r} is owned by an extension and cannot be modified by the model.",
            )
    elif actor == "extension" and (
        cur.owner_kind != "extension"
        or cur.extension_binding is None
        or (extension_name is not None and cur.extension_binding.extension_name != extension_name)
    ):
        raise CanvasError(
            "not_owner",
            f"Extension {extension_name!r} does not own surface {cur.surface_id!r}.",
        )
    if cur.placement == "inline":
        raise CanvasError(
            "inline_frozen",
            f"Inline surface {cur.surface_id!r} is immutable once rendered.",
            hint=f"Call `promote_surface({cur.surface_id!r})` to move it to Canvas before updating it.",
            details={"instance_id": cur.instance_id, "placement": "inline"},
        )
    if expected_content_rev is not None and cur.content_rev != expected_content_rev:
        raise CanvasError(
            "stale_revision",
            f"Surface {cur.surface_id!r} is at content_rev={cur.content_rev}, expected {expected_content_rev}.",
            hint="Call `read_canvas(surface_id)` or retry with the latest `content_rev`.",
            details={"current_content_rev": cur.content_rev, "instance_id": cur.instance_id},
        )
    if not isinstance(cur.payload, A2UIPayload):
        raise CanvasError(
            "unsupported_payload",
            f"Surface {cur.surface_id!r} is a {cur.payload.kind!r} tile and does not support A2UI updates.",
        )

    return iid


def _resolve_updated_recipe_binding(existing: Any, incoming: Any) -> Any:
    if incoming is UNSET:
        return existing.model_copy(deep=True) if existing is not None else None
    if incoming is None:
        return None
    from ara.core.recipes.spec import RecipeTileBinding

    if isinstance(incoming, RecipeTileBinding):
        return incoming.model_copy(deep=True)
    try:
        return RecipeTileBinding.model_validate(dict(incoming))
    except (ValidationError, ValueError, TypeError) as exc:
        raise CanvasError(
            "invalid_recipe_binding",
            f"Invalid `recipe_binding` ({type(exc).__name__}): {exc}",
        ) from exc


def _updated_payload(
    rec: SurfaceRecord, actor: CommitActor, title: str | None, root: Any | None,
    components: Sequence[Any] | None, remove_component_ids: Sequence[str] | None,
    data_model: dict[str, Any] | None, data_model_path: str | None, data_model_value: Any,
    handler_code: Any, tool_bindings: Any, recipe_binding: Any, scope_prefix: str | None,
) -> tuple[A2UIPayload, str]:
    from a2ui.core.exceptions import A2uiError

    assert isinstance(rec.payload, A2UIPayload)
    new_title = title.strip() if isinstance(title, str) and title.strip() else rec.payload.title
    new_comps = copy.deepcopy(rec.payload.components)
    new_dm = copy.deepcopy(rec.payload.data_model)

    prefix = rec.extension_binding.component_scope_prefix if rec.extension_binding else ""
    if rec.extension_binding and not prefix:
        # Older sidecars stored scoped component IDs without a separate prefix.
        ids = [cid for cid in collect_component_ids(new_comps) if cid != "root"]
        match = re.match(r"g\d+_n\d+_", ids[0]) if ids else None
        if match and all(cid.startswith(match[0]) for cid in ids):
            prefix = match[0]
    if root is not None and scope_prefix is not None:
        prefix = scope_prefix
    if root is not None or components is not None or remove_component_ids is not None:
        from ara.core.a2ui import resolve_catalog_id

        new_comps = merge_v1_components(
            new_comps,
            root=root,
            upsert_components=components,
            remove_component_ids=remove_component_ids,
            surface_id=rec.surface_id,
            catalog_id=rec.payload.catalog_id,
            scope_prefix=prefix,
        )
        rec.payload.catalog_id = resolve_catalog_id(new_comps, requested=rec.payload.catalog_id)

    if data_model_value is not UNSET:
        temp_payload = rec.payload.model_copy(update={"components": new_comps, "data_model": new_dm})
        new_dm = apply_v1_data_model_update(
            rec.surface_id,
            temp_payload,
            path=data_model_path,
            value=data_model_value,
        )
    try:
        if data_model is not None and data_model_value is UNSET:
            validate_data_model_keys(data_model)
            new_dm = to_jsonable_python(data_model)
        validate_data_model_keys(new_dm)
        if data_model is not None and data_model_value is UNSET:
            build_create_surface(rec.surface_id, components=new_comps, data_model=new_dm,
                                 catalog_id=rec.payload.catalog_id, validate=True)
        else:
            validate_surface_topology(new_comps, new_dm)
    except (A2uiError, ValidationError, ValueError, TypeError) as exc:
        raise CanvasError(
            "invalid_payload",
            f"Updated A2UI v1.0 surface failed topology check ({type(exc).__name__}): {exc}",
        ) from exc

    new_handler_code = rec.payload.handler_code
    if handler_code is not UNSET:
        if handler_code is None or (isinstance(handler_code, str) and not handler_code.strip()):
            new_handler_code = None
        else:
            from ara.core.surface_runtime import SurfaceHandlerError, validate_handler_code

            try:
                new_handler_code = validate_handler_code(handler_code)
            except SurfaceHandlerError as exc:
                raise CanvasError(
                    "invalid_handler_code",
                    str(exc),
                    hint="Define a top-level sync function `def handle_action(action, state, context):` returning a dict or None.",
                ) from exc

    new_tool_bindings = copy.deepcopy(rec.payload.tool_bindings)
    new_trusted_template = rec.payload.trusted_template
    if tool_bindings is not UNSET:
        try:
            new_tool_bindings = validate_tool_bindings(tool_bindings)
        except (ValidationError, ValueError, TypeError) as exc:
            raise CanvasError(
                "invalid_tool_bindings",
                f"Invalid `tool_bindings` ({type(exc).__name__}): {exc}",
            ) from exc
        if actor == "model":
            # Security: model edits to tool_bindings revoke template trust so
            # mutating bindings always confirm with exact tool + args.
            new_trusted_template = False
    if actor == "model" and recipe_binding is not UNSET:
        new_trusted_template = False
    if actor == "model" and new_trusted_template:
        changed_structure = any(item is not None for item in (root, components, remove_component_ids))
        new_trusted_template = not (
            changed_structure
            or new_handler_code != rec.payload.handler_code
            or binding_inputs_changed(new_tool_bindings, rec.payload.data_model, new_dm, components=new_comps)
        )

    new_payload = A2UIPayload(
        catalog_id=rec.payload.catalog_id,
        title=new_title,
        components=new_comps,
        data_model=new_dm,
        initial_data_model=copy.deepcopy(rec.payload.initial_data_model)
        if rec.payload.initial_data_model is not None
        else None,
        handler_code=new_handler_code,
        tool_bindings=new_tool_bindings,
        recipe_binding=_resolve_updated_recipe_binding(rec.payload.recipe_binding, recipe_binding),
        trusted_template=new_trusted_template,
        send_data_model=rec.payload.send_data_model,
    )

    return new_payload, prefix


def patch_surface_data(
    state: ThreadSurfaceState,
    *,
    surface_ref: str,
    patch: Mapping[str, Any],
    deletes: Sequence[str] = (),
    actor: CommitActor = "user",
    now: datetime | None = None,
) -> tuple[ThreadSurfaceState, CanvasCommit, SurfaceRecord, list[str]]:
    """Apply a path-level JSON-pointer leaf patch onto a live Canvas tile's `dataModel`.

    Preserves sibling paths modified concurrently by another actor (e.g. agent updating
    `/metrics` while the user edits `/form/notes`).
    """
    iid = state.resolve_instance_id(surface_ref)
    if iid is None or iid not in state.surfaces:
        raise CanvasError("not_found", f"Surface {surface_ref!r} not found.")
    cur = state.surfaces[iid]
    if cur.placement != "canvas" or not isinstance(cur.payload, A2UIPayload):
        raise CanvasError(
            "invalid_surface",
            f"Surface {cur.surface_id!r} does not accept live Canvas data patches.",
        )
    try:
        next_dm, changed_paths = apply_data_model_patch(cur.payload.data_model, patch, deletes)
    except ValueError as exc:
        raise CanvasError("invalid_patch", str(exc)) from exc

    nxt, commit, rec = state.update_surface(
        surface_ref=iid,
        actor=actor,
        data_model=next_dm,
        reveal_hint="none",
        now=now,
    )
    return nxt, commit, rec, changed_paths
