"""Tests for layered `pydantic-settings` configuration (`ara-core/src/ara/settings.py`)."""

from __future__ import annotations

from pathlib import Path

import pytest

from ara.settings import ServerSettings, TuiSettings, XProviderSettings, get_settings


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
