"""Pydantic AI `Model` for ChatGPT subscriptions (`chatgpt:<model>`)."""

from __future__ import annotations

import inspect
import re
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Literal, Self

import openai
from pydantic import BaseModel, Field
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.openai_codex import OpenAICodexModel
from pydantic_ai.native_tools import AbstractNativeTool, WebSearchTool
from pydantic_ai.profiles import ModelProfileSpec
from pydantic_ai.providers import Provider
from pydantic_ai.settings import ModelSettings
from pydantic_core import from_json

from ara.providers.chatgpt.provider import ChatGPTProvider

if TYPE_CHECKING:
    from openai import AsyncOpenAI, AsyncStream
    from openai.types import responses
    from pydantic_ai.models import ModelRequestParameters
    from pydantic_ai.models.openai import OpenAIResponsesModelSettings
    from pydantic_ai.models.openai._responses_streaming import OpenAIResponsesStreamedResponse

# SHIM(chatgpt-codex): `chatgpt.com/backend-api/codex/responses` emits raw ChatGPT
# Private Use Area (PUA) inline citation/entity tokens (`\ue200cite\ue202...\ue201`,
# `\ue200entity\ue202["type","Name",...]\ue201`, `\ue203...\ue204`) inside
# `response.output_text.delta` when native `web_search` runs, without rewriting them
# into markdown links or OpenAI `url_citation` annotations.
# Remove when: the Codex Responses backend strips PUA markers or `pydantic-ai`'s
# `OpenAICodexModel` normalizes them upstream.
_PUA_START = "\ue200"
_PUA_END = "\ue201"
_PUA_SEP = "\ue202"
_PUA_STRAY_RE = re.compile(r"[\ue200-\ue206]")
_PUA_SPAN_RE = re.compile(r"\ue200([^\ue200\ue201\n]*)\ue201")
_PUA_UNCLOSED_LINE_RE = re.compile(r"\ue200[^\ue200\ue201\n]*(?=\n|$)")
_MAX_PENDING_PUA_CHARS = 4096


def _resolve_pua_span(body: str) -> str:
    """Resolve one ChatGPT PUA span body (`cite`, `entity`, `filecite`, etc.) to plain text."""
    parts = body.split(_PUA_SEP)
    if parts and parts[0] == "entity" and len(parts) >= 2:
        try:
            parsed = from_json(parts[1])
        except ValueError:
            return ""
        if isinstance(parsed, list) and len(parsed) >= 2 and isinstance(parsed[1], str):
            return parsed[1]
    return ""


def strip_chatgpt_pua_markup(text: str) -> str:
    """Strip ChatGPT PUA citation/markup tokens while keeping human-readable entity labels."""
    if not text or not _PUA_STRAY_RE.search(text):
        return text
    cleaned = _PUA_SPAN_RE.sub(lambda match: _resolve_pua_span(match.group(1)), text)
    cleaned = _PUA_UNCLOSED_LINE_RE.sub("", cleaned)
    return _PUA_STRAY_RE.sub("", cleaned)


class _ChatGPTPuaStreamSanitizer:
    """Incremental sanitizer that buffers only while inside an open `\\ue200...\\ue201` tag."""

    def __init__(self) -> None:
        self._pending: str | None = None

    def feed(self, delta: str) -> str:
        if not delta:
            return ""
        if self._pending is None and not _PUA_STRAY_RE.search(delta):
            return delta

        out: list[str] = []
        pos = 0
        length = len(delta)
        while pos < length:
            if self._pending is not None:
                end_idx = delta.find(_PUA_END, pos)
                nl_idx = delta.find("\n", pos)
                if nl_idx != -1 and (end_idx == -1 or nl_idx < end_idx):
                    # Unclosed tag hit a newline: drop the malformed tag and keep the newline.
                    self._pending = None
                    out.append("\n")
                    pos = nl_idx + 1
                elif end_idx != -1:
                    span_body = self._pending + delta[pos:end_idx]
                    self._pending = None
                    resolved = _resolve_pua_span(span_body)
                    if resolved:
                        out.append(resolved)
                    pos = end_idx + 1
                else:
                    self._pending += delta[pos:]
                    if len(self._pending) > _MAX_PENDING_PUA_CHARS:
                        self._pending = None
                    pos = length
            else:
                start_idx = delta.find(_PUA_START, pos)
                if start_idx == -1:
                    out.append(_PUA_STRAY_RE.sub("", delta[pos:]))
                    pos = length
                else:
                    if start_idx > pos:
                        out.append(_PUA_STRAY_RE.sub("", delta[pos:start_idx]))
                    self._pending = ""
                    pos = start_idx + 1
        return "".join(out)

    def flush(self) -> None:
        self._pending = None


class _SanitizingResponseEventStream:
    """AsyncStream proxy that cleans ChatGPT PUA tokens from text delta/done events."""

    def __init__(self, inner: AsyncStream[responses.ResponseStreamEvent] | Any) -> None:
        self._inner = inner
        self._sanitizers: dict[tuple[str, int], _ChatGPTPuaStreamSanitizer] = {}

    async def close(self) -> None:
        close_fn = getattr(self._inner, "close", None)
        if callable(close_fn):
            result = close_fn()
            if inspect.isawaitable(result):
                await result

    async def __aenter__(self) -> Self:
        aenter = getattr(self._inner, "__aenter__", None)
        if callable(aenter):
            await aenter()
        return self

    async def __aexit__(self, *exc: object) -> None:
        aexit = getattr(self._inner, "__aexit__", None)
        if callable(aexit):
            await aexit(*exc)
            return
        await self.close()

    def __aiter__(self) -> AsyncIterator[responses.ResponseStreamEvent]:
        return self._iterate()

    async def _iterate(self) -> AsyncIterator[responses.ResponseStreamEvent]:
        from openai.types import responses as openai_responses

        async for chunk in self._inner:
            if isinstance(chunk, openai_responses.ResponseTextDeltaEvent):
                if chunk.delta:
                    key = (chunk.item_id, chunk.content_index)
                    sanitizer = self._sanitizers.get(key)
                    if sanitizer is None:
                        sanitizer = _ChatGPTPuaStreamSanitizer()
                        self._sanitizers[key] = sanitizer
                    cleaned = sanitizer.feed(chunk.delta)
                    if not cleaned:
                        continue
                    if cleaned != chunk.delta:
                        chunk = chunk.model_copy(update={"delta": cleaned})
            elif isinstance(chunk, openai_responses.ResponseTextDoneEvent):
                key = (chunk.item_id, chunk.content_index)
                if (sanitizer := self._sanitizers.pop(key, None)) is not None:
                    sanitizer.flush()
                if chunk.text:
                    cleaned_text = strip_chatgpt_pua_markup(chunk.text)
                    if cleaned_text != chunk.text:
                        chunk = chunk.model_copy(update={"text": cleaned_text})
            yield chunk

# Fallback model list when live catalog discovery is offline.
DEFAULT_MODELS: tuple[str, ...] = (
    "gpt-6.3-astra",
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

    def _process_response(
        self,
        response: responses.Response,
        model_settings: OpenAIResponsesModelSettings,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        model_response = super()._process_response(response, model_settings, model_request_parameters)
        if any(
            isinstance(part, TextPart) and _PUA_STRAY_RE.search(part.content)
            for part in model_response.parts
        ):
            model_response.parts = [
                replace(part, content=strip_chatgpt_pua_markup(part.content))
                if isinstance(part, TextPart) and _PUA_STRAY_RE.search(part.content)
                else part
                for part in model_response.parts
            ]
        return model_response

    async def _process_streamed_response(
        self,
        response: AsyncStream[responses.ResponseStreamEvent] | Any,
        model_settings: OpenAIResponsesModelSettings,
        model_request_parameters: ModelRequestParameters,
        **kwargs: Any,
    ) -> OpenAIResponsesStreamedResponse:
        return await super()._process_streamed_response(
            _SanitizingResponseEventStream(response),  # type: ignore[arg-type]
            model_settings,
            model_request_parameters,
            **kwargs,
        )


async def discover_models(
    provider: ChatGPTProvider | None = None,
    *,
    timeout: float = 15.0,
) -> list[str]:
    """Discover models from the ChatGPT/Codex backend catalog, falling back to `DEFAULT_MODELS`."""
    async with AsyncExitStack() as stack:
        prov = (
            provider
            if provider is not None
            else await stack.enter_async_context(ChatGPTProvider())
        )
        try:
            raw = await prov.client.with_options(max_retries=0, timeout=timeout).get(
                "/models",
                cast_to=bytes,
                # The catalog filters models by client version. Report the SDK making the request.
                options={"params": {"client_version": openai.__version__}},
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
