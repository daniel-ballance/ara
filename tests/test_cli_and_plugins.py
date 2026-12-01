"""Tests for CLI passthrough parsing, layered Pax plugins, and lazy-import invariants."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from ara._shims.cli.passthrough import extract_pax_session_options
from ara.plugins.pax import build_ara_pax_plugins


def test_extract_pax_session_options() -> None:
    opts, unknown = extract_pax_session_options(
        ["-c", "--fork-session", "--request-limit", "42", "--database=/tmp/a.db"]
    )
    assert opts.continue_session is True
    assert opts.resolved_resume == ""
    assert opts.fork_session is True
    assert opts.request_limit == 42
    assert opts.database == Path("/tmp/a.db")
    assert unknown == []

    opts_bare_resume, unknown2 = extract_pax_session_options(["--resume", "-x", "foo"])
    assert opts_bare_resume.resume == ""
    assert opts_bare_resume.resolved_resume == ""
    assert unknown2 == ["-x", "foo"]

    opts_named, unknown3 = extract_pax_session_options(
        ["--resume", "sess-123", "--session-id=abc"]
    )
    assert opts_named.resume == "sess-123"
    assert opts_named.session_id == "abc"
    assert unknown3 == []

    with pytest.raises(ValueError, match="request_limit"):
        extract_pax_session_options(["--request-limit", "not-an-int"])


def test_build_ara_pax_plugins_precedence_and_web() -> None:
    # 1. Defaults
    defaults = build_ara_pax_plugins()
    assert [p.id for p in defaults] == [
        "ara_providers",
        "persistence",
        "mcp",
        "hooks",
        "notifications",
        "ask_user",
    ]

    # 2. TOML/env config over defaults (including built-in Pax plugin auto-resolution)
    from_config = build_ara_pax_plugins(
        agent_metadata=None, configured_plugins=["persistence", "hooks", "herdr"]
    )
    assert [p.id for p in from_config] == ["ara_providers", "persistence", "hooks", "herdr"]

    # 3. YAML metadata.pax_plugins over TOML/env config
    from_yaml = build_ara_pax_plugins(
        agent_metadata={"pax_plugins": ["mcp", "ask_user"]},
        configured_plugins=["persistence", "hooks"],
    )
    assert [p.id for p in from_yaml] == ["ara_providers", "mcp", "ask_user"]

    # 4. --web-remote swaps ask_user into web.settings["ask_user"]
    web_with_ask = build_ara_pax_plugins(
        agent_metadata={"pax_plugins": ["persistence", "ask_user"]},
        web_settings={"host": "127.0.0.1", "port": 8000, "open_browser": False},
    )
    assert [p.id for p in web_with_ask] == ["ara_providers", "persistence", "web"]
    assert web_with_ask[-1].settings["ask_user"] is True

    web_without_ask = build_ara_pax_plugins(
        agent_metadata={"pax_plugins": ["persistence"]},
        web_settings={"host": "127.0.0.1", "port": 8000, "open_browser": False},
    )
    assert web_without_ask[-1].settings["ask_user"] is False

    # 5. Explicit empty list opts out of optional Pax plugins (keeps ara_providers)
    empty = build_ara_pax_plugins(agent_metadata={"pax_plugins": []})
    assert [p.id for p in empty] == ["ara_providers"]

    # 6. Custom {id, factory, settings} mapping
    custom = build_ara_pax_plugins(
        agent_metadata={
            "pax_plugins": [
                {"id": "my_plugin", "factory": "pkg.mod:Plugin", "settings": {"x": 1}}
            ]
        }
    )
    assert [p.id for p in custom] == ["ara_providers", "my_plugin"]
    assert custom[1].factory == "pkg.mod:Plugin"
    assert custom[1].settings == {"x": 1}

    # 7. Unknown plugin ID raises ValueError
    with pytest.raises(ValueError, match="Unknown Pax plugin ID"):
        build_ara_pax_plugins(agent_metadata={"pax_plugins": ["definitely_not_a_plugin"]})


def test_cli_and_settings_lazy_import_invariant() -> None:
    """Importing `ara.cli` and `ara.settings` must not eagerly load heavy/optional deps."""
    code = (
        "import sys, ara.cli, ara.settings; "
        "bad = [m for m in ('pydantic_ai', 'pydantic_ai_pax', 'httpx2', "
        "'claude_agent_sdk', 'acp', 'fastmcp', 'openai', 'stackone_defender') "
        "if m in sys.modules]; "
        "assert not bad, f'Eagerly imported: {bad}'"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr or proc.stdout
