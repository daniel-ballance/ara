"""Pydantic AI `Model` for ChatGPT subscriptions (`chatgpt:<model>`)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from pydantic_ai.models.openai_codex import OpenAICodexModel
from pydantic_ai.native_tools import AbstractNativeTool, WebSearchTool
from pydantic_ai.profiles import ModelProfileSpec
from pydantic_ai.providers import Provider
from pydantic_ai.settings import ModelSettings

from ara.providers.chatgpt.provider import ChatGPTProvider

if TYPE_CHECKING:
    from openai import AsyncOpenAI

# Fallback model list mirroring Pax's `CODEX_MODELS` when catalog discovery is offline.
DEFAULT_MODELS: tuple[str, ...] = (
    "gpt-6.2-sol",
    "gpt-6.2-astra",
    "gpt-6.1-sol",
    "gpt-6.1-terra",
    "gpt-6-astra",
    "gpt-6-sol",
    "gpt-6-luna",
    "gpt-5.6-luna",
    "gpt-5.6-terra",
    "gpt-5.6-sol",
)


class ChatGPTModel(OpenAICodexModel):
    """ChatGPT subscription model (`chatgpt:<model_name>`) backed by `ChatGPTProvider`."""

    def __init__(
        self,
        model_name: str,
        *,
        provider: Literal["chatgpt"] | Provider[AsyncOpenAI] = "chatgpt",
        profile: ModelProfileSpec | None = None,
        settings: ModelSettings | None = None,
    ) -> None:
        resolved_provider: Provider[AsyncOpenAI] = (
            ChatGPTProvider() if provider == "chatgpt" else provider
        )
        super().__init__(
            model_name,
            provider=resolved_provider,
            profile=profile,
            settings=settings,
        )

    @classmethod
    def supported_native_tools(cls) -> frozenset[type[AbstractNativeTool]]:
        # SHIM(chatgpt-codex): Live-probed against `chatgpt.com/backend-api/codex/responses`:
        # `web_search` works natively, whereas `code_interpreter` returns 400.
        # Remove when: `OpenAICodexModel.supported_native_tools()` matches endpoint support.
        return frozenset({WebSearchTool})


async def discover_models(provider: ChatGPTProvider | None = None) -> list[str]:
    """Discover models from the ChatGPT/Codex backend catalog, falling back to `DEFAULT_MODELS`."""
    from pydantic_ai_pax.models.codex import discover

    prov = provider or ChatGPTProvider()
    try:
        return await discover(prov)
    except Exception:
        return list(DEFAULT_MODELS)
