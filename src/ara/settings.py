"""Typed configuration for Ara via `pydantic-settings`.

Precedence (highest to lowest):
  1. Explicit constructor kwargs (e.g. CLI overrides / tests)
  2. Environment variables (`ARA_*`, plus standard host env vars like `XDG_CONFIG_HOME`,
     `SSH_CONNECTION`, and `CODEX_HOME`)
  3. `.env` file in the working directory
  4. Project `./.ara.toml` overlaid on per-user `~/.config/ara/config.toml`
  5. Built-in typed defaults
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)


class _HostEnvSettings(BaseSettings):
    """Non-`ARA_` host environment variables read by Ara."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    ara_config_dir: Path | None = Field(default=None, validation_alias="ARA_CONFIG_DIR")
    xdg_config_home: Path | None = Field(default=None, validation_alias="XDG_CONFIG_HOME")
    ssh_connection: str | None = Field(default=None, validation_alias="SSH_CONNECTION")

    @property
    def resolved_config_dir(self) -> Path:
        """Per-user config/credential dir (`ARA_CONFIG_DIR` -> `$XDG_CONFIG_HOME/ara` -> `~/.config/ara`)."""
        if self.ara_config_dir is not None:
            return self.ara_config_dir.expanduser()
        base = self.xdg_config_home.expanduser() if self.xdg_config_home else Path.home() / ".config"
        return base / "ara"

    @property
    def ssh_server_ip(self) -> str | None:
        """Server IP extracted from `$SSH_CONNECTION` (`client_ip client_port server_ip server_port`)."""
        if not self.ssh_connection:
            return None
        parts = self.ssh_connection.split()
        return parts[2] if len(parts) >= 3 and parts[2] else None


def _toml_config_files() -> tuple[Path, Path]:
    """Return `(user_config, project_config)` TOML paths in ascending precedence order."""
    return (_HostEnvSettings().resolved_config_dir / "config.toml", Path(".ara.toml"))


class _AraBaseSettings(BaseSettings):
    """Shared `BaseSettings` with layered TOML config (`~/.config/ara/config.toml` + `.ara.toml`)."""

    _toml_section: ClassVar[str | None] = None
    _nested_sections: ClassVar[tuple[str, ...]] = ()

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        nested = cls._nested_sections
        section = cls._toml_section

        class _LayeredTomlSource(TomlConfigSettingsSource):
            def __call__(self) -> dict[str, Any]:
                data = super().__call__()
                if section is not None:
                    scoped = data.get(section)
                    return dict(scoped) if isinstance(scoped, dict) else {}
                # Sub-settings models read their own `[section]` so their own
                # `env_settings` / `.env` still take precedence over TOML values.
                for key in nested:
                    data.pop(key, None)
                return data

        toml_source = _LayeredTomlSource(
            settings_cls,
            toml_file=_toml_config_files(),
            deep_merge=True,
        )
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            toml_source,
            file_secret_settings,
        )


class ChatGPTProviderSettings(_AraBaseSettings):
    """Settings for the `chatgpt` provider (OpenAI ChatGPT subscription / Codex backend).

    Environment variables: `ARA_CHATGPT_CODEX_HOME` (or `CODEX_HOME`).
    TOML section: `[chatgpt]`.
    """

    _toml_section: ClassVar[str | None] = "chatgpt"

    model_config = SettingsConfigDict(
        env_prefix="ARA_CHATGPT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    codex_home: Path | None = Field(
        default=None,
        validation_alias=AliasChoices("ARA_CHATGPT_CODEX_HOME", "CODEX_HOME", "codex_home"),
    )

    @property
    def resolved_codex_home(self) -> Path:
        """Resolved Codex CLI home directory (`$ARA_CHATGPT_CODEX_HOME` -> `$CODEX_HOME` -> `~/.codex`)."""
        return self.codex_home.expanduser() if self.codex_home else Path.home() / ".codex"


class XProviderSettings(_AraBaseSettings):
    """Settings for the `x` provider (SpaceXSI / xAI "The X Subscription").

    Environment variables: `ARA_X_AUTH_URL`, `ARA_X_CLIENT_ID`,
    `ARA_X_BASE_URL`, `ARA_X_SCOPE`.
    TOML section: `[x]`.
    """

    _toml_section: ClassVar[str | None] = "x"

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

    @field_validator("auth_url", "base_url")
    @classmethod
    def _strip_trailing_slash(cls, value: str) -> str:
        return value.strip().rstrip("/")


class ClaudeProviderSettings(_AraBaseSettings):
    """Settings for the `claude` provider (Claude Agent SDK driving Claude Code).

    Environment variables: `ARA_CLAUDE_CLI_PATH`, `ARA_CLAUDE_EFFORT`.
    TOML section: `[claude]`.
    """

    _toml_section: ClassVar[str | None] = "claude"

    model_config = SettingsConfigDict(
        env_prefix="ARA_CLAUDE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    cli_path: Path | None = None
    effort: str | None = None


class GoogleAIProviderSettings(_AraBaseSettings):
    """Settings for the `google-ai` provider (Google Antigravity via ACP).

    Environment variables: `ARA_GOOGLE_AI_CLI_PATH`, `ARA_GOOGLE_AI_DISABLE_TELEMETRY`.
    TOML section: `[google_ai]`.
    """

    _toml_section: ClassVar[str | None] = "google_ai"

    model_config = SettingsConfigDict(
        env_prefix="ARA_GOOGLE_AI_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    cli_path: Path | None = None
    disable_telemetry: bool = True


class AraSettings(_AraBaseSettings):
    """Top-level Ara settings (`ARA_AGENT`, `ARA_MODEL`, `ARA_CONFIG_DIR`, `ARA_WEB_HOST`, `ARA_PAX_PLUGINS`)."""

    _nested_sections: ClassVar[tuple[str, ...]] = ("chatgpt", "x", "claude", "google_ai")

    model_config = SettingsConfigDict(
        env_prefix="ARA_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    agent: str = "ara"
    model: str | None = None
    config_dir: Path | None = None
    web_host: str | None = None
    pax_plugins: list[str | dict[str, Any]] | None = None
    xdg_config_home: Path | None = Field(default=None, validation_alias="XDG_CONFIG_HOME")
    ssh_connection: str | None = Field(default=None, validation_alias="SSH_CONNECTION")
    chatgpt: ChatGPTProviderSettings = Field(default_factory=ChatGPTProviderSettings)
    x: XProviderSettings = Field(default_factory=XProviderSettings)
    claude: ClaudeProviderSettings = Field(default_factory=ClaudeProviderSettings)
    google_ai: GoogleAIProviderSettings = Field(default_factory=GoogleAIProviderSettings)

    @property
    def resolved_config_dir(self) -> Path:
        """Per-user config/credential directory (`ARA_CONFIG_DIR` -> `$XDG_CONFIG_HOME/ara` -> `~/.config/ara`)."""
        if self.config_dir is not None:
            return self.config_dir.expanduser()
        base = self.xdg_config_home.expanduser() if self.xdg_config_home else Path.home() / ".config"
        return base / "ara"

    @property
    def ssh_server_ip(self) -> str | None:
        """Server IP extracted from `$SSH_CONNECTION`, if running inside an SSH session."""
        if not self.ssh_connection:
            return None
        parts = self.ssh_connection.split()
        return parts[2] if len(parts) >= 3 and parts[2] else None


def load_dotenv_into_environ() -> Path | None:
    """Load the nearest `.env` file into `os.environ` for Pax and API-key provider SDKs."""
    from dotenv import find_dotenv, load_dotenv

    dotenv_path = find_dotenv(usecwd=True)
    if dotenv_path and Path(dotenv_path).is_file():
        load_dotenv(dotenv_path)
        return Path(dotenv_path)
    return None


def get_settings() -> AraSettings:
    """Load current `AraSettings` from env, `.env`, and layered TOML config."""
    return AraSettings()
