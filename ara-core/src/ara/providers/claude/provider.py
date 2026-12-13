"""Pydantic AI `Provider` for Anthropic Claude subscriptions via Claude Agent SDK.

Uses `name == 'claude'` so OpenTelemetry / reporting metrics stay completely
separate from metered `anthropic:` API traffic, while keeping
`canonical_system == 'anthropic'` and `anthropic_model_profile` for model
capabilities (thinking, context window, tool schemas).
"""

from __future__ import annotations

from pathlib import Path

from pydantic_ai.profiles import ModelProfile, merge_profile
from pydantic_ai.profiles.anthropic import anthropic_model_profile
from pydantic_ai.providers import Provider

from ara.providers import lookup_context_window
from ara.providers.claude.auth import (
    PROVIDER_NAME,
    ClaudeBinaryInfo,
    resolve_claude_binary,
)
from ara.settings import ClaudeProviderSettings


class ClaudeProvider(Provider[None]):
    """Provider wrapping an authenticated Claude Code CLI via `claude-agent-sdk`."""

    @property
    def name(self) -> str:
        # Distinct from `anthropic` so telemetry/metrics never mix subscription and API runs.
        return PROVIDER_NAME

    @property
    def canonical_system(self) -> str:
        return "anthropic"

    @property
    def base_url(self) -> str:
        return "claude-code://local"

    @property
    def client(self) -> None:
        return None

    @staticmethod
    def model_profile(model_name: str) -> ModelProfile | None:
        base = anthropic_model_profile(model_name)
        override = ModelProfile(
            # Claude Code has no stateless `/compact` returning a portable CompactionPart;
            # let `NativeCompaction` fall through cleanly to `FallbackCompaction`.
            supports_compaction_on_demand=False,
            # Bridged MCP sessions do not expose raw Messages API `output_config.format`
            # or native tool-return schemas; route structured outputs via bridged output
            # tools / prompted output and inject return schemas into tool descriptions.
            supports_json_schema_output=False,
            supports_json_object_output=False,
            supports_tool_return_schema=False,
            tool_deferral_mode=None,
        )
        window = lookup_context_window("anthropic", model_name)
        if window is not None:
            override["context_window"] = window
        return merge_profile(base, override)

    def __init__(
        self,
        *,
        cli_path: str | Path | None = None,
        effort: str | None = None,
    ) -> None:
        settings = ClaudeProviderSettings()
        self._cli_path = cli_path
        self._effort = effort if effort is not None else settings.effort
        self._binary: ClaudeBinaryInfo | None = None

    @property
    def binary(self) -> ClaudeBinaryInfo:
        """Lazily resolve the Claude Code binary (system install first, SDK bundled fallback)."""
        if self._binary is None:
            self._binary = resolve_claude_binary(self._cli_path)
        return self._binary

    @property
    def effort(self) -> str | None:
        return self._effort
