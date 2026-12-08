"""Schema, validation, and data-stripping helpers for versioned read-only Query Recipes."""

from __future__ import annotations

import ast
import copy
import re
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ara.core.canvas.binding_spec import EventSubscriptionSpec, MAX_SUBSCRIBE_ON_ENTRIES
from ara.core.canvas.pointers import (
    FORBIDDEN_DATA_MODEL_KEYS,
    apply_pointer_patch,
    delete_json_pointer,
    validate_json_pointer,
)

RECIPE_SCHEMA_VERSION: Literal[1] = 1
MAX_RECIPE_SOURCES = 12
MAX_RECIPE_PAGES = 20
MAX_RECIPE_PAGE_SIZE = 200
MAX_RECIPES_PER_TEMPLATE = 12
MAX_RECIPE_PROJECTIONS = 32
MAX_TRANSFORM_CODE_BYTES = 32 * 1024

_RECIPE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_SOURCE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,47}$")
_TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_.:/-]{1,128}$")
_ACTION_NAME_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_SCHEMA_DIGEST_RE = re.compile(r"^(?:sha256:)?[0-9a-f]{64}$")


class RecipeError(Exception):
    """Structured error raised during Query Recipe validation or execution."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def normalize_recipe_name(raw: str) -> str:
    cleaned = str(raw).strip().lower()
    if not cleaned or not _RECIPE_NAME_RE.fullmatch(cleaned):
        raise ValueError(
            f"Invalid recipe name {raw!r}: use lowercase slug [a-z0-9][a-z0-9_-]* (1-64 chars)."
        )
    return cleaned


def validate_transform_code(code: str) -> str:
    """Validate pure recipe `transform_code` syntax and `def transform(sources, params, context):` signature."""
    if not isinstance(code, str) or not code.strip():
        raise ValueError("`transform_code` must be a non-empty Python source string.")
    encoded = code.encode("utf-8")
    if len(encoded) > MAX_TRANSFORM_CODE_BYTES:
        raise ValueError(
            f"`transform_code` ({len(encoded)} bytes) exceeds maximum ({MAX_TRANSFORM_CODE_BYTES} bytes)."
        )
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        loc = f"line {exc.lineno}" if exc.lineno else "syntax"
        raise ValueError(f"Invalid Python syntax in `transform_code` ({loc}): {exc.msg}") from exc

    fn_node: ast.FunctionDef | ast.AsyncFunctionDef | None = None
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "transform":
            fn_node = node
            break
    if fn_node is None:
        raise ValueError(
            "`transform_code` must define a top-level `def transform(sources, params, context):` function."
        )
    if isinstance(fn_node, ast.AsyncFunctionDef):
        raise ValueError(
            "`transform` must be a synchronous `def transform(sources, params, context):` function."
        )
    args = fn_node.args
    total_positional = len(args.posonlyargs) + len(args.args)
    min_positional = total_positional - len(args.defaults)
    has_varargs = args.vararg is not None
    if min_positional > 3 or (not has_varargs and total_positional < 3):
        raise ValueError(
            "`transform` must accept 3 positional arguments: `def transform(sources, params, context):`."
        )
    return code


def _validate_safe_keys(value: Any, *, depth: int = 0) -> None:
    if depth > 16:
        raise ValueError("Recipe mapping exceeds maximum nesting depth (16).")
    if isinstance(value, Mapping):
        for k, v in value.items():
            key = str(k)
            if key in FORBIDDEN_DATA_MODEL_KEYS:
                raise ValueError(f"Forbidden key {key!r} in recipe specification.")
            _validate_safe_keys(v, depth=depth + 1)
    elif isinstance(value, list):
        for item in value:
            _validate_safe_keys(item, depth=depth + 1)


class RecipeSource(BaseModel):
    """One read-only MCP tool source inside a `QueryRecipe`."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    paginate: bool = False
    max_pages: int = Field(default=5, ge=1, le=MAX_RECIPE_PAGES, alias="maxPages")
    page_size: int = Field(default=50, ge=1, le=MAX_RECIPE_PAGE_SIZE, alias="pageSize")
    limit_arg: str = Field(default="limit", alias="limitArg")
    offset_arg: str = Field(default="offset", alias="offsetArg")
    items_key: str = Field(default="items", alias="itemsKey")
    next_offset_key: str = Field(default="next_offset", alias="nextOffsetKey")
    required: bool = True
    schema_digest: str | None = Field(default=None, alias="schemaDigest")

    @field_validator("schema_digest")
    @classmethod
    def _validate_schema_digest(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip().lower()
        if not cleaned:
            return None
        if not _SCHEMA_DIGEST_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid recipe source schema_digest {value!r}.")
        return cleaned if cleaned.startswith("sha256:") else f"sha256:{cleaned}"

    @field_validator("tool")
    @classmethod
    def _validate_tool(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or not _TOOL_NAME_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid MCP tool name {value!r} in recipe source.")
        return cleaned

    @field_validator("args")
    @classmethod
    def _validate_args(cls, value: dict[str, Any]) -> dict[str, Any]:
        _validate_safe_keys(value)
        return value


class QueryRecipe(BaseModel):
    """Declarative, versioned read-only cross-service query and Monty join transform."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    version: Literal[1] = RECIPE_SCHEMA_VERSION
    title: str | None = None
    description: str = ""
    authored_by: Literal["user", "model"] = Field(default="user", alias="authoredBy")
    inputs_schema: dict[str, Any] | None = Field(default=None, alias="inputsSchema")
    defaults: dict[str, Any] = Field(default_factory=dict)
    sources: dict[str, RecipeSource]
    transform_code: str = Field(alias="transformCode")
    output_schema: dict[str, Any] | None = Field(default=None, alias="outputSchema")
    refresh_on: list[str] = Field(default_factory=list, alias="refreshOn")

    @field_validator("sources")
    @classmethod
    def _validate_sources(cls, value: dict[str, RecipeSource]) -> dict[str, RecipeSource]:
        if not value:
            raise ValueError("Query recipe must declare at least one read-only MCP source.")
        if len(value) > MAX_RECIPE_SOURCES:
            raise ValueError(f"Query recipe exceeds maximum of {MAX_RECIPE_SOURCES} sources.")
        out: dict[str, RecipeSource] = {}
        for key, src in value.items():
            clean_key = str(key).strip()
            if not _SOURCE_NAME_RE.fullmatch(clean_key) or clean_key in FORBIDDEN_DATA_MODEL_KEYS:
                raise ValueError(f"Invalid recipe source key {key!r}.")
            out[clean_key] = src
        return out

    @field_validator("transform_code")
    @classmethod
    def _validate_code(cls, value: str) -> str:
        return validate_transform_code(value)

    @field_validator("defaults")
    @classmethod
    def _validate_defaults(cls, value: dict[str, Any]) -> dict[str, Any]:
        _validate_safe_keys(value)
        return value

    @field_validator("inputs_schema", "output_schema")
    @classmethod
    def _validate_schemas(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is not None:
            _validate_safe_keys(value)
            from jsonschema import Draft202012Validator, SchemaError

            try:
                Draft202012Validator.check_schema(value)
            except SchemaError as exc:
                raise ValueError(f"Invalid recipe JSON schema: {exc.message}") from exc
        return value

    @field_validator("refresh_on")
    @classmethod
    def _validate_refresh_on(cls, value: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for raw in value:
            cleaned = str(raw).strip()
            if not cleaned or not _TOOL_NAME_RE.fullmatch(cleaned):
                raise ValueError(f"Invalid refresh_on tool name {raw!r}.")
            if cleaned not in seen:
                seen.add(cleaned)
                out.append(cleaned)
        return out


class RecipeTileBinding(BaseModel):
    """Declares how one Canvas tile projects fields from a shared `QueryRecipe`."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    recipe: str
    projections: dict[str, str] = Field(default_factory=dict)
    result_path: str | None = Field(default=None, alias="resultPath")
    status_path: str | None = Field(default="/recipeStatus", alias="statusPath")
    loading_path: str | None = Field(default=None, alias="loadingPath")
    error_path: str | None = Field(default="/error", alias="errorPath")
    on_load: bool = Field(default=True, alias="onLoad")
    refresh_action: str | None = Field(default=None, alias="refreshAction")
    subscribe_on: list[EventSubscriptionSpec] = Field(default_factory=list, alias="subscribeOn")

    @field_validator("subscribe_on")
    @classmethod
    def _validate_subscribe_on(cls, value: list[EventSubscriptionSpec]) -> list[EventSubscriptionSpec]:
        if len(value) > MAX_SUBSCRIBE_ON_ENTRIES:
            raise ValueError(f"subscribe_on exceeds maximum of {MAX_SUBSCRIBE_ON_ENTRIES} subscriptions.")
        return value

    @field_validator("recipe")
    @classmethod
    def _validate_recipe(cls, value: str) -> str:
        return normalize_recipe_name(value)

    @field_validator("projections")
    @classmethod
    def _validate_projections(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > MAX_RECIPE_PROJECTIONS:
            raise ValueError(f"Recipe projections exceed maximum of {MAX_RECIPE_PROJECTIONS} entries.")
        return {
            validate_json_pointer(tile_ptr): validate_json_pointer(src_ptr)
            for tile_ptr, src_ptr in value.items()
        }

    @field_validator("result_path", "status_path", "loading_path", "error_path")
    @classmethod
    def _validate_optional_pointer(cls, value: str | None) -> str | None:
        return None if value is None else validate_json_pointer(value)

    @field_validator("refresh_action")
    @classmethod
    def _validate_refresh_action(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned or not _ACTION_NAME_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid recipe refresh_action {value!r}.")
        return cleaned

    @model_validator(mode="after")
    def _ensure_target(self) -> RecipeTileBinding:
        if not self.projections and self.result_path is None:
            self.result_path = "/recipe"
        return self


def validate_recipes_map(raw: Mapping[str, Any] | None) -> dict[str, QueryRecipe]:
    """Validate and normalize a mapping of recipe name -> `QueryRecipe`."""
    if not raw:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError("`recipes` must be a mapping of recipe name -> QueryRecipe.")
    if len(raw) > MAX_RECIPES_PER_TEMPLATE:
        raise ValueError(f"`recipes` exceeds maximum of {MAX_RECIPES_PER_TEMPLATE} recipes.")
    out: dict[str, QueryRecipe] = {}
    for name, spec in raw.items():
        norm = normalize_recipe_name(str(name))
        if isinstance(spec, QueryRecipe):
            out[norm] = spec
        elif isinstance(spec, Mapping):
            out[norm] = QueryRecipe.model_validate(dict(spec))
        else:
            raise ValueError(f"Recipe {name!r} must be an object.")
    return out


def strip_live_recipe_tile_data(
    data_model: Mapping[str, Any],
    binding: RecipeTileBinding,
) -> dict[str, Any]:
    """Strip live upstream dataset fields from a recipe-bound tile before saving a Live Module.

    Preserves unrelated static UI defaults while replacing projected lists with `[]`,
    projected dicts with `{}`, scalars with `None`, and clearing runtime status/error values
    so live tenant data never leaks into version-controlled template YAML.
    """
    cleaned = copy.deepcopy(dict(data_model))
    paths_to_blank: list[str] = list(binding.projections.keys())
    if binding.result_path is not None:
        paths_to_blank.append(binding.result_path)
    patch: dict[str, Any] = {}
    for ptr in paths_to_blank:
        # Look up current shape to keep empty structural placeholders (`[]` / `{}`) for tables/charts.
        cur: Any = cleaned
        found = True
        for seg in [s.replace("~1", "/").replace("~0", "~") for s in ptr.lstrip("/").split("/") if s]:
            if isinstance(cur, Mapping) and seg in cur:
                cur = cur[seg]
            else:
                found = False
                break
        if not found:
            continue
        if isinstance(cur, list):
            patch[ptr] = []
        elif isinstance(cur, Mapping):
            patch[ptr] = {}
        elif isinstance(cur, bool):
            patch[ptr] = False
        elif isinstance(cur, (int, float)):
            patch[ptr] = 0
        else:
            patch[ptr] = ""
    if binding.loading_path is not None:
        patch[binding.loading_path] = False
    if binding.error_path is not None:
        patch[binding.error_path] = ""
    if patch:
        cleaned = apply_pointer_patch(cleaned, patch)
    if binding.status_path is not None:
        cleaned = delete_json_pointer(cleaned, binding.status_path)
    return cleaned
