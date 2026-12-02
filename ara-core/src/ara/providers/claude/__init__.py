"""Anthropic Claude subscription provider (`claude:<model>`) via Claude Agent SDK + FastMCP."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ara.providers.claude.auth import (
    PROVIDER_NAME,
    ClaudeBinaryInfo,
    is_claude_authenticated,
    login_interactive,
    resolve_claude_binary,
    sdk_env,
    subprocess_env,
)
from ara.providers.claude.model import DEFAULT_MODELS, ClaudeModel, discover_models
from ara.providers.claude.provider import ClaudeProvider

if TYPE_CHECKING:
    from pydantic_ai.settings import ModelSettings

__all__ = (
    "DEFAULT_MODELS",
    "PROVIDER_NAME",
    "ClaudeBinaryInfo",
    "ClaudeModel",
    "ClaudeProvider",
    "build_model",
    "discover_models",
    "is_claude_authenticated",
    "login_interactive",
    "resolve_claude_binary",
    "sdk_env",
    "subprocess_env",
)

# Cache one `ClaudeModel` per model name so the stripped-down Claude Code
# subprocess + FastMCP bridge stay warm across multi-turn Pax sessions.
_MODELS: dict[str, ClaudeModel] = {}


def build_model(
    model_name: str, *, settings: ModelSettings | None = None
) -> ClaudeModel:
    """Build or reuse a `ClaudeModel` for `model_name`."""
    if settings is not None:
        return ClaudeModel(model_name, settings=settings)
    model = _MODELS.get(model_name)
    if model is None:
        model = ClaudeModel(model_name)
        _MODELS[model_name] = model
    return model
