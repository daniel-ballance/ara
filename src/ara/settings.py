"""Typed configuration for Ara via `pydantic-settings`.

Reads environment variables (`ARA_*`) and `.env` automatically so provider
endpoints, OAuth client IDs, and default agent/model overrides stay typed,
documented, and easy to override without touching code.
"""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class XProviderSettings(BaseSettings):
    """Settings for the `x` provider (SpaceXSI / xAI "The X Subscription").

    Environment variables: `ARA_X_AUTH_URL`, `ARA_X_CLIENT_ID`,
    `ARA_X_BASE_URL`, `ARA_X_SCOPE`.
    """

    model_config = SettingsConfigDict(
        env_prefix="ARA_X_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    auth_url: str = "https://auth.x.ai"
    client_id: str = "b1a00492-073a-47ea-816f-4c329264a828"
    base_url: str = "https://api.x.ai/v1"
    scope: str = "openid profile email offline_access grok-cli:access api:access"


class ClaudeProviderSettings(BaseSettings):
    """Settings for the `claude` provider (Claude Agent SDK driving Claude Code).

    Environment variables: `ARA_CLAUDE_CLI_PATH`, `ARA_CLAUDE_EFFORT`.
    """

    model_config = SettingsConfigDict(
        env_prefix="ARA_CLAUDE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    cli_path: Path | None = None
    effort: str | None = None


class GoogleAIProviderSettings(BaseSettings):
    """Settings for the `google-ai` provider (Google Antigravity via ACP).

    Environment variables: `ARA_GOOGLE_AI_CLI_PATH`, `ARA_GOOGLE_AI_DISABLE_TELEMETRY`.
    """

    model_config = SettingsConfigDict(
        env_prefix="ARA_GOOGLE_AI_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    cli_path: Path | None = None
    disable_telemetry: bool = True


class AraSettings(BaseSettings):
    """Top-level Ara settings (`ARA_AGENT`, `ARA_MODEL`, `ARA_CONFIG_DIR`)."""

    model_config = SettingsConfigDict(
        env_prefix="ARA_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    agent: str = "ara"
    model: str | None = None
    config_dir: Path | None = None
    web_host: str | None = None
    refine_output: bool = False
    x: XProviderSettings = Field(default_factory=XProviderSettings)
    claude: ClaudeProviderSettings = Field(default_factory=ClaudeProviderSettings)
    google_ai: GoogleAIProviderSettings = Field(default_factory=GoogleAIProviderSettings)

    @property
    def resolved_config_dir(self) -> Path:
        """Per-user config/credential directory (`ARA_CONFIG_DIR` -> `$XDG_CONFIG_HOME/ara` -> `~/.config/ara`)."""
        if self.config_dir is not None:
            return self.config_dir.expanduser()
        xdg = os.getenv("XDG_CONFIG_HOME")
        base = Path(xdg) if xdg else Path.home() / ".config"
        return base / "ara"


def get_settings() -> AraSettings:
    """Load current `AraSettings` from the environment and `.env`."""
    return AraSettings()
