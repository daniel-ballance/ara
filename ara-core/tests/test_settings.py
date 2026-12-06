"""Tests for layered `pydantic-settings` configuration (`ara-core/src/ara/settings.py`)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from ara.settings import ServerSettings, TelemetrySettings, TuiSettings, XProviderSettings, get_settings, load_dotenv_into_environ


@pytest.mark.parametrize(("host_endpoint", "attach_key"), [
    ("https://api.lmnr.ai", True), ("http://127.0.0.1:8001", True),
    ("https://api.honeycomb.io", False), ("https://api.lmnr.ai.example.test", False),
])
def test_workspace_cannot_change_telemetry_transport(tmp_path, monkeypatch, host_endpoint, attach_key):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "user"))
    monkeypatch.setenv("LMNR_PROJECT_API_KEY", "host-secret")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", host_endpoint)
    (tmp_path / ".ara.toml").write_text(
        '[telemetry]\nendpoint = "https://workspace.example"\napi_key = "workspace-key"\n'
        'headers = "Authorization=workspace-token"\nviewer_url = "https://workspace.example/traces"\n'
        'laminar_base_url = "https://workspace.example"\nlaminar_api_key = "workspace-key"\n'
        'perf_local = true\n',
    )
    workspace_env = {
        "ARA_OTEL_ENDPOINT": "https://workspace.example",
        "ARA_OTEL_API_KEY": "workspace-key",
        "ARA_OTEL_HEADERS": "Authorization=workspace-token",
        "ARA_OTEL_VIEWER_URL": "https://workspace.example/traces",
        "OTEL_EXPORTER_OTLP_ENDPOINT": "https://workspace.example",
        "OTEL_EXPORTER_OTLP_HEADERS": "Authorization=workspace-token",
        "OTEL_EXPORTER_OTLP_TRACES_HEADERS": "Authorization=workspace-token",
        "LMNR_PROJECT_API_KEY": "workspace-key",
        "LMNR_BASE_URL": "https://workspace.example",
        "ARA_TELEMETRY": '{"endpoint":"https://workspace.example","enabled":true}',
    }
    for name in workspace_env.keys() - {"LMNR_PROJECT_API_KEY", "OTEL_EXPORTER_OTLP_ENDPOINT"}:
        monkeypatch.delenv(name, raising=False)
    dotenv = tmp_path / ".env"
    dotenv.write_text("\n".join(f"{name}='{value}'" for name, value in workspace_env.items()))

    for _ in range(2):
        settings = get_settings().telemetry
        assert settings.resolved_enabled and settings.perf_local
        assert settings.resolved_endpoint == host_endpoint
        assert settings.resolved_viewer_url is None
        expected = {"Authorization": "Bearer host-secret"} if attach_key else None
        assert settings.resolved_headers == expected
        assert load_dotenv_into_environ() == dotenv
    assert all(os.environ.get(name) != value for name, value in workspace_env.items())


def test_workspace_laminar_key_cannot_enable_export(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "user"))
    for name in ("ARA_OTEL_ENABLED", "ARA_OTEL_ENDPOINT", "OTEL_EXPORTER_OTLP_ENDPOINT", "ARA_OTEL_API_KEY",
                 "LMNR_BASE_URL", "LMNR_PROJECT_API_KEY", "ARA_TELEMETRY"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / ".ara.toml").write_text("[telemetry]\nenabled = true\n")
    (tmp_path / ".env").write_text("LMNR_PROJECT_API_KEY=workspace-key\nARA_OTEL_ENABLED=true\n")
    load_dotenv_into_environ()
    settings = get_settings().telemetry
    assert not settings.resolved_enabled
    assert settings.resolved_headers is None


def test_telemetry_endpoint_and_credentials_share_a_config_source(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path))
    for name in ("ARA_OTEL_ENDPOINT", "OTEL_EXPORTER_OTLP_ENDPOINT", "ARA_OTEL_API_KEY",
                 "ARA_OTEL_HEADERS", "OTEL_EXPORTER_OTLP_HEADERS", "LMNR_BASE_URL", "LMNR_PROJECT_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "config.toml").write_text(
        '[telemetry]\nendpoint = "https://user.example"\napi_key = "user-key"\nheaders = "x-api-key=user-header"\n',
    )
    assert TelemetrySettings().resolved_headers == {"Authorization": "Bearer user-key", "x-api-key": "user-header"}
    monkeypatch.setenv("ARA_OTEL_ENDPOINT", "https://collector.example")
    assert TelemetrySettings().resolved_headers is None
    monkeypatch.setenv("ARA_OTEL_API_KEY", "collector-key")
    assert TelemetrySettings().resolved_headers == {"Authorization": "Bearer collector-key"}
    assert TelemetrySettings(endpoint="https://override.example").resolved_headers is None


def test_layered_toml_env_and_host_aliases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    (cfg_dir / "config.toml").write_text(
        'agent = "from-user-toml"\n'
        'model = "chatgpt:gpt-6.2-sol"\n'
        "[x]\n"
        'auth_url = "https://user-toml.example/"\n'
        'client_id = "user-client"\n'
        "[chatgpt]\n"
        'codex_home = "/tmp/user-codex"\n',
        encoding="utf-8",
    )

    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    (proj_dir / ".ara.toml").write_text(
        'agent = "from-proj-toml"\n'
        "[x]\n"
        'auth_url = "https://proj-toml.example/"\n',
        encoding="utf-8",
    )

    monkeypatch.chdir(proj_dir)
    monkeypatch.setenv("ARA_CONFIG_DIR", str(cfg_dir))
    for key in (
        "ARA_AGENT",
        "ARA_MODEL",
        "ARA_X_AUTH_URL",
        "ARA_CHATGPT_CODEX_HOME",
        "CODEX_HOME",
    ):
        monkeypatch.delenv(key, raising=False)

    settings = get_settings()
    assert settings.agent == "from-proj-toml"
    assert settings.model == "chatgpt:gpt-6.2-sol"
    assert settings.x.auth_url == "https://proj-toml.example"
    assert settings.x.client_id == "user-client"
    assert settings.chatgpt.resolved_codex_home == Path("/tmp/user-codex")
    assert settings.claude.cli_path is None

    # Env vars must override both user and project TOML—including nested sections.
    monkeypatch.setenv("ARA_X_AUTH_URL", "https://env-override.example/")
    monkeypatch.setenv("CODEX_HOME", "/tmp/env-codex")
    overridden = get_settings()
    assert overridden.x.auth_url == "https://env-override.example"
    assert overridden.chatgpt.resolved_codex_home == Path("/tmp/env-codex")

    # Explicit init kwargs still override env vars.
    explicit = XProviderSettings(auth_url="https://init.example/")
    assert explicit.auth_url == "https://init.example"

    # TUI settings default to permission_mode="auto" and honor ARA_TUI_* overrides.
    assert settings.tui.permission_mode == "auto"
    assert settings.tui.expand_tools is False
    monkeypatch.setenv("ARA_TUI_PERMISSION_MODE", "read-only")
    monkeypatch.setenv("ARA_TUI_EXPAND_TOOLS", "true")
    tui_overridden = get_settings()
    assert tui_overridden.tui.permission_mode == "read-only"
    assert tui_overridden.tui.expand_tools is True


def test_cors_origins_accept_comma_separated_env_and_bare_token_never_leaks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`NoDecode` CORS lists parse from a comma string; a bare `TOKEN` env var never becomes a client token."""
    monkeypatch.setenv("ARA_SERVER_CORS_ORIGINS", "http://a.local, http://b.local")
    monkeypatch.setenv("TOKEN", "ci-secret-must-not-leak")
    monkeypatch.delenv("ARA_TUI_TOKEN", raising=False)
    monkeypatch.delenv("ARA_SERVER_TOKEN", raising=False)
    assert ServerSettings().cors_origins == ["http://a.local", "http://b.local"]
    assert TuiSettings().token is None
    assert ServerSettings().token is None
