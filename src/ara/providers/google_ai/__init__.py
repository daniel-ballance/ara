"""Google Antigravity ACP provider (`google-ai:<model>`) via `agent-client-protocol` + FastMCP."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ara.providers.google_ai.auth import (
    PROVIDER_NAME,
    AntigravityBinaryInfo,
    has_antigravity_credentials,
    login_interactive,
    resolve_antigravity_binary,
    subprocess_env,
)
from ara.providers.google_ai.model import DEFAULT_MODELS, GoogleAIModel, discover_models
from ara.providers.google_ai.provider import GoogleAIProvider

if TYPE_CHECKING:
    from pydantic_ai.settings import ModelSettings

__all__ = (
    "DEFAULT_MODELS",
    "PROVIDER_NAME",
    "AntigravityBinaryInfo",
    "GoogleAIModel",
    "GoogleAIProvider",
    "build_model",
    "discover_models",
    "has_antigravity_credentials",
    "login_interactive",
    "resolve_antigravity_binary",
    "subprocess_env",
)

# Cache one `GoogleAIModel` per model name so the ACP subprocess + FastMCP bridge
# stay warm across multi-turn Pax sessions.
_MODELS: dict[str, GoogleAIModel] = {}


def build_model(
    model_name: str, *, settings: ModelSettings | None = None
) -> GoogleAIModel:
    """Build or reuse a `GoogleAIModel` for `model_name`."""
    if settings is not None:
        return GoogleAIModel(model_name, settings=settings)
    model = _MODELS.get(model_name)
    if model is None:
        model = GoogleAIModel(model_name)
        _MODELS[model_name] = model
    return model
