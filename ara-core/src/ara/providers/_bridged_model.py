"""Shared `Model` base class for queue-suspended FastMCP-bridged agentic providers."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from types import TracebackType
from typing import Any

from pydantic_ai.exceptions import UserError
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters, StreamedResponse, check_allow_model_requests
from pydantic_ai.native_tools import AbstractNativeTool
from pydantic_ai.profiles import ModelProfileSpec
from pydantic_ai.providers import Provider
from pydantic_ai.settings import ModelSettings
from pydantic_ai.tools import RunContext

from ara.providers._common import extract_instructions


class BridgedAgentModel(Model):
    """Base `pydantic_ai.models.Model` for providers backed by a stateful bridged session.

    Subclasses (`ClaudeModel`, `GoogleAIModel`) set `self._session` and implement
    `_build_streamed_response(model_request_parameters)`; this base class owns
    property forwarding, request serialization / suspended-tool run ownership,
    `__aexit__`, `request()`, and `request_stream()` lifecycle (including
    resetting the session when a stream aborts mid-step).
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
        self._step_lock = asyncio.Lock()
        self._prompt_owner: asyncio.Task[Any] | None = None
        self._prompt_run_id: str | None = None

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

    def unsupported_native_tool_settings(self, native_tool: AbstractNativeTool) -> frozenset[str]:
        """Agentic CLI harnesses cannot enforce Pydantic AI native-tool restricting settings."""
        return native_tool.restricting_settings

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None = None,
        exc_val: BaseException | None = None,
        exc_tb: TracebackType | None = None,
    ) -> bool | None:
        del exc_type, exc_val, exc_tb
        async with self._step_lock:
            try:
                await self._session.reset()
            finally:
                self._prompt_owner = None
                self._prompt_run_id = None
        return None

    def _build_streamed_response(
        self, model_request_parameters: ModelRequestParameters
    ) -> StreamedResponse:
        raise NotImplementedError

    def _stamp_response_metadata(self, response: StreamedResponse) -> None:
        if isinstance(self._provider, Provider):
            response.canonical_system = self._canonical_system_stamp
            response.pricing_provider = self._pricing_provider_stamp
        else:
            response.canonical_system = getattr(self._provider, "canonical_system", None)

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
    ) -> AsyncGenerator[StreamedResponse]:
        check_allow_model_requests()
        owner = asyncio.current_task()
        run_id = run_context.run_id if run_context is not None else (messages[-1].run_id if messages else None)
        async with self._step_lock:
            # A stream can yield a tool call while the bridged subprocess is still
            # waiting for its tool return; reject competing runs until it settles.
            previous = self._prompt_owner
            same_run = run_id is not None and run_id == self._prompt_run_id
            if (
                self._session.prompt_pending
                and previous is not None
                and previous is not owner
                and not previous.done()
                and not same_run
            ):
                raise UserError(f"Provider `{self._provider.name}` is waiting for tools from another run.")
            model_settings, model_request_parameters = self.prepare_request(
                model_settings, model_request_parameters
            )
            # prepare_request moves supported thinking settings onto the resolved parameters.
            if model_request_parameters.thinking is not None:
                model_settings = {**(model_settings or {}), "thinking": model_request_parameters.thinking}
            instructions = extract_instructions(
                messages, self._get_instruction_parts(messages, model_request_parameters)
            )
            try:
                await self._session.start_or_resume_step(
                    messages=messages,
                    instructions=instructions,
                    model_settings=model_settings,
                    model_request_parameters=model_request_parameters,
                )
                response = self._build_streamed_response(model_request_parameters)
                self._stamp_response_metadata(response)
                completed = False
                try:
                    yield response
                    completed = getattr(response, "_step_complete", False) and not response.cancelled
                finally:
                    if not completed:
                        await self._session.reset()
            finally:
                pending = self._session.prompt_pending
                self._prompt_owner = owner if pending else None
                self._prompt_run_id = run_id if pending else None
