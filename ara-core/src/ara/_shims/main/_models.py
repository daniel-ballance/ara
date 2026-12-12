"""Shared Ara model-resolution primitives used across YAML capability shims.

SHIM(pydantic-ai): Core `Agent` / `SubAgents` / `FileUnderstanding` / `Advisor`
only resolve built-in provider prefixes and do not accept per-model `settings:`
dicts in YAML specs.
Remove when: `pydantic_ai` supports global custom provider registration and
per-model `settings` in YAML capability specs.
"""

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field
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


class ModelSpec(BaseModel):
    """YAML model option. Keep provider-specific settings intact."""

    model: str = Field(min_length=1)
    settings: dict[str, Any] | None = None


def resolve_model_spec(
    entry: str | dict[str, Any] | ModelSpec,
    *,
    settings: dict[str, Any] | None = None,
) -> str | Model:
    """Resolve a YAML model string or `{model, settings?}` mapping into a `Model` or name."""
    option = ModelSpec(model=entry) if isinstance(entry, str) else ModelSpec.model_validate(entry)
    model_id = option.model
    merged = (settings or {}) | (option.settings or {})
    model_settings = ModelSettings(**merged) if merged else None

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
