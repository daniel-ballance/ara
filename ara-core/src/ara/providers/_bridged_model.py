"""Shared `Model` base class for queue-suspended FastMCP-bridged agentic providers."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters, StreamedResponse
from pydantic_ai.profiles import ModelProfileSpec
from pydantic_ai.settings import ModelSettings
from pydantic_ai.tools import RunContext


class BridgedAgentModel(Model):
    """Base `pydantic_ai.models.Model` for providers backed by a stateful bridged session.

    Subclasses (`ClaudeModel`, `GoogleAIModel`) set `self._session` and implement
    `_build_streamed_response(model_request_parameters)`; this base class owns the
    shared property forwarding, `__aexit__`, `request()`, and `request_stream()`
    lifecycle (including resetting the session when a stream aborts mid-step).
    """

    _model_name: str
    _provider: Any
    _session: Any

    def __init__(
        self,
        model_name: str,
        *,
        provider: Any,
        session: Any,
        profile: ModelProfileSpec | None = None,
        settings: ModelSettings | None = None,
    ) -> None:
        self._model_name = model_name
        self._provider = provider
        super().__init__(
            settings=settings,
            profile=profile or self._provider.model_profile(model_name),
        )
        self._session = session

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def system(self) -> str:
        # Distinct from API-key provider names so telemetry separates subscription usage.
        return self._provider.name

    @property
    def base_url(self) -> str | None:
        return self._provider.base_url

    async def __aexit__(self, *_: object) -> None:
        await self._session.reset()

    def _build_streamed_response(
        self, model_request_parameters: ModelRequestParameters
    ) -> StreamedResponse:
        raise NotImplementedError

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        async with self.request_stream(
            messages, model_settings, model_request_parameters
        ) as stream:
            async for _ in stream:
                pass
            return stream.get()

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: RunContext[Any] | None = None,
    ) -> AsyncIterator[StreamedResponse]:
        model_settings, model_request_parameters = self.prepare_request(
            model_settings, model_request_parameters
        )
        # prepare_request moves supported thinking settings onto the resolved parameters.
        if model_request_parameters.thinking is not None:
            model_settings = {**(model_settings or {}), "thinking": model_request_parameters.thinking}
        await self._session.start_or_resume_step(
            messages=messages,
            model_settings=model_settings,
            model_request_parameters=model_request_parameters,
        )
        response = self._build_streamed_response(model_request_parameters)
        response.canonical_system = self._provider.canonical_system
        completed = False
        try:
            yield response
            completed = getattr(response, "_step_complete", False)
        finally:
            if not completed:
                await self._session.reset()
