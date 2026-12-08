"""Schema and provenance for declarative Canvas templates."""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ara.core.canvas.binding_spec import ToolBinding
from ara.core.canvas.models import (
    DEFAULT_PAGE_ID, DEFAULT_PAGE_TITLE, MAX_CANVAS_PAGES, MAX_CANVAS_TILES,
    CanvasError, TileSize, default_page_title, normalize_page_id,
)
from ara.core.canvas.payloads import validate_data_model_keys
from ara.core.recipes.spec import QueryRecipe, RecipeTileBinding, validate_recipes_map

TEMPLATE_SCHEMA_VERSION: Literal[1] = 1
TEMPLATE_FILE_SUFFIXES: tuple[str, ...] = (".yaml", ".yml", ".json")
MAX_TEMPLATE_FILE_BYTES = 1024 * 1024  # 1 MiB guard before parsing
TEMPLATE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
TILE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")

TemplateSource = Literal["workspace", "user", "package"]
TemplateScope = Literal["workspace", "user"]
TemplateApplyMode = Literal["replace", "append", "new_page"]


class CanvasTemplateError(CanvasError):
    """Structured error raised during Canvas template loading, validation, or save."""


def normalize_template_name(raw: str) -> str:
    """Validate and return a normalized lowercase ASCII template slug."""
    cleaned = raw.strip().lower()
    if not cleaned or not TEMPLATE_NAME_RE.fullmatch(cleaned):
        raise CanvasTemplateError(
            "invalid_template_name",
            f"Invalid canvas template name {raw!r}. Use lowercase letters, digits, '-' or '_' (1-64 chars, starting with letter or digit).",
        )
    return cleaned


def frozen_components(components: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the display content of action controls in a static snapshot."""
    frozen = []
    for component in components:
        node = {key: value for key, value in component.items() if key != "action"}
        if node.get("component") == "Button" and "child" in node:
            # Basic Catalog buttons require an action. A Column retains the child
            # and component identity without rendering an interactive control.
            node = {
                **{key: node[key] for key in ("id", "weight", "@accessibility") if key in node},
                "component": "Column",
                "children": [node["child"]],
            }
        if node.get("component") == "ActionForm":
            node["disabled"] = True
        frozen.append(node)
    return frozen


class CanvasTemplateTile(BaseModel):
    """One declarative A2UI v1.0 tile inside a Canvas template."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    id: str
    title: str | None = None
    size: TileSize = "normal"
    catalog_id: str | None = Field(default=None, alias="catalogId")
    components: list[dict[str, Any]]
    data_model: dict[str, Any] = Field(default_factory=dict, alias="dataModel")
    handler_code: str | None = Field(default=None, alias="handlerCode")
    tool_bindings: dict[str, ToolBinding] = Field(default_factory=dict, alias="toolBindings")
    recipe_binding: RecipeTileBinding | None = Field(default=None, alias="recipeBinding")
    send_data_model: bool = Field(default=False, alias="sendDataModel")
    inputs_schema: dict[str, Any] | None = Field(default=None, alias="inputsSchema")

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        cleaned = value.strip()
        if ":" in cleaned or not TILE_ID_RE.fullmatch(cleaned):
            raise ValueError(
                f"Invalid tile id {value!r}: use 1-64 ASCII characters [A-Za-z0-9_.-] without `:`."
            )
        return cleaned

    @field_validator("components")
    @classmethod
    def _validate_components_nonempty(cls, value: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not value:
            raise ValueError("Template tile must contain at least one A2UI component.")
        return value

    @field_validator("data_model")
    @classmethod
    def _validate_data_model(cls, value: dict[str, Any]) -> dict[str, Any]:
        validate_data_model_keys(value)
        return value

    @field_validator("inputs_schema")
    @classmethod
    def _validate_tile_inputs_schema(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is not None:
            from ara.core.template_library.validation import validate_json_schema

            validate_json_schema(value, label="tile inputs_schema")
        return value


class CanvasTemplatePage(BaseModel):
    """One named page inside a multi-page Canvas template."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    id: str
    title: str | None = None
    tiles: list[CanvasTemplateTile]

    @field_validator("id")
    @classmethod
    def _validate_page_id(cls, value: str) -> str:
        try:
            return normalize_page_id(value)
        except CanvasError as exc:
            raise ValueError(exc.message) from exc

    @field_validator("tiles")
    @classmethod
    def _validate_tiles_nonempty(cls, value: list[CanvasTemplateTile]) -> list[CanvasTemplateTile]:
        if not value:
            raise ValueError("Canvas template page must contain at least one tile.")
        return value


class CanvasTemplateSpec(BaseModel):
    """Canonical Canvas template definition (`.ara/canvases/<name>.yaml`).

    Supports single-page (`tiles: [...]`) and multi-page (`pages: [{id, title, tiles}, ...]`).
    """

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    version: Literal[1] = TEMPLATE_SCHEMA_VERSION
    name: str
    kind: Literal["template", "live_module", "snapshot"] = "template"
    authored_by: Literal["user", "model"] = Field(
        default="user", alias="authoredBy",
        description="Template provenance. Exports preserve unreviewed model-authored bindings and handlers.",
    )
    title: str | None = None
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    default_mode: TemplateApplyMode = Field(default="replace", alias="defaultMode")
    prompt_hint: str | None = Field(default=None, alias="promptHint")
    inputs_schema: dict[str, Any] | None = Field(default=None, alias="inputsSchema")
    required_components: list[str] = Field(default_factory=list, alias="requiredComponents")
    recipes: dict[str, QueryRecipe] = Field(default_factory=dict)
    tiles: list[CanvasTemplateTile] = Field(default_factory=list)
    pages: list[CanvasTemplatePage] = Field(default_factory=list)

    @field_validator("recipes", mode="before")
    @classmethod
    def _validate_recipes_field(cls, value: Any) -> dict[str, QueryRecipe]:
        return validate_recipes_map(value)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not cleaned or not TEMPLATE_NAME_RE.fullmatch(cleaned):
            raise ValueError(
                f"Invalid canvas template name {value!r}: use lowercase slug [a-z0-9][a-z0-9_-]* (1-64 chars)."
            )
        return cleaned

    @field_validator("tags")
    @classmethod
    def _normalize_tags(cls, value: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for raw in value:
            cleaned = str(raw).strip().lower()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                out.append(cleaned)
        return out

    @field_validator("inputs_schema")
    @classmethod
    def _validate_inputs_schema(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is not None:
            from ara.core.template_library.validation import validate_json_schema

            validate_json_schema(value, label="inputs_schema")
        return value

    def all_tiles(self) -> list[CanvasTemplateTile]:
        if self.pages:
            return [tile for page in self.pages for tile in page.tiles]
        return list(self.tiles)

    @property
    def is_multipage(self) -> bool:
        return bool(self.pages)

    @model_validator(mode="after")
    def _validate_tiles_and_pages(self) -> CanvasTemplateSpec:
        if self.tiles and self.pages:
            raise ValueError("Canvas template cannot specify both top-level `tiles` and `pages`.")
        all_tiles = self.all_tiles()
        if self.kind == "snapshot" and (self.recipes or any(
            tile.tool_bindings or tile.recipe_binding is not None or tile.handler_code is not None
            for tile in all_tiles
        )):
            raise ValueError("Snapshot templates cannot contain recipes, tool bindings, or handlers.")
        if not all_tiles:
            raise ValueError("Canvas template must define at least one tile.")
        if len(self.pages) > MAX_CANVAS_PAGES:
            raise ValueError(
                f"Canvas template defines {len(self.pages)} pages, exceeding limit of {MAX_CANVAS_PAGES}."
            )
        if len(all_tiles) > MAX_CANVAS_TILES:
            raise ValueError(
                f"Canvas template defines {len(all_tiles)} tiles, exceeding limit of {MAX_CANVAS_TILES}."
            )
        seen_pages: set[str] = set()
        for page in self.pages:
            if page.id in seen_pages:
                raise ValueError(f"Duplicate page id {page.id!r} in canvas template {self.name!r}.")
            seen_pages.add(page.id)
        seen_tiles: set[str] = set()
        for tile in all_tiles:
            if tile.id in seen_tiles:
                raise ValueError(f"Duplicate tile id {tile.id!r} in canvas template {self.name!r}.")
            seen_tiles.add(tile.id)
            if tile.recipe_binding is not None and tile.recipe_binding.recipe not in self.recipes:
                raise ValueError(
                    f"Tile {tile.id!r} references unknown recipe {tile.recipe_binding.recipe!r}."
                )
        return self


class CanvasTemplateSummary(BaseModel):
    """Compact template metadata returned by search/list endpoints and tools."""

    model_config = ConfigDict(populate_by_name=True)

    name: str
    title: str
    kind: Literal["template", "live_module", "snapshot"] = "template"
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    source: TemplateSource
    package_name: str | None = Field(default=None, alias="packageName")
    default_mode: TemplateApplyMode = Field(default="replace", alias="defaultMode")
    page_count: int = Field(default=1, alias="pageCount")
    page_ids: list[str] = Field(default_factory=list, alias="pageIds")
    tile_count: int = Field(alias="tileCount")
    tile_ids: list[str] = Field(default_factory=list, alias="tileIds")
    recipe_count: int = Field(default=0, alias="recipeCount")
    has_inputs: bool = Field(default=False, alias="hasInputs")
    has_handlers: bool = Field(default=False, alias="hasHandlers")
    ready_out_of_box: bool = Field(default=True, alias="readyOutOfBox")
    source_path: str | None = Field(default=None, alias="sourcePath")


class CanvasTemplateLoadError(BaseModel):
    """Diagnostic for an invalid template file encountered during discovery."""

    source: str
    error: str


@dataclass(frozen=True)
class LoadedCanvasTemplate:
    """Validated Canvas template with discovery provenance."""

    spec: CanvasTemplateSpec
    source: TemplateSource
    source_path: Path | None = None
    package_name: str | None = None

    @property
    def has_inputs(self) -> bool:
        return self.spec.inputs_schema is not None or any(
            t.inputs_schema is not None for t in self.spec.all_tiles()
        )

    @property
    def has_handlers(self) -> bool:
        return any(bool(t.handler_code and t.handler_code.strip()) for t in self.spec.all_tiles())

    @property
    def ready_out_of_box(self) -> bool:
        from ara.core.template_library.validation import schema_satisfied_by

        if self.spec.inputs_schema is not None and not schema_satisfied_by({}, self.spec.inputs_schema):
            return False
        for tile in self.spec.all_tiles():
            if tile.inputs_schema is not None and not schema_satisfied_by(
                tile.data_model, tile.inputs_schema
            ):
                return False
        return True

    def to_summary(self) -> CanvasTemplateSummary:
        all_tiles = self.spec.all_tiles()
        page_ids = [p.id for p in self.spec.pages] if self.spec.pages else [DEFAULT_PAGE_ID]
        return CanvasTemplateSummary(
            name=self.spec.name,
            title=self.spec.title or self.spec.name.replace("-", " ").replace("_", " ").title(),
            kind=self.spec.kind,
            description=self.spec.description,
            tags=list(self.spec.tags),
            source=self.source,
            package_name=self.package_name,
            default_mode=self.spec.default_mode,
            page_count=len(page_ids),
            page_ids=page_ids,
            tile_count=len(all_tiles),
            tile_ids=[t.id for t in all_tiles],
            recipe_count=len(self.spec.recipes),
            has_inputs=self.has_inputs,
            has_handlers=self.has_handlers,
            ready_out_of_box=self.ready_out_of_box,
            source_path=str(self.source_path) if self.source_path is not None else None,
        )

    def to_detail_dict(self) -> dict[str, Any]:
        """Full progressive-discovery payload for `describe_canvas_template` and REST detail."""
        summary = self.to_summary().model_dump(mode="json", by_alias=True)
        tile_page_map: dict[str, str] = {}
        pages_info: list[dict[str, Any]] = []
        if self.spec.pages:
            for p in self.spec.pages:
                for t in p.tiles:
                    tile_page_map[t.id] = p.id
                pages_info.append(
                    {
                        "id": p.id,
                        "title": p.title or default_page_title(p.id),
                        "tileIds": [t.id for t in p.tiles],
                    }
                )
        else:
            pages_info.append(
                {
                    "id": DEFAULT_PAGE_ID,
                    "title": DEFAULT_PAGE_TITLE,
                    "tileIds": [t.id for t in self.spec.tiles],
                }
            )
        tiles_info = [
            {
                "id": t.id,
                "pageId": tile_page_map.get(t.id, DEFAULT_PAGE_ID),
                "title": t.title,
                "size": t.size,
                "componentCount": len(t.components),
                "hasHandler": bool(t.handler_code and t.handler_code.strip()),
                "toolBindings": {k: v.tool for k, v in t.tool_bindings.items()},
                "recipeBinding": (
                    t.recipe_binding.model_dump(mode="json", by_alias=True, exclude_none=True)
                    if t.recipe_binding is not None
                    else None
                ),
                "dataModelKeys": sorted(t.data_model.keys()),
                "defaultDataModel": copy.deepcopy(t.data_model),
                "inputsSchema": copy.deepcopy(t.inputs_schema),
            }
            for t in self.spec.all_tiles()
        ]
        recipes_info = {
            r_name: {
                "version": r_spec.version,
                "title": r_spec.title,
                "description": r_spec.description,
                "authoredBy": r_spec.authored_by,
                "sources": {sn: src.tool for sn, src in r_spec.sources.items()},
                "defaults": copy.deepcopy(r_spec.defaults),
                "inputsSchema": copy.deepcopy(r_spec.inputs_schema),
            }
            for r_name, r_spec in self.spec.recipes.items()
        }
        return {
            **summary,
            "authoredBy": self.spec.authored_by,
            "promptHint": self.spec.prompt_hint,
            "inputsSchema": copy.deepcopy(self.spec.inputs_schema),
            "recipes": recipes_info,
            "pages": pages_info,
            "tiles": tiles_info,
        }


