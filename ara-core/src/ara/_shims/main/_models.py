"""Shared Ara model-resolution primitives used across YAML capability shims.

SHIM(pydantic-ai): Core `Agent` / `SubAgents` / `FileUnderstanding` / `Advisor`
only resolve built-in provider prefixes and do not accept per-model `settings:`
dicts in YAML specs.
Remove when: `pydantic_ai` supports global custom provider registration and
per-model `settings` in YAML capability specs.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic_ai.capabilities import AbstractCapability
lazy from pydantic_ai.models import Model, ModelResolutionContext, infer_model
from pydantic_ai.settings import ModelSettings

lazy from ara.providers import is_ara_model, resolve_model


@dataclass
class AraModelResolver(AbstractCapability[Any]):
    """Resolve Ara custom provider prefixes (`chatgpt:`, `x:`, `claude:`, `google-ai:`).

    Attached to top-level agents, `SubAgents.shared_capabilities`, and
    `DynamicWorkflow` sub-agents so any capability calling `resolve_model_id`
    supports Ara-prefixed models in Ara TUI, remote web, headless `-p`, and Python.
    """

    async def resolve_model_id(
        self,
        ctx: ModelResolutionContext[Any],
        *,
        model_id: str,
    ) -> Model | None:
        del ctx
        if is_ara_model(model_id):
            return resolve_model(model_id)
        return None


def resolve_model_spec(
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
        # SHIM(pydantic-ai): `infer_model()` does not accept `settings=` directly, so we attach
        # per-model `ModelSettings` via private `_settings` for YAML capability model entries.
        # Remove when: `pydantic_ai.models.infer_model` accepts a `settings=` parameter.
        inferred._settings = model_settings
        return inferred
    return model_id
