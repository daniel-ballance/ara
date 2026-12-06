"""Per-window `PageState` keyed by `(scope_id, view_id)` with single-writer and taint tracking."""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic_core import to_json

from ara.core.canvas.pointers import (
    FORBIDDEN_DATA_MODEL_KEYS,
    apply_pointer_patch,
    delete_json_pointer,
    get_json_pointer,
    validate_json_pointer,
)

MAX_PAGE_STATE_BYTES = 16 * 1024
MAX_PAGE_STATE_DEPTH = 4
MAX_PAGE_STATE_SCALAR_CHARS = 256
MAX_SELECTION_IDS = 500

PageWriter = Literal["user", "model"]
_USER_ONLY_ROOTS = frozenset({"selection", "activeRecord"})


def _root_segment(pointer: str) -> str:
    stripped = pointer.lstrip("/")
    return stripped.split("/", 1)[0] if stripped else ""


def validate_page_state_value(value: Any, *, depth: int = 0) -> None:
    """Enforce `PageState` structural bounds: depth <= 4, scalars <= 256 chars, no forbidden keys."""
    if depth > MAX_PAGE_STATE_DEPTH:
        raise ValueError(f"PageState value exceeds maximum nesting depth ({MAX_PAGE_STATE_DEPTH}).")
    if isinstance(value, str):
        if len(value) > MAX_PAGE_STATE_SCALAR_CHARS:
            raise ValueError(
                f"PageState string scalar ({len(value)} chars) exceeds {MAX_PAGE_STATE_SCALAR_CHARS}-char limit."
            )
        return
    if isinstance(value, (int, float, bool)) or value is None:
        return
    if isinstance(value, Mapping):
        for raw_key, child in value.items():
            key = str(raw_key)
            if key in FORBIDDEN_DATA_MODEL_KEYS:
                raise ValueError(f"Forbidden key {key!r} in PageState.")
            if len(key) > MAX_PAGE_STATE_SCALAR_CHARS:
                raise ValueError(f"PageState key exceeds {MAX_PAGE_STATE_SCALAR_CHARS}-char limit.")
            validate_page_state_value(child, depth=depth + 1)
        return
    if isinstance(value, list):
        if len(value) > MAX_SELECTION_IDS:
            raise ValueError(f"PageState array ({len(value)} items) exceeds maximum length ({MAX_SELECTION_IDS}).")
        for item in value:
            validate_page_state_value(item, depth=depth + 1)
        return
    raise ValueError(f"Unsupported PageState value type: {type(value).__name__}.")


def _validate_selection_shape(selection: Any) -> None:
    if selection is None:
        return
    if isinstance(selection, list):
        if len(selection) > MAX_SELECTION_IDS:
            raise ValueError(f"PageState /selection exceeds {MAX_SELECTION_IDS} explicit IDs.")
        return
    if isinstance(selection, Mapping):
        if "ids" in selection and isinstance(selection["ids"], list):
            if len(selection["ids"]) > MAX_SELECTION_IDS:
                raise ValueError(f"PageState /selection/ids exceeds {MAX_SELECTION_IDS} explicit IDs.")
            return
        if selection.get("all_matching") is True:
            if not isinstance(selection.get("filter_digest"), str) or not selection["filter_digest"].strip():
                raise ValueError("PageState /selection with all_matching=true requires non-empty filter_digest.")
            excluded = selection.get("except", [])
            if not isinstance(excluded, list) or len(excluded) > MAX_SELECTION_IDS:
                raise ValueError(f"PageState /selection/except must be a list of <= {MAX_SELECTION_IDS} IDs.")
            return
        return
    raise ValueError("PageState /selection must be a list of IDs or a bounded selection object.")


def normalize_page_pointer(raw: str) -> str:
    """Normalize either `@page/foo` or `/foo` into a canonical JSON Pointer `/foo`."""
    cleaned = raw.strip()
    if cleaned.startswith("@page/"):
        cleaned = cleaned[len("@page"):]
    elif cleaned == "@page":
        raise ValueError("PageState pointer must address a specific path under @page/...")
    return validate_json_pointer(cleaned)


class PageStateSnapshot(BaseModel):
    """Authoritative snapshot for one `(scope_id, view_id)` window."""

    model_config = ConfigDict(populate_by_name=True)

    scope_id: str = Field(alias="scopeId")
    view_id: str = Field(alias="viewId")
    page_rev: int = Field(default=0, alias="pageRev")
    data: dict[str, Any] = Field(default_factory=dict)
    last_writer: dict[str, PageWriter] = Field(default_factory=dict, alias="lastWriter")


class PageStateDelta(BaseModel):
    """Monotonic delta emitted on every accepted `PageState` mutation."""

    model_config = ConfigDict(populate_by_name=True)

    scope_id: str = Field(alias="scopeId")
    view_id: str = Field(alias="viewId")
    page_rev: int = Field(alias="pageRev")
    writer: PageWriter
    patch: dict[str, Any] = Field(default_factory=dict)
    deletes: list[str] = Field(default_factory=list)


PageStateChangeHook = Callable[[PageStateSnapshot, PageStateDelta, list[str]], None]


class PageStateStore:
    """In-memory per-window `PageState` store with strict bounds, single-writer rules, and taint tracking."""

    def __init__(self, *, on_change: PageStateChangeHook | None = None) -> None:
        self._views: dict[tuple[str, str], PageStateSnapshot] = {}
        self._on_change = on_change

    def set_on_change(self, hook: PageStateChangeHook | None) -> None:
        self._on_change = hook

    def get(self, scope_id: str, view_id: str) -> PageStateSnapshot:
        snap = self._views.get((scope_id, view_id))
        if snap is None:
            return PageStateSnapshot(scope_id=scope_id, view_id=view_id)
        return snap.model_copy(deep=True)

    def list_views(self, scope_id: str) -> list[str]:
        return sorted(vid for sid, vid in self._views if sid == scope_id)

    def patch(
        self,
        scope_id: str,
        view_id: str,
        *,
        patch: Mapping[str, Any] | None = None,
        deletes: Sequence[str] = (),
        writer: PageWriter = "user",
    ) -> tuple[PageStateSnapshot, PageStateDelta]:
        """Validate, apply, and version one `PageState` patch for `(scope_id, view_id)`."""
        if not scope_id.strip() or not view_id.strip():
            raise ValueError("`scope_id` and `view_id` must be non-empty.")

        norm_patch: dict[str, Any] = {}
        for raw_ptr, val in (patch or {}).items():
            ptr = normalize_page_pointer(str(raw_ptr))
            root = _root_segment(ptr)
            if writer == "model" and (root in _USER_ONLY_ROOTS or root != "agent"):
                raise PermissionError(
                    f"Model writer cannot mutate PageState path {ptr!r}; only /agent/* proposal paths are permitted."
                )
            validate_page_state_value(val, depth=1)
            norm_patch[ptr] = copy.deepcopy(val)

        norm_deletes: list[str] = []
        for raw_ptr in deletes:
            ptr = normalize_page_pointer(str(raw_ptr))
            root = _root_segment(ptr)
            if writer == "model" and (root in _USER_ONLY_ROOTS or root != "agent"):
                raise PermissionError(
                    f"Model writer cannot delete PageState path {ptr!r}; only /agent/* proposal paths are permitted."
                )
            if ptr not in norm_deletes:
                norm_deletes.append(ptr)

        current = self._views.get((scope_id, view_id)) or PageStateSnapshot(scope_id=scope_id, view_id=view_id)
        next_data = copy.deepcopy(current.data)
        if norm_patch:
            next_data = apply_pointer_patch(next_data, norm_patch)
        for ptr in norm_deletes:
            next_data = delete_json_pointer(next_data, ptr)

        validate_page_state_value(next_data, depth=0)
        if "selection" in next_data:
            _validate_selection_shape(next_data["selection"])
        encoded_size = len(to_json(next_data))
        if encoded_size > MAX_PAGE_STATE_BYTES:
            raise ValueError(
                f"PageState payload ({encoded_size} bytes) exceeds maximum ({MAX_PAGE_STATE_BYTES} bytes)."
            )

        next_writers = dict(current.last_writer)
        for ptr in norm_deletes:
            for existing_ptr in tuple(next_writers):
                if existing_ptr == ptr or existing_ptr.startswith(f"{ptr}/"):
                    next_writers.pop(existing_ptr, None)
        for ptr in norm_patch:
            # Clear stale descendant taint markers when overwriting a parent path.
            for existing_ptr in tuple(next_writers):
                if existing_ptr.startswith(f"{ptr}/"):
                    next_writers.pop(existing_ptr, None)
            next_writers[ptr] = writer

        next_rev = current.page_rev + 1
        snap = PageStateSnapshot(
            scope_id=scope_id,
            view_id=view_id,
            page_rev=next_rev,
            data=next_data,
            last_writer=next_writers,
        )
        self._views[(scope_id, view_id)] = snap
        delta = PageStateDelta(
            scope_id=scope_id,
            view_id=view_id,
            page_rev=next_rev,
            writer=writer,
            patch=norm_patch,
            deletes=norm_deletes,
        )
        changed_paths = sorted({f"@page{p}" for p in norm_patch} | {f"@page{p}" for p in norm_deletes})
        if self._on_change is not None and changed_paths:
            self._on_change(snap.model_copy(deep=True), delta, changed_paths)
        return snap.model_copy(deep=True), delta

    def read_pointer(self, scope_id: str, view_id: str, page_pointer: str, default: Any = None) -> tuple[Any, bool]:
        """Read `@page/...` value and report whether any writer along that path is model-tainted."""
        ptr = normalize_page_pointer(page_pointer)
        snap = self._views.get((scope_id, view_id))
        if snap is None:
            return default, False
        val = get_json_pointer(snap.data, ptr, default)
        tainted = self.is_path_tainted(scope_id, view_id, ptr)
        return copy.deepcopy(val), tainted

    def is_path_tainted(self, scope_id: str, view_id: str, page_pointer: str) -> bool:
        """Return True if `page_pointer` (or any ancestor/descendant) was last written by the model."""
        ptr = normalize_page_pointer(page_pointer)
        snap = self._views.get((scope_id, view_id))
        if snap is None:
            return False
        for recorded_ptr, who in snap.last_writer.items():
            if who != "model":
                continue
            if (
                recorded_ptr == ptr
                or ptr.startswith(f"{recorded_ptr}/")
                or recorded_ptr.startswith(f"{ptr}/")
            ):
                return True
        return False

    def clear(self, scope_id: str | None = None, view_id: str | None = None) -> None:
        if scope_id is None:
            self._views.clear()
            return
        for key in tuple(self._views):
            if key[0] == scope_id and (view_id is None or key[1] == view_id):
                self._views.pop(key, None)
