"""YAML-spec adapters for model-referencing capabilities (`ModelFallback`, `FileUnderstanding`, `Advisor`).

SHIM(pydantic-ai): `FileUnderstanding` and `Advisor` spin up internal sub-agents
that do not inherit parent `resolve_model_id` hooks, and core/harness YAML specs
for `ModelFallback`, `FileUnderstanding`, and `Advisor` accept only bare model
strings without per-model `settings:` dicts (e.g. `{model: claude:claude-sonnet-5-5,
settings: {thinking: medium}}`).
Remove when: `pydantic_ai` supports global custom provider registration and
per-model `settings` in `ModelFallback` / `FileUnderstanding` / `Advisor` YAML specs.
"""

from dataclasses import dataclass, replace
from typing import Any

import pydantic_ai.capabilities as core_caps
lazy import pydantic_ai_harness as harness
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models import Model, infer_model
from pydantic_ai.settings import ModelSettings

from ara.providers import is_ara_model, resolve_model


def _resolve_model_spec(
    entry: str | dict[str, Any],
    *,
    settings: dict[str, Any] | None = None,
) -> str | Model:
    """Resolve a YAML model string or `{model, settings?}` mapping into a `Model` or name."""
    if isinstance(entry, dict):
        model_id = str(entry["model"])
        raw_settings = entry.get("settings")
        if settings and isinstance(raw_settings, dict):
            merged = {**settings, **raw_settings}
        elif isinstance(raw_settings, dict):
            merged = raw_settings
        else:
            merged = settings
    else:
        model_id = str(entry)
        merged = settings

    model_settings = ModelSettings(**merged) if isinstance(merged, dict) and merged else None

    if is_ara_model(model_id):
        return resolve_model(model_id, settings=model_settings)
    if model_settings is not None:
        inferred = infer_model(model_id)
        inferred._settings = model_settings
        return inferred
    return model_id


def build_model_fallback_type() -> type[AbstractCapability[Any]]:
    """Build a YAML-loadable `ModelFallback` supporting Ara prefixes and per-model `settings:`."""

    @dataclass(init=False)
    class _SpecModelFallback(core_caps.ModelFallback):
        @classmethod
        def get_serialization_name(cls) -> str:
            return "ModelFallback"

        @classmethod
        def from_spec(
            cls,
            models: str | dict[str, Any] | list[str | dict[str, Any]],
            *,
            settings: dict[str, Any] | None = None,
            fallback_on: str | list[str] = (
                "ModelAPIError",
                "ContentFilterError",
                "OutputTokenLimitExceeded",
            ),
            sticky: bool = False,
        ) -> core_caps.ModelFallback:
            from pydantic_ai.capabilities.model_fallback import (
                _SPEC_FALLBACK_ERRORS,
                spec_exception_types,
            )

            items = [models] if isinstance(models, (str, dict)) else list(models)
            resolved = [_resolve_model_spec(item, settings=settings) for item in items]
            error_types = spec_exception_types(
                fallback_on, _SPEC_FALLBACK_ERRORS, owner="ModelFallback", param="fallback_on"
            )
            return core_caps.ModelFallback(*resolved, fallback_on=error_types, sticky=sticky)

    return _SpecModelFallback


def build_file_understanding_type() -> type[AbstractCapability[Any]]:
    """Build a YAML-loadable `FileUnderstanding` supporting Ara prefixes and `settings:`."""

    @dataclass(init=False)
    class _SpecFileUnderstanding(core_caps.FileUnderstanding):
        @classmethod
        def get_serialization_name(cls) -> str:
            return "FileUnderstanding"

        @classmethod
        def from_spec(
            cls,
            *,
            fallback_subagent_model: str | dict[str, Any],
            settings: dict[str, Any] | None = None,
            **kwargs: Any,
        ) -> core_caps.FileUnderstanding:
            resolved = _resolve_model_spec(fallback_subagent_model, settings=settings)
            return core_caps.FileUnderstanding(fallback_subagent_model=resolved, **kwargs)

    return _SpecFileUnderstanding


def build_advisor_type() -> type[AbstractCapability[Any]]:
    """Build a YAML-loadable `Advisor` supporting Ara prefixes and `settings:`."""

    @dataclass(init=False)
    class _SpecAdvisor(harness.Advisor):
        @classmethod
        def get_serialization_name(cls) -> str:
            return "Advisor"

        async def _prepare_local(self, ctx: Any, tool_def: Any) -> Any:
            td = await super()._prepare_local(ctx, tool_def)
            # SHIM(pydantic-ai-harness): `Advisor`'s default text-output local tool
            # has no structured return schema, so `IncludeToolReturnSchemas(tools='all')`
            # emits a UserWarning on every request unless it opts out explicitly.
            # Remove when: `Advisor._default_local()` sets `include_return_schema=False`
            # for plain-text advisors.
            if self.output_type is str and td.include_return_schema is None:
                td = replace(td, include_return_schema=False)
            return td

        @classmethod
        def from_spec(
            cls,
            *,
            model: str | dict[str, Any],
            settings: dict[str, Any] | None = None,
            **kwargs: Any,
        ) -> harness.Advisor:
            resolved = _resolve_model_spec(model, settings=settings)
            return cls(model=resolved, **kwargs)

    return _SpecAdvisor
