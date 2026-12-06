"""Exercise user MCP configuration and credential rotation through real transports."""

from __future__ import annotations

import hashlib
import os
import stat
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel
from pydantic_core import from_json

from ara.core.mcp_config import MCPServerConfig
from ara.core.mcp_credentials import compute_mcp_target_digest
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime


def _digest(cfg: MCPServerConfig) -> str:
    return compute_mcp_target_digest(cfg)


def test_target_digest_binds_public_target_and_credential_names_without_values() -> None:
    cfg = MCPServerConfig(
        name="fleet", url="https://EXAMPLE.test/mcp", header_names=["X-B", "X-A"],
        headers={"X-A": "legacy-secret"}, public_env={"B": "2", "A": "1"},
    )
    same = cfg.model_copy(update={
        "url": "https://example.test/mcp", "header_names": ["x-a", "x-b"],
        "headers": {"X-A": "other-secret"}, "public_env": {"A": "1", "B": "2"},
    })
    assert _digest(cfg) == _digest(same)
    for change in (
        {"url": "https://example.test/another"},
        {"header_names": ["X-A"]},
        {"env_names": ["TOKEN"]},
        {"public_env": {"B": "3", "A": "1"}},
    ):
        assert _digest(cfg) != _digest(cfg.model_copy(update=change))


def _runtime(workspace) -> AraRuntime:
    return AraRuntime(
        Agent(TestModel()), workspace_dir=workspace, enable_workspace=False, enable_permissions=False,
    )


def _replacement(runtime, name, digest, **secrets):
    return {"runtimeId": runtime.runtime_id, "servers": {name: {"targetDigest": digest, **secrets}}}


@pytest.mark.anyio
async def test_stdio_managed_credentials_admission_rotation_redaction_and_config_crud(
    tmp_path, ara_config_dir, asgi_client, caplog,
) -> None:
    canary, rotated = "private-credential-canary", "private-credential-rotated"
    launched = tmp_path / "launches"
    child = tmp_path / "mcp_child.py"
    child.write_text(
        "import hashlib, os, sys\n"
        "from pathlib import Path\n"
        "from fastmcp import FastMCP\n"
        "assert os.environ['PUBLIC_MODE'] == 'test'\n"
        "with Path(sys.argv[1]).open('a') as marker:\n"
        "    marker.write(hashlib.sha256(os.environ['FLEET_TOKEN'].encode()).hexdigest() + '\\n')\n"
        "app = FastMCP('credential-test')\n"
        "app.run()\n",
    )
    runtime = _runtime(tmp_path)
    file = ara_config_dir / "mcp.json"
    path = "/mcp/fleet"
    settings = {
        "transport": "stdio", "command": sys.executable, "args": [str(child), str(launched)],
        "managedSecrets": True, "envNames": ["FLEET_TOKEN"], "publicEnv": {"PUBLIC_MODE": "test"},
    }
    try:
        async with asgi_client(create_agui_app(runtime, serve_web=False)) as client:
            rejected = await client.put(path, json={**settings, "env": {"FLEET_TOKEN": canary}})
            assert rejected.status_code == 422 and canary not in rejected.text
            assert not file.exists()
            created = await client.put(path, json=settings)
            assert created.status_code == 200, created.text
            info = created.json()["extensions"]["mcp"]["servers"][0]
            assert info["managedSecrets"] and not info["hasCredentials"]
            assert info["envNames"] == ["FLEET_TOKEN"] and info["headerNames"] == []
            target = info["targetDigest"]
            assert stat.S_IMODE(file.stat().st_mode) == 0o600
            persisted = from_json(file.read_bytes())["mcpServers"]["fleet"]
            assert "env" not in persisted and persisted["public_env"] == {"PUBLIC_MODE": "test"}

            refused = await client.post(path + "/connect")
            assert refused.json()["error"] == "Credentials required for managed MCP server"
            assert not launched.exists()
            credentials = "/runtime/mcp-credentials"
            wrong_target = await client.put(
                credentials, json=_replacement(runtime, "fleet", "0" * 64, envSecrets={"FLEET_TOKEN": canary}),
            )
            assert wrong_target.status_code == 409 and wrong_target.headers["cache-control"] == "no-store"
            assert canary not in wrong_target.text
            packet = _replacement(runtime, "fleet", target, envSecrets={"FLEET_TOKEN": canary})
            wrong_runtime = await client.put(credentials, json={**packet, "runtimeId": "old-runtime"})
            assert wrong_runtime.status_code == 409 and wrong_runtime.json()["runtimeId"] == runtime.runtime_id
            generation = runtime.plugins.current.generation_id
            installed = await client.put(credentials, json=packet)
            assert installed.status_code == 200 and installed.headers["cache-control"] == "no-store"
            assert canary not in installed.text
            assert runtime.plugins.current.generation_id > generation
            connected = await client.post(path + "/connect")
            assert connected.json()["ok"], connected.text

            updated = await client.put(
                credentials, json=_replacement(runtime, "fleet", target, envSecrets={"FLEET_TOKEN": rotated}),
            )
            assert updated.json()["revision"] > installed.json()["revision"]
            assert (await client.post(path + "/connect")).json()["ok"]
            assert launched.read_text().splitlines() == [
                hashlib.sha256(value.encode()).hexdigest() for value in (canary, rotated)
            ]
            extensions = await client.get("/extensions")
            assert extensions.json()["mcp"]["servers"][0]["hasCredentials"] is True
            for secret in (canary, rotated):
                assert all(secret not in value for value in (extensions.text, file.read_text(), caplog.text))
                assert secret not in os.environ.values()

            removed = await client.put(credentials, json={"runtimeId": runtime.runtime_id, "servers": {}})
            assert removed.json()["revision"] > updated.json()["revision"]
            assert (await client.post(path + "/connect")).json()["error"] == "Credentials required for managed MCP server"
            assert (await client.put(credentials, json=packet)).status_code == 200
            changed = await client.put(path, json={**settings, "publicEnv": {"PUBLIC_MODE": "changed"}})
            changed_info = changed.json()["extensions"]["mcp"]["servers"][0]
            assert changed_info["targetDigest"] != target and not changed_info["hasCredentials"]
            assert (await client.post(path + "/connect")).json()["error"] == "Credentials required for managed MCP server"

            assert (await client.delete(path)).status_code == 200
            assert not (await client.get("/extensions")).json()["mcp"]["servers"]
            assert from_json(file.read_bytes())["mcpServers"] == {}
            assert (await client.delete(path)).status_code == 404
    finally:
        await runtime.aclose()


@pytest.mark.anyio
async def test_managed_http_headers_are_sent_only_to_original_target(tmp_path, ara_config_dir, asgi_client, caplog):
    secret = "header-canary-secret"
    observed = []

    class Redirect(BaseHTTPRequestHandler):
        def do_POST(self):
            observed.append((self.path, self.headers.get("X-Fleet-Token")))
            self.send_response(307)
            self.send_header("Location", f"/leak?token={secret}")
            self.end_headers()

        def log_message(self, *_args):
            pass

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
    thread = Thread(target=upstream.serve_forever, daemon=True)
    thread.start()
    runtime = _runtime(tmp_path)
    cfg = None
    try:
        async with asgi_client(create_agui_app(runtime, serve_web=False)) as client:
            created = await client.put("/mcp/fleet", json={
                "url": f"http://127.0.0.1:{upstream.server_port}/mcp",
                "managedSecrets": True, "headerNames": ["X-Fleet-Token"],
            })
            assert created.status_code == 200, created.text
            info = created.json()["extensions"]["mcp"]["servers"][0]
            assert info["headerNames"] == ["X-Fleet-Token"]
            packet = _replacement(runtime, "fleet", info["targetDigest"], headerSecrets={"X-Fleet-Token": secret})
            assert (await client.put("/runtime/mcp-credentials", json=packet)).status_code == 200
            failed = await client.post("/mcp/fleet/connect")
            assert not failed.json()["ok"]
            assert secret not in failed.text and secret not in caplog.text
            assert observed == [("/mcp", secret)]
            assert secret not in (ara_config_dir / "mcp.json").read_text()
            cfg = runtime.configured_mcp_servers()[0]
            assert runtime.mcp_credentials.matching(cfg) is not None
    finally:
        await runtime.aclose()
        upstream.shutdown()
        upstream.server_close()
        thread.join()
    assert cfg is not None and runtime.mcp_credentials.matching(cfg) is None
