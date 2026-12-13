"""Pydantic AI `Provider` for Google Antigravity via Agent Client Protocol (ACP).

Uses `name == 'google-ai'` so OpenTelemetry / reporting metrics stay completely
separate from metered `google:` API traffic, while keeping
`canonical_system == 'google'` and `google_model_profile` + `genai-prices`
context windows.
"""

from __future__ import annotations

from pathlib import Path

from pydantic_ai.profiles import ModelProfile, merge_profile
from pydantic_ai.profiles.google import google_model_profile
from pydantic_ai.providers import Provider

from ara.providers import lookup_context_window
from ara.providers.google_ai.auth import (
    PROVIDER_NAME,
    AntigravityBinaryInfo,
    resolve_antigravity_binary,
)
from ara.settings import GoogleAIProviderSettings


class GoogleAIProvider(Provider[None]):
    """Provider driving Google Antigravity (`agy acp`) over Agent Client Protocol."""

    @property
    def name(self) -> str:
        # Distinct from `google` so telemetry/metrics never mix subscription and API runs.
        return PROVIDER_NAME

    @property
    def canonical_system(self) -> str:
        return "google"

    @property
    def base_url(self) -> str:
        return "acp://antigravity"

    @property
    def client(self) -> None:
        return None

    @staticmethod
    def model_profile(model_name: str) -> ModelProfile | None:
        base = google_model_profile(model_name)
        override = ModelProfile(
            # `agy acp` does not advertise an ACP compaction endpoint;
            # let `NativeCompaction` fall through cleanly to `FallbackCompaction`.
            supports_compaction_on_demand=False,
            # Bridged MCP sessions do not expose Gemini native JSON-schema output
            # or `FunctionDeclaration.response` return schemas; route structured
            # outputs via bridged output tools / prompted output and let
            # `IncludeToolReturnSchemas` inject return schemas into descriptions.
            supports_json_schema_output=False,
            supports_json_object_output=False,
            supports_tool_return_schema=False,
        )
        window = lookup_context_window("google", model_name)
        if window is not None:
            override["context_window"] = window
        return merge_profile(base, override)

    def __init__(
        self,
        *,
        cli_path: str | Path | None = None,
        disable_telemetry: bool | None = None,
    ) -> None:
        settings = GoogleAIProviderSettings()
        self._cli_path = cli_path
        self._disable_telemetry = (
            settings.disable_telemetry if disable_telemetry is None else disable_telemetry
        )
        self._binary: AntigravityBinaryInfo | None = None

    @property
    def binary(self) -> AntigravityBinaryInfo:
        if self._binary is None:
            self._binary = resolve_antigravity_binary(self._cli_path)
        return self._binary

    @property
    def disable_telemetry(self) -> bool:
        return self._disable_telemetry
