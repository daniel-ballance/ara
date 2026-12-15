"""YAML-spec adapters for model-referencing capabilities (`ModelFallback`, `FileUnderstanding`, `Advisor`).

SHIM(pydantic-ai): `FileUnderstanding` and `Advisor` spin up internal sub-agents
that do not inherit parent `resolve_model_id` hooks, and core/harness YAML specs
for `ModelFallback`, `FileUnderstanding`, and `Advisor` accept only bare model
strings without per-model `settings:` dicts (e.g. `{model: claude:claude-sonnet-5-5,
settings: {thinking: medium}}`).
Remove when: `pydantic_ai` supports global custom provider registration and
per-model `settings` in `ModelFallback` / `FileUnderstanding` / `Advisor` YAML specs.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

import pydantic_ai.capabilities as core_caps
lazy import pydantic_ai_harness as harness
from pydantic_ai.capabilities import AbstractCapability

from ara._shims.main._models import ModelSpec, resolve_model_spec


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
            models: str | dict[str, Any] | Sequence[str | dict[str, Any]],
            *,
            settings: dict[str, Any] | None = None,
            **kwargs: Any,
        ) -> core_caps.ModelFallback:
            # Keep upstream validation, retry policy and lazy model aliases. Only
            # models with Ara settings need to become concrete objects here.
            items = [models] if isinstance(models, (str, dict)) else models
            options = [
                ModelSpec(model=item) if isinstance(item, str) else ModelSpec.model_validate(item)
                for item in items
            ]
            fallback = core_caps.ModelFallback.from_spec([option.model for option in options], **kwargs)
            fallback.models = [
                resolve_model_spec(option, settings=settings)
                if settings or option.settings else option.model
                for option in options
            ]
            return fallback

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
            resolved = resolve_model_spec(fallback_subagent_model, settings=settings)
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
            model: str | dict[str, Any],
            *,
            settings: dict[str, Any] | None = None,
            **kwargs: Any,
        ) -> harness.Advisor:
            resolved = resolve_model_spec(model, settings=settings)
            return cls(model=resolved, **kwargs)

    return _SpecAdvisor
