"""Pydantic AI `Model` for ChatGPT subscriptions (`chatgpt:<model>`)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field
from pydantic_ai.models.openai_codex import OpenAICodexModel
from pydantic_ai.native_tools import AbstractNativeTool, WebSearchTool
from pydantic_ai.profiles import ModelProfileSpec
from pydantic_ai.providers import Provider
from pydantic_ai.settings import ModelSettings

from ara.providers.chatgpt.provider import ChatGPTProvider

if TYPE_CHECKING:
    from openai import AsyncOpenAI

# Fallback model list when live catalog discovery is offline.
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


class _CatalogModelEntry(BaseModel):
    slug: str = ""
    display_name: str | None = None
    title: str | None = None
    visibility: str | None = None


class _CatalogResponse(BaseModel):
    models: list[_CatalogModelEntry] = Field(default_factory=list)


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


async def discover_models(
    provider: ChatGPTProvider | None = None,
    *,
    timeout: float = 15.0,
) -> list[str]:
    """Discover models from the ChatGPT/Codex backend catalog, falling back to `DEFAULT_MODELS`."""
    prov = provider or ChatGPTProvider()
    try:
        raw = await prov.client.with_options(max_retries=0, timeout=timeout).get(
            "/models",
            cast_to=bytes,
            options={"params": {"client_version": "0.1.0"}},
        )
        catalog = _CatalogResponse.model_validate_json(raw)
        pretty_map: dict[str, str] = {}
        slugs: list[str] = []
        for entry in catalog.models:
            if entry.slug and (entry.visibility is None or entry.visibility == "list"):
                slugs.append(entry.slug)
                label = entry.display_name or entry.title
                if label and label.strip():
                    pretty_map[entry.slug] = label.strip()
        if pretty_map:
            from ara.providers import register_model_display_names

            register_model_display_names("chatgpt", pretty_map)
        return slugs or list(DEFAULT_MODELS)
    except Exception:
        return list(DEFAULT_MODELS)
