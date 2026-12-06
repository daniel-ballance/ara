"""Typed configuration for Ara via `pydantic-settings`.

Precedence (highest to lowest):
  1. Explicit constructor kwargs (e.g. CLI overrides / tests)
  2. Environment variables (`ARA_*`, plus standard host env vars like `XDG_CONFIG_HOME`
     and `CODEX_HOME`)
  3. `.env` file in the working directory
  4. Project `./.ara.toml` overlaid on per-user `~/.config/ara/config.toml`
  5. Built-in typed defaults
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, ClassVar, Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_core import from_json
from pydantic_settings import (
    BaseSettings,
    NoDecode,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)


class _HostEnvSettings(BaseSettings):
    """Non-`ARA_` host environment variables read by Ara (never reads workspace `.env`)."""

    model_config = SettingsConfigDict(
        extra="ignore",
    )

    ara_config_dir: Path | None = Field(default=None, validation_alias="ARA_CONFIG_DIR")
    xdg_config_home: Path | None = Field(default=None, validation_alias="XDG_CONFIG_HOME")

    @property
    def resolved_config_dir(self) -> Path:
        """Per-user config/credential dir (`ARA_CONFIG_DIR` -> `$XDG_CONFIG_HOME/ara` -> `~/.config/ara`)."""
        if self.ara_config_dir is not None:
            return self.ara_config_dir.expanduser()
        base = self.xdg_config_home.expanduser() if self.xdg_config_home else Path.home() / ".config"
        return base / "ara"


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


class ServerSettings(_AraBaseSettings):
    """Settings for the `ara serve` AG-UI 1.0 HTTP SSE server.

    Environment variables: `ARA_SERVER_HOST`, `ARA_SERVER_PORT`,
    `ARA_SERVER_TOKEN`, `ARA_SERVER_CORS_ORIGINS`.
    TOML section: `[server]`.
    """

    _toml_section: ClassVar[str | None] = "server"

    model_config = SettingsConfigDict(
        env_prefix="ARA_SERVER_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    worker_idle_timeout_seconds: int = Field(default=1800, ge=0)
    worker_idle_check_interval_seconds: float = Field(default=60.0, gt=0)
    host: str = "127.0.0.1"
    port: int = 8000
    token: SecretStr | None = None
    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)
    web_dir: Path | None = None

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _coerce_cors_origins(cls, value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                try:
                    parsed = from_json(stripped)
                    if isinstance(parsed, list):
                        return [str(part).strip() for part in parsed if str(part).strip()]
                except Exception:
                    pass
            return [part.strip() for part in stripped.split(",") if part.strip()]
        return value


class TuiSettings(_AraBaseSettings):
    """Settings for Ara's Textual AG-UI TUI (`ara tui`).

    Environment variables: `ARA_TUI_THEME`, `ARA_TUI_EXPAND_TOOLS`,
    `ARA_TUI_SHOW_THINKING`, `ARA_TUI_PERMISSION_MODE`, `ARA_TUI_URL`,
    `ARA_TUI_LAYOUT`, `ARA_TUI_TOKEN` (falls back to `ARA_SERVER_TOKEN`),
    `ARA_TUI_KEYMAP` (JSON object).
    TOML section: `[tui]`; keybinding overrides in `[tui.keymap]`, mapping stable action IDs
    to keys (`"canvas.toggle" = "f5"`), lists (`["ctrl+g", "ctrl+x c"]`), or `[]` to unbind.
    Validated by the TUI keymap builder (`ara.tui.keymap`), which keeps the last valid keymap.
    """

    _toml_section: ClassVar[str | None] = "tui"

    model_config = SettingsConfigDict(
        env_prefix="ARA_TUI_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    layout: Literal["auto", "chat-first", "canvas-first"] = "auto"
    theme: str = "ara"
    expand_tools: bool = False
    show_thinking: bool = False
    permission_mode: Literal["full", "auto", "read-only"] = "auto"
    url: str | None = None
    token: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("ARA_TUI_TOKEN", "ARA_SERVER_TOKEN"),
    )
    keymap: dict[str, str | list[str]] = Field(default_factory=dict)


class TelemetrySettings(_AraBaseSettings):
    """Unified logging and OpenTelemetry (+ GenAI semconv) settings.

    Environment variables: `ARA_OTEL_ENABLED`,
    `ARA_OTEL_ENDPOINT` / `OTEL_EXPORTER_OTLP_ENDPOINT` / `LMNR_BASE_URL`,
    `ARA_OTEL_API_KEY` / `LMNR_PROJECT_API_KEY`,
    `ARA_OTEL_VIEWER_URL`, `ARA_OTEL_HEADERS` / `OTEL_EXPORTER_OTLP_HEADERS`,
    `ARA_OTEL_SERVICE_NAME` / `OTEL_SERVICE_NAME`, `ARA_OTEL_PROJECT_NAME`,
    `ARA_OTEL_GENAI_VERSION`, `ARA_OTEL_INCLUDE_CONTENT`, `ARA_OTEL_INCLUDE_BINARY_CONTENT`,
    `ARA_OTEL_EXPORT_LOGS`, `ARA_OTEL_EXPORT_METRICS`, `ARA_OTEL_PERF_LOCAL`,
    `ARA_OTEL_LOOP_LAG_INTERVAL_MS`, `ARA_OTEL_CLIENT_PERF`, `ARA_LOG_LEVEL`, `ARA_LOG_FILE`.
    TOML section: `[telemetry]`.
    """

    _toml_section: ClassVar[str | None] = "telemetry"
    CLOUD_ENDPOINT: ClassVar[str] = "https://api.lmnr.ai"
    LOCAL_ENDPOINT: ClassVar[str] = "http://127.0.0.1:8001"

    model_config = SettingsConfigDict(
        env_prefix="ARA_OTEL_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    enabled: bool | None = None
    endpoint: str | None = Field(
        default=None,
        validation_alias=AliasChoices("ARA_OTEL_ENDPOINT", "OTEL_EXPORTER_OTLP_ENDPOINT", "LMNR_BASE_URL", "endpoint"),
    )
    api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("ARA_OTEL_API_KEY", "LMNR_PROJECT_API_KEY", "api_key"),
    )
    viewer_url: str | None = None
    headers: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("ARA_OTEL_HEADERS", "OTEL_EXPORTER_OTLP_HEADERS", "headers"),
    )
    service_name: str | None = Field(
        default=None,
        validation_alias=AliasChoices("ARA_OTEL_SERVICE_NAME", "OTEL_SERVICE_NAME", "service_name"),
    )
    project_name: str = Field(
        default="ara",
        validation_alias=AliasChoices("ARA_OTEL_PROJECT_NAME", "project_name"),
    )
    genai_version: Literal[5, 6] = 6
    include_content: bool = False
    include_binary_content: bool = False
    export_logs: bool = False
    export_metrics: bool = False
    perf_local: bool = False
    client_perf: bool = False
    loop_lag_interval_ms: int = Field(default=100, ge=10, le=10_000)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(
        default="INFO",
        validation_alias=AliasChoices("ARA_LOG_LEVEL", "ARA_OTEL_LOG_LEVEL", "log_level"),
    )
    log_file: Path | None = Field(
        default=None,
        validation_alias=AliasChoices("ARA_LOG_FILE", "ARA_OTEL_LOG_FILE", "log_file"),
    )

    def worker_env(self, *, log_file: Path) -> dict[str, str]:
        """Project the hub's effective telemetry settings into a worker process."""
        enabled = self.resolved_enabled
        return {
            "ARA_OTEL_ENABLED": str(enabled).lower(),
            "ARA_OTEL_ENDPOINT": self.resolved_endpoint,
            "ARA_OTEL_API_KEY": self.api_key.get_secret_value() if enabled and self.api_key else "",
            "ARA_OTEL_VIEWER_URL": self.viewer_url or "",
            "ARA_OTEL_HEADERS": self.headers.get_secret_value() if enabled and self.headers else "",
            "ARA_OTEL_SERVICE_NAME": self.service_name or "",
            "ARA_OTEL_PROJECT_NAME": self.project_name,
            "ARA_OTEL_GENAI_VERSION": str(self.genai_version),
            "ARA_OTEL_INCLUDE_CONTENT": str(self.include_content).lower(),
            "ARA_OTEL_INCLUDE_BINARY_CONTENT": str(self.include_binary_content).lower(),
            "ARA_OTEL_EXPORT_LOGS": str(self.export_logs).lower(),
            "ARA_OTEL_EXPORT_METRICS": str(self.export_metrics).lower(),
            "ARA_OTEL_PERF_LOCAL": str(self.perf_local).lower(),
            "ARA_OTEL_CLIENT_PERF": str(self.client_perf).lower(),
            "ARA_OTEL_LOOP_LAG_INTERVAL_MS": str(self.loop_lag_interval_ms),
            "ARA_LOG_LEVEL": self.log_level,
            "ARA_LOG_FILE": str(log_file),
        }

    @field_validator("genai_version", mode="before")
    @classmethod
    def _coerce_genai_version(cls, value: Any) -> Any:
        if isinstance(value, str) and value.strip().isdigit():
            return int(value.strip())
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @property
    def resolved_enabled(self) -> bool:
        """Auto-enable when an endpoint or API key is configured unless explicitly disabled."""
        if self.enabled is not None:
            return self.enabled
        return bool((self.endpoint or "").strip() or self.api_key)

    @property
    def resolved_endpoint(self) -> str:
        """Use Laminar Cloud for key-only configuration and the local API otherwise."""
        return (self.endpoint or "").strip().rstrip("/") or (
            self.CLOUD_ENDPOINT if self.api_key else self.LOCAL_ENDPOINT
        )

    @property
    def resolved_api_base_url(self) -> str:
        """Base URL for an API sharing the OTLP endpoint's origin and path prefix."""
        return self.resolved_endpoint.removesuffix("/v1/traces")

    @staticmethod
    def parse_headers(raw: str | SecretStr | None) -> dict[str, str] | None:
        """Parse comma-separated OTLP `key=value` header pairs."""
        from urllib.parse import unquote

        value = raw.get_secret_value() if isinstance(raw, SecretStr) else raw
        headers: dict[str, str] = {}
        for part in (value or "").split(","):
            key, sep, text = part.partition("=")
            name = unquote(key.strip())
            if sep and name:
                headers[name] = unquote(text.strip())
        return headers or None

    @property
    def resolved_headers(self) -> dict[str, str] | None:
        """Use bearer authentication when the explicit OTLP headers omit Authorization."""
        headers = self.parse_headers(self.headers) or {}
        if self.api_key and all(name.lower() != "authorization" for name in headers):
            headers["Authorization"] = f"Bearer {self.api_key.get_secret_value()}"
        return headers or None

    @property
    def resolved_traces_endpoint(self) -> str:
        base = self.resolved_endpoint
        return base if base.endswith("/v1/traces") else f"{base}/v1/traces"

    @property
    def resolved_logs_endpoint(self) -> str:
        base = self.resolved_api_base_url
        return base if base.endswith("/v1/logs") else f"{base}/v1/logs"

    @property
    def resolved_metrics_endpoint(self) -> str:
        base = self.resolved_api_base_url
        return base if base.endswith("/v1/metrics") else f"{base}/v1/metrics"

    @property
    def resolved_viewer_url(self) -> str | None:
        """Safe UI viewer URL (stripped of credentials/path when inferred from `endpoint`)."""
        if self.viewer_url:
            return self.viewer_url.strip().rstrip("/")
        if not self.resolved_enabled:
            return None
        from urllib.parse import urlsplit

        parts = urlsplit(self.resolved_endpoint)
        if not parts.scheme or not parts.hostname:
            return None
        if parts.scheme == "https" and parts.hostname == "api.lmnr.ai" and parts.port in (None, 443):
            return "https://laminar.sh"
        host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
        port = f":{parts.port}" if parts.port else ""
        return f"{parts.scheme}://{host}{port}"


class WebSettings(_AraBaseSettings):
    """Settings for Ara Web (`ara-web`), including Canvas-first app mode.

    Environment variables: `ARA_WEB_LAYOUT`, `ARA_WEB_DEFAULT_CANVAS`,
    `ARA_WEB_FOLLOW_AGENT`, `ARA_WEB_COPILOT_DOCK`.
    TOML section: `[web]`.
    """

    _toml_section: ClassVar[str | None] = "web"

    model_config = SettingsConfigDict(
        env_prefix="ARA_WEB_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    layout: Literal["chat-first", "canvas-first"] = "chat-first"
    default_canvas: str | None = None
    follow_agent: bool = True
    copilot_dock: Literal["right", "collapsed"] = "right"


class AraSettings(_AraBaseSettings):
    """Top-level Ara settings (`ARA_AGENT`, `ARA_MODEL`, `ARA_CONFIG_DIR`)."""

    _nested_sections: ClassVar[tuple[str, ...]] = (
        "chatgpt",
        "x",
        "claude",
        "google_ai",
        "server",
        "tui",
        "web",
        "telemetry",
        "plugins",
    )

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
    no_overlay: bool = False
    trust_project_mcp: bool = False
    xdg_config_home: Path | None = Field(default=None, validation_alias="XDG_CONFIG_HOME")
    chatgpt: ChatGPTProviderSettings = Field(default_factory=ChatGPTProviderSettings)
    x: XProviderSettings = Field(default_factory=XProviderSettings)
    claude: ClaudeProviderSettings = Field(default_factory=ClaudeProviderSettings)
    google_ai: GoogleAIProviderSettings = Field(default_factory=GoogleAIProviderSettings)
    server: ServerSettings = Field(default_factory=ServerSettings)
    tui: TuiSettings = Field(default_factory=TuiSettings)
    web: WebSettings = Field(default_factory=WebSettings)
    telemetry: TelemetrySettings = Field(default_factory=TelemetrySettings)

    @property
    def resolved_config_dir(self) -> Path:
        """Per-user config/credential directory (`ARA_CONFIG_DIR` -> `$XDG_CONFIG_HOME/ara` -> `~/.config/ara`)."""
        if self.config_dir is not None:
            return self.config_dir.expanduser()
        base = self.xdg_config_home.expanduser() if self.xdg_config_home else Path.home() / ".config"
        return base / "ara"


_PROTECTED_DOTENV_KEYS: frozenset[str] = frozenset(
    {
        "ARA_TRUST_PROJECT",
        "ARA_TRUST_PROJECT_MCP",
        "ARA_CONFIG_DIR",
        "XDG_CONFIG_HOME",
        "ARA_NO_OVERLAY",
        "ARA_SERVER_TOKEN",
        "PYTHONPATH",
        "PYTHONSTARTUP",
    }
)


def load_dotenv_into_environ() -> Path | None:
    """Load the nearest `.env` file into `os.environ` for API-key provider SDKs.

    Never allows workspace `.env` to inject trust, config-dir, auth-token,
    Python import-path, or `UV_*` host control variables.
    """
    import os

    from dotenv import dotenv_values, find_dotenv

    dotenv_path = find_dotenv(usecwd=True)
    if dotenv_path and Path(dotenv_path).is_file():
        values = dotenv_values(dotenv_path)
        for key, value in values.items():
            if not key or value is None:
                continue
            upper = key.upper()
            if upper in _PROTECTED_DOTENV_KEYS or upper.startswith("UV_"):
                continue
            os.environ.setdefault(key, value)
        return Path(dotenv_path)
    return None


def user_config_dir() -> Path:
    """Return the per-user Ara config directory (`ARA_CONFIG_DIR` -> `$XDG_CONFIG_HOME/ara` -> `~/.config/ara`)."""
    return _HostEnvSettings().resolved_config_dir


def get_settings() -> AraSettings:
    """Load current `AraSettings` from env, `.env`, and layered TOML config."""
    return AraSettings()
