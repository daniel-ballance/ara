"""Pydantic AI `Model` for SpaceXSI / xAI Grok models via The X Subscription.

Modeled on `pydantic_ai.models.openai_codex.OpenAICodexModel`:
- Subclasses `OpenAIResponsesModel` (matching `api.x.ai/v1/responses`).
- Sets `x-grok-conv-id` from `conversation_id` for xAI prompt-cache sticky routing.
- Keeps `model.system == 'x'` and `model.model_id == 'x:<model_name>'` so metrics
  never mix with metered `xai:` API usage.
"""

from __future__ import annotations

from functools import cached_property
from typing import TYPE_CHECKING, Literal, cast

from pydantic import BaseModel, Field, ValidationError

from pydantic_ai.exceptions import ModelAPIError, UserError
from pydantic_ai.messages import ModelRequest, ModelResponse
from pydantic_ai.models.openai import OpenAIResponsesModel, OpenAIResponsesModelSettings
from pydantic_ai.profiles import ModelProfileSpec, merge_profile
from pydantic_ai.profiles.openai import OpenAIModelProfile
from pydantic_ai.providers import Provider
from pydantic_ai.settings import ModelSettings

from ara.providers.x.provider import XProvider

if TYPE_CHECKING:
    from openai import AsyncOpenAI

# Flagship Grok slugs shown in `/model add` and saved after `/login x`.
DEFAULT_MODELS: tuple[str, ...] = (
    "grok-4.7",
    "grok-4.6",
    "grok-4.5",
    "grok-4.3",
    "grok-latest",
    "grok-build-latest",
)

_CONV_ID_HEADER = "x-grok-conv-id"


class XModel(OpenAIResponsesModel):
    """Grok model accessed through The X Subscription (`x:<model_name>`)."""

    def __init__(
        self,
        model_name: str,
        *,
        provider: Literal["x"] | Provider[AsyncOpenAI] = "x",
        profile: ModelProfileSpec | None = None,
        settings: ModelSettings | None = None,
    ) -> None:
        resolved_provider: Provider[AsyncOpenAI] = (
            XProvider() if provider == "x" else provider
        )
        super().__init__(
            model_name,
            provider=resolved_provider,
            profile=profile,
            settings=settings,
        )

    @cached_property
    def profile(self) -> OpenAIModelProfile:
        # Disable Responses WebSocket mode because per-conversation cache headers
        # (`x-grok-conv-id`) are sent per HTTP request, just like `OpenAICodexModel`.
        return cast(
            OpenAIModelProfile,
            merge_profile(
                super().profile,
                OpenAIModelProfile(openai_responses_supports_websocket=False),
            ),
        )

    @property
    def batch_max_requests(self) -> None:
        return None

    def _prepare_responses_settings(
        self,
        messages: list[ModelRequest | ModelResponse],
        model_settings: OpenAIResponsesModelSettings,
    ) -> OpenAIResponsesModelSettings:
        session_id = next(
            (m.conversation_id for m in reversed(messages) if m.conversation_id),
            None,
        )
        if session_id is None:
            return model_settings

        # Forward xAI's sticky prompt-cache header unless the caller supplied one.
        extra_headers = dict(model_settings.get("extra_headers", {}))
        if _CONV_ID_HEADER not in {k.lower() for k in extra_headers}:
            extra_headers[_CONV_ID_HEADER] = session_id
        model_settings["extra_headers"] = extra_headers
        return model_settings


class _ModelEntry(BaseModel):
    id: str = Field(min_length=1)


class _ModelsList(BaseModel):
    data: list[_ModelEntry] = []


async def discover_models(provider: XProvider) -> list[str]:
    """Query `GET /models` on the X subscription endpoint, falling back to `DEFAULT_MODELS`."""
    from openai import APIError

    client = provider.client.with_options(max_retries=0, timeout=20)
    try:
        body = await client.get("/models", cast_to=bytes)
        parsed = _ModelsList.model_validate_json(body)
    except (APIError, ModelAPIError, ValidationError) as exc:
        raise UserError(f"X model discovery failed: {exc}") from None
    names = list(dict.fromkeys(entry.id for entry in parsed.data))
    return names or list(DEFAULT_MODELS)
