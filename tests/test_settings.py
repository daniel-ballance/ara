"""Tests for layered `pydantic-settings` configuration (`src/ara/settings.py`)."""

from __future__ import annotations

from pathlib import Path

import pytest

from ara.settings import XProviderSettings, get_settings


def test_layered_toml_env_and_host_aliases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    (cfg_dir / "config.toml").write_text(
        'agent = "from-user-toml"\n'
        'web_host = "10.0.0.1"\n'
        'pax_plugins = ["persistence", "mcp"]\n'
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
        'pax_plugins = ["persistence", "hooks"]\n'
        "[x]\n"
        'auth_url = "https://proj-toml.example/"\n',
        encoding="utf-8",
    )

    monkeypatch.chdir(proj_dir)
    monkeypatch.setenv("ARA_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("SSH_CONNECTION", "1.2.3.4 55555 100.64.0.9 22")
    for key in (
        "ARA_AGENT",
        "ARA_WEB_HOST",
        "ARA_PAX_PLUGINS",
        "ARA_X_AUTH_URL",
        "ARA_CHATGPT_CODEX_HOME",
        "CODEX_HOME",
    ):
        monkeypatch.delenv(key, raising=False)

    settings = get_settings()
    assert settings.agent == "from-proj-toml"
    assert settings.web_host == "10.0.0.1"
    assert settings.pax_plugins == ["persistence", "hooks"]
    assert settings.ssh_server_ip == "100.64.0.9"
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
