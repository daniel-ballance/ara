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
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.openai import OpenAIResponsesModel, OpenAIResponsesModelSettings
from pydantic_ai.native_tools import (
    AbstractNativeTool,
    CodeExecutionTool,
    WebSearchTool,
    XSearchTool,
)
from pydantic_ai.profiles import ModelProfileSpec, merge_profile
from pydantic_ai.profiles.openai import OpenAIModelProfile
from pydantic_ai.providers import Provider
from pydantic_ai.settings import ModelSettings

from ara.providers.x.provider import XProvider

if TYPE_CHECKING:
    from openai import AsyncOpenAI
    from openai.types import responses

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
        # SHIM(xai-api): Disable Responses WebSocket mode so per-request
        # `x-grok-conv-id` cache-routing headers can be sent over HTTP.
        # Remove when: xAI supports sticky conversation routing over WebSockets.
        return cast(
            OpenAIModelProfile,
            merge_profile(
                super().profile,
                OpenAIModelProfile(openai_responses_supports_websocket=False),
            ),
        )

    @classmethod
    def supported_native_tools(cls) -> frozenset[type[AbstractNativeTool]]:
        # Live-probed against `api.x.ai/v1/responses`: `web_search`, `x_search`,
        # and `code_interpreter` all execute natively (alongside `/responses/compact`).
        return frozenset({WebSearchTool, XSearchTool, CodeExecutionTool})

    def _get_native_tools(
        self, model_request_parameters: ModelRequestParameters
    ) -> list[responses.ToolParam]:
        # SHIM(xai-api): Override OpenAIResponsesModel native-tool serialization
        # because `api.x.ai/v1/responses` returns HTTP 400 on OpenAI's
        # `search_context_size` (`web_search`) and `container` (`code_interpreter`).
        # Remove when: xAI ignores OpenAI-only fields or Pydantic AI handles xAI Responses natively.
        tools: list[responses.ToolParam] = []
        for tool in model_request_parameters.native_tools:
            if isinstance(tool, WebSearchTool):
                # xAI's `/v1/responses` accepts `{"type": "web_search"}` (plus optional
                # `filters.allowed_domains` / `user_location`), but rejects OpenAI's
                # `search_context_size` field with 400.
                w_param: dict[str, object] = {"type": "web_search"}
                if tool.allowed_domains:
                    w_param["filters"] = {"allowed_domains": list(tool.allowed_domains)}
                if tool.user_location:
                    w_param["user_location"] = {"type": "approximate", **tool.user_location}
                tools.append(cast("responses.ToolParam", w_param))
            elif isinstance(tool, XSearchTool):
                x_param: dict[str, object] = {"type": "x_search"}
                if getattr(tool, "allowed_x_handles", None):
                    x_param["allowed_x_handles"] = list(tool.allowed_x_handles)  # type: ignore[arg-type]
                if getattr(tool, "excluded_x_handles", None):
                    x_param["excluded_x_handles"] = list(tool.excluded_x_handles)  # type: ignore[arg-type]
                if getattr(tool, "from_date", None):
                    x_param["from_date"] = str(tool.from_date)
                if getattr(tool, "to_date", None):
                    x_param["to_date"] = str(tool.to_date)
                tools.append(cast("responses.ToolParam", x_param))
            elif isinstance(tool, CodeExecutionTool):
                # xAI accepts bare `{"type": "code_interpreter"}` (no OpenAI `container` field).
                tools.append(cast("responses.ToolParam", {"type": "code_interpreter"}))
            else:
                raise UserError(
                    f"`{tool.__class__.__name__}` is not supported by `XModel`."
                )
        return tools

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
