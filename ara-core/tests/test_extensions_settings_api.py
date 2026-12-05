"""Tests for the Settings Extensions, Plugins, MCP, and Trust HTTP endpoints."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel
from starlette.testclient import TestClient

from ara.core.plugins import PluginRegistry
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime


def _make_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[AraRuntime, Path, Path]:
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    home_dir = tmp_path / "home"
    home_dir.mkdir(parents=True, exist_ok=True)
    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("ARA_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.delenv("ARA_TRUST_PROJECT", raising=False)
    monkeypatch.delenv("ARA_TRUST_PROJECT_MCP", raising=False)

    agent: Agent[None, str] = Agent(TestModel(), instructions="test")
    rt = AraRuntime(
        agent=agent,
        workspace_dir=ws_dir,
        plugins=PluginRegistry.for_workspace(ws_dir, load_entry_points=False),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )
    return rt, cfg_dir, ws_dir


def test_extensions_plugins_toggle_and_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home_dir = tmp_path / "home"
    user_plugins = home_dir / ".ara" / "plugins"
    user_plugins.mkdir(parents=True, exist_ok=True)
    (user_plugins / "hello.py").write_text(
        """
from ara.core.plugins import Extension
ext = Extension(name="hello", description="Greeting plugin")

@ext.command("/hello", "Say hi")
async def _hi(host, arg):
    await host.notify("hi")
""",
        encoding="utf-8",
    )
    rt, cfg_dir, _ws_dir = _make_runtime(tmp_path, monkeypatch)

    app = create_agui_app(rt, serve_web=False)
    with TestClient(app) as client:
        resp = client.get("/extensions")
        assert resp.status_code == 200
        snap = resp.json()
        by_name = {p["name"]: p for p in snap["plugins"]}
        assert "ara" in by_name
        assert by_name["ara"]["configurable"] is False
        assert "hello" in by_name
        assert by_name["hello"]["enabled"] is True
        assert by_name["hello"]["source"] == "user"
        assert "/hello" in by_name["hello"]["commands"]

        # Cannot disable core `ara` extension
        bad = client.patch("/plugins/ara", json={"enabled": False, "scope": "user"})
        assert bad.status_code == 400

        # Cannot write workspace scope while workspace is untrusted
        untrusted_ws = client.patch(
            "/plugins/hello", json={"enabled": False, "scope": "workspace"}
        )
        assert untrusted_ws.status_code == 400

        # Disable `hello` globally -> stays listed with enabled=False so UI can re-enable
        off = client.patch("/plugins/hello", json={"enabled": False, "scope": "user"})
        assert off.status_code == 200
        off_data = off.json()
        assert off_data["ok"] is True
        off_plugins = {p["name"]: p for p in off_data["extensions"]["plugins"]}
        assert off_plugins["hello"]["enabled"] is False
        assert "/hello" not in [c["name"] for c in off_data["commands"]]
        assert (cfg_dir / "config.toml").is_file()

        # Re-enable `hello` globally
        on = client.patch("/plugins/hello", json={"enabled": True, "scope": "user"})
        assert on.status_code == 200
        on_data = on.json()
        on_plugins = {p["name"]: p for p in on_data["extensions"]["plugins"]}
        assert on_plugins["hello"]["enabled"] is True
        assert "/hello" in [c["name"] for c in on_data["commands"]]


def test_trust_approve_and_revoke_endpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rt, _cfg_dir, ws_dir = _make_runtime(tmp_path, monkeypatch)
    ws_plugins = ws_dir / ".ara" / "plugins"
    ws_plugins.mkdir(parents=True, exist_ok=True)
    (ws_plugins / "projext.py").write_text(
        """
from ara.core.plugins import Extension
ext = Extension(name="projext", description="Workspace plugin")
""",
        encoding="utf-8",
    )
    (ws_dir / ".mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "proj_srv": {
                        "url": "https://user:secret@mcp.example.com/v1?token=supersecret",
                        "headers": {"Authorization": "Bearer secret-header"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    app = create_agui_app(rt, serve_web=False)
    with TestClient(app) as client:
        snap = client.get("/extensions").json()
        assert snap["trusted"] is False
        assert snap["mcpTrusted"] is False
        assert snap["mcp"]["untrustedProjectFile"] is True
        assert any(".ara/plugins/projext.py" in item for item in snap["untrustedItems"])
        assert "projext" not in {p["name"] for p in snap["plugins"]}

        # MCP-only approval enables .mcp.json without trusting .ara/plugins/
        mcp_ok = client.post("/trust", json={"scope": "mcp"})
        assert mcp_ok.status_code == 200
        mcp_snap = mcp_ok.json()["extensions"]
        assert mcp_snap["trusted"] is False
        assert mcp_snap["mcpTrusted"] is True
        assert mcp_snap["mcp"]["untrustedProjectFile"] is False
        assert "projext" not in {p["name"] for p in mcp_snap["plugins"]}
        servers = {s["name"]: s for s in mcp_snap["mcp"]["servers"]}
        assert "proj_srv" in servers
        # Target URL must sanitize userinfo and query tokens
        assert servers["proj_srv"]["target"] == "https://mcp.example.com/v1"
        assert "secret" not in json.dumps(mcp_snap)

        # Full workspace trust loads .ara/plugins/projext.py
        ws_ok = client.post("/trust", json={"scope": "workspace"})
        assert ws_ok.status_code == 200
        ws_snap = ws_ok.json()["extensions"]
        assert ws_snap["trusted"] is True
        assert ws_snap["untrustedItems"] == []
        assert "projext" in {p["name"] for p in ws_snap["plugins"]}

        # Revoke trust unloads workspace plugin & re-gates .mcp.json
        rev = client.delete("/trust")
        assert rev.status_code == 200
        rev_snap = rev.json()["extensions"]
        assert rev_snap["trusted"] is False
        assert rev_snap["mcpTrusted"] is False
        assert "projext" not in {p["name"] for p in rev_snap["plugins"]}
        assert rev_snap["mcp"]["untrustedProjectFile"] is True


def test_mcp_server_toggle_preserves_secrets_and_validates_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rt, cfg_dir, _ws_dir = _make_runtime(tmp_path, monkeypatch)
    user_mcp = cfg_dir / "mcp.json"
    user_mcp.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "notes": {
                        "command": "uv",
                        "args": ["run", "ara-mcp-workbench"],
                        "env": {"API_SECRET": "keep-me"},
                        "events": ["job.done"],
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    app = create_agui_app(rt, serve_web=False)
    with TestClient(app) as client:
        snap = client.get("/extensions").json()
        servers = {s["name"]: s for s in snap["mcp"]["servers"]}
        assert servers["notes"]["enabled"] is True
        assert servers["notes"]["scope"] == "user"
        assert servers["notes"]["transport"] == "stdio"
        assert servers["notes"]["state"] == "lazy"
        assert "keep-me" not in json.dumps(snap)

        # Disable `notes`
        off = client.patch("/mcp/notes", json={"enabled": False, "scope": "user"})
        assert off.status_code == 200
        off_servers = {s["name"]: s for s in off.json()["extensions"]["mcp"]["servers"]}
        assert off_servers["notes"]["enabled"] is False
        assert off_servers["notes"]["state"] == "disabled"

        # Secret env field must be preserved on disk
        persisted: dict[str, Any] = json.loads(user_mcp.read_text(encoding="utf-8"))
        assert persisted["mcpServers"]["notes"]["disabled"] is True
        assert persisted["mcpServers"]["notes"]["env"]["API_SECRET"] == "keep-me"

        # Re-enable `notes`
        on = client.patch("/mcp/notes", json={"enabled": True, "scope": "user"})
        assert on.status_code == 200
        on_servers = {s["name"]: s for s in on.json()["extensions"]["mcp"]["servers"]}
        assert on_servers["notes"]["enabled"] is True
        assert on_servers["notes"]["state"] == "lazy"
        persisted_on: dict[str, Any] = json.loads(user_mcp.read_text(encoding="utf-8"))
        assert "disabled" not in persisted_on["mcpServers"]["notes"]

        # Unknown server -> 404
        missing = client.patch("/mcp/does-not-exist", json={"enabled": False})
        assert missing.status_code == 404
