"""ChatGPT subscription provider (`chatgpt:<model>`) wrapping `OpenAICodexProvider`."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ara.providers.chatgpt.auth import (
    PROVIDER_NAME,
    ChatGPTCredentialSource,
    account_name,
    has_chatgpt_credentials,
    login_interactive,
)
from ara.providers.chatgpt.model import DEFAULT_MODELS, ChatGPTModel, discover_models
from ara.providers.chatgpt.provider import ChatGPTProvider

if TYPE_CHECKING:
    from pydantic_ai.settings import ModelSettings

__all__ = (
    "DEFAULT_MODELS",
    "PROVIDER_NAME",
    "ChatGPTCredentialSource",
    "ChatGPTModel",
    "ChatGPTProvider",
    "account_name",
    "build_model",
    "discover_models",
    "has_chatgpt_credentials",
    "login_interactive",
)

_PROVIDERS: dict[str, ChatGPTProvider] = {}


def build_model(
    model_name: str,
    *,
    profile: str | None = None,
    settings: ModelSettings | None = None,
) -> ChatGPTModel:
    """Build a `ChatGPTModel` for `model_name`, reusing the cached `ChatGPTProvider` for `profile`."""
    key = account_name(profile)
    provider = _PROVIDERS.get(key)
    if provider is None:
        provider = ChatGPTProvider(profile=profile)
        _PROVIDERS[key] = provider
    return ChatGPTModel(model_name, provider=provider, settings=settings)
