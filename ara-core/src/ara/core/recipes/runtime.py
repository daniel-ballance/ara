"""Pure parameter/clock resolution and sandboxed Monty execution for Query Recipes."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from pydantic import BaseModel, Field

from ara.core.recipes.spec import RecipeError, validate_transform_code


class SourceOutcome(BaseModel):
    """Normalized read result for one source inside a `QueryRecipe` run."""

    ok: bool
    data: Any = None
    items: list[Any] = Field(default_factory=list)
    pages_fetched: int = 0
    truncated: bool = False
    error: str | None = None
    error_code: str | None = None
    schema_drifted: bool = False
    expected_schema_digest: str | None = None
    actual_schema_digest: str | None = None


class RecipeRunResult(BaseModel):
    """Structured outcome of executing one `QueryRecipe` at a single sampled `as_of`."""

    ok: bool
    recipe_name: str
    as_of: str
    degraded: bool = False
    output: dict[str, Any] | None = None
    error: str | None = None
    error_code: str | None = None
    sources: dict[str, SourceOutcome] = Field(default_factory=dict)
    last_complete_as_of: str | None = None

    def status_payload(self) -> dict[str, Any]:
        drifted = [name for name, src in self.sources.items() if src.schema_drifted]
        payload: dict[str, Any] = {
            "ok": self.ok,
            "recipe": self.recipe_name,
            "asOf": self.as_of,
            "degraded": self.degraded,
            "lastCompleteAsOf": self.last_complete_as_of,
            "error": self.error or "",
            "sources": {
                name: {
                    "ok": src.ok,
                    "error": src.error,
                    "errorCode": src.error_code,
                    "truncated": src.truncated,
                    "pagesFetched": src.pages_fetched,
                    "schemaDrifted": src.schema_drifted,
                }
                for name, src in self.sources.items()
            },
        }
        if self.error_code:
            payload["code"] = self.error_code
        if drifted:
            payload["driftedSources"] = drifted
        return payload


def _format_utc_iso(dt: datetime) -> str:
    """Format a UTC timestamp with whole-second RFC 3339 precision (`...Z`) accepted by Java/REST APIs."""
    return dt.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _resolve_numeric(spec_val: Any, params: Mapping[str, Any], *, label: str) -> float:
    if isinstance(spec_val, str):
        key = spec_val[1:] if spec_val.startswith("$") else spec_val
        raw = params.get(key)
    else:
        raw = spec_val
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise RecipeError("invalid_params", f"Recipe {label} resolved to non-numeric value {raw!r}.")
    return float(raw)


def _resolve_value(value: Any, *, params: Mapping[str, Any], as_of: datetime) -> Any:
    if isinstance(value, str):
        if value == "$as_of":
            return _format_utc_iso(as_of)
        if value.startswith("$") and len(value) > 1 and value[1:] in params:
            return params[value[1:]]
        return value
    if isinstance(value, Mapping):
        if len(value) == 1:
            if "$param" in value:
                key = str(value["$param"])
                return params.get(key)
            if "$as_of" in value:
                return _format_utc_iso(as_of)
            if "$as_of_minus_hours" in value:
                hours = _resolve_numeric(value["$as_of_minus_hours"], params, label="$as_of_minus_hours")
                return _format_utc_iso(as_of - timedelta(hours=hours))
            if "$as_of_minus_seconds" in value:
                secs = _resolve_numeric(value["$as_of_minus_seconds"], params, label="$as_of_minus_seconds")
                return _format_utc_iso(as_of - timedelta(seconds=secs))
        return {
            k: _resolve_value(v, params=params, as_of=as_of)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_resolve_value(item, params=params, as_of=as_of) for item in value]
    return value


def resolve_source_args(
    raw_args: Mapping[str, Any],
    *,
    params: Mapping[str, Any],
    as_of: datetime,
) -> dict[str, Any]:
    """Resolve `$param` and `$as_of*` placeholders in source arguments, omitting `None` values."""
    out: dict[str, Any] = {}
    for key, val in raw_args.items():
        resolved = _resolve_value(val, params=params, as_of=as_of)
        if resolved is not None:
            out[str(key)] = resolved
    return out


class PureFunctionRunner(Protocol):
    async def __call__(
        self,
        code: str,
        *,
        fn_name: str,
        arg_values: dict[str, Any],
    ) -> Any: ...


async def run_recipe_transform(
    run_pure: PureFunctionRunner,
    code: str,
    *,
    sources: Mapping[str, SourceOutcome],
    params: Mapping[str, Any],
    as_of: datetime,
) -> dict[str, Any]:
    """Execute `def transform(sources, params, context):` inside Monty and validate a dict result."""
    try:
        validate_transform_code(code)
    except ValueError as exc:
        raise RecipeError("invalid_transform", str(exc)) from exc

    sources_payload = {
        name: src.model_dump(mode="json")
        for name, src in sources.items()
    }
    context_payload = {
        "as_of": _format_utc_iso(as_of),
        "as_of_epoch": as_of.timestamp(),
    }
    try:
        raw = await run_pure(
            code,
            fn_name="transform",
            arg_values={
                "__ara_sources": sources_payload,
                "__ara_params": dict(params),
                "__ara_context": context_payload,
            },
        )
    except Exception as exc:
        raise RecipeError("transform_failed", f"Recipe transform failed: {exc}") from exc

    if not isinstance(raw, dict):
        raise RecipeError(
            "invalid_output",
            f"Recipe `transform(...)` must return a dict, got {type(raw).__name__}.",
        )
    return raw
