"""Exercise user MCP configuration and credential rotation through real transports."""

from __future__ import annotations

import hashlib
import os
import stat
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import httpx2
import pytest
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel
from pydantic_core import from_json, to_json
from starlette.responses import JSONResponse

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
        "@app.tool\ndef count_me() -> int: return 1\n"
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
        async with asgi_client(create_agui_app(runtime, serve_web=False), base_url="http://localhost") as client:
            rejected = await client.put(path, json={**settings, "env": {"FLEET_TOKEN": canary}})
            assert rejected.status_code == 422 and canary not in rejected.text
            assert not file.exists()
            created = await client.put(path, json=settings)
            assert created.status_code == 200, created.text
            info = created.json()["extensions"]["mcp"]["servers"][0]
            assert info["managedSecrets"] and not info["hasCredentials"]
            assert info["state"] == info["errorCode"] == "credentials_required"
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
            assert wrong_target.status_code == 200 and wrong_target.headers["cache-control"] == "no-store"
            assert wrong_target.json()["rejected"] == {"fleet": "target_mismatch"}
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
            status = connected.json()["extensions"]["mcp"]["servers"][0]
            assert (status["state"], status["toolCount"], status["errorCode"]) == ("connected", 1, None)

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

            removed = await client.put(credentials, json={"runtimeId": runtime.runtime_id, "servers": {}, "remove": ["fleet"]})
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
@pytest.mark.parametrize("status", [307, 401])
async def test_managed_http_status_is_safe_and_headers_stay_on_target(
    tmp_path, ara_config_dir, asgi_client, caplog, status,
):
    secret = "header-canary-secret"
    observed = []

    class Redirect(BaseHTTPRequestHandler):
        def do_POST(self):
            observed.append((self.path, self.headers.get("X-Fleet-Token")))
            self.send_response(status)
            if status == 307:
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
        async with asgi_client(create_agui_app(runtime, serve_web=False), base_url="http://[::1]:8000") as client:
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
            row = failed.json()["extensions"]["mcp"]["servers"][0]
            assert (row["state"], row["errorCode"], row["toolCount"]) == ("error", "http_error", None)
            assert secret not in failed.text and secret not in caplog.text
            assert observed and set(observed) == {("/mcp", secret)}
            if status == 307:
                assert len(observed) == 1
            assert secret not in (ara_config_dir / "mcp.json").read_text()
            cfg = runtime.configured_mcp_servers()[0]
            assert runtime.mcp_credentials.matching(cfg) is not None
    finally:
        await runtime.aclose()
        upstream.shutdown()
        upstream.server_close()
        thread.join()
    assert cfg is not None and runtime.mcp_credentials.matching(cfg) is None


@pytest.mark.anyio
async def test_user_upsert_merges_config_and_migrates_literal_credentials(tmp_path, ara_config_dir, asgi_client):
    canary = "legacy-literal-secret"
    flags = {
        "events": ["ready"], "task_tools": ["lookup"], "task_mode": "wait", "auto_wake": False,
        "enable_skills": False, "enable_resources_prompts": False, "enable_elicitation": False, "legacy_mode": True,
    }
    literal = {"env": {"OLD_TOKEN": canary}, "headers": {"X-Legacy": canary}}
    config_path = ara_config_dir / "mcp.json"
    config_path.write_bytes(to_json({"mcpServers": {"fleet": {
        **flags, **literal, "command": "fleet-mcp", "args": ["--mode", "read"], "cwd": "/srv/fleet",
        "public_env": {"REGION": "east"}, "disabled": True,
    }, "redacted": {"command": "fleet-mcp", "args": [canary], **literal, "disabled": True}}}))
    runtime = _runtime(tmp_path)
    try:
        async with asgi_client(create_agui_app(runtime, serve_web=False), base_url="http://localhost") as client:
            response = await client.get("/extensions")
            rows = {row["name"]: row for row in response.json()["mcp"]["servers"]}
            row = rows["fleet"]
            assert (row["command"], row["args"], row["cwd"], row["publicEnv"]) == (
                "fleet-mcp", ["--mode", "read"], "/srv/fleet", {"REGION": "east"},
            )
            assert row["hasLiteralCredentials"] is True
            assert "args" not in rows["redacted"]
            assert canary not in response.text
            target = {
                "command": row["command"], "args": row["args"], "cwd": row["cwd"],
                "publicEnv": row["publicEnv"], "enabled": False,
            }
            updated = await client.put("/mcp/fleet", json=target)
            assert updated.is_success, updated.text
            entry = from_json(config_path.read_bytes())["mcpServers"]["fleet"]
            assert all(entry[key] == value for key, value in (flags | literal).items())

            migrated = await client.put("/mcp/fleet", json={**target, "managedSecrets": True, "envNames": ["OLD_TOKEN"]})
            assert migrated.is_success, migrated.text
            entry = from_json(config_path.read_bytes())["mcpServers"]["fleet"]
            assert all(entry[key] == value for key, value in flags.items())
            assert not {"env", "headers"}.intersection(entry)
            assert migrated.json()["extensions"]["mcp"]["servers"][0]["hasLiteralCredentials"] is False
    finally:
        await runtime.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "initial,update",
    [
        (
            {"url": "https://corp.example/mcp", "headers": {"Authorization": "Bearer secret-http"}},
            {"url": "https://other.example/mcp", "enabled": False},
        ),
        (
            {"url": "https://corp.example/mcp", "headers": {"Authorization": "Bearer secret-http"}},
            {"command": "other-mcp", "enabled": False},
        ),
        (
            {"command": "fleet-mcp", "args": ["--read"], "cwd": "/srv/a", "env": {"TOKEN": "secret-stdio"}},
            {"command": "other-mcp", "args": ["--read"], "cwd": "/srv/a", "enabled": False},
        ),
        (
            {"command": "fleet-mcp", "args": ["--read"], "cwd": "/srv/a", "env": {"TOKEN": "secret-stdio"}},
            {"command": "fleet-mcp", "args": ["--write"], "cwd": "/srv/a", "enabled": False},
        ),
        (
            {"command": "fleet-mcp", "public_env": {"UPSTREAM": "https://a.example"}, "env": {"TOKEN": "secret-stdio"}},
            {"command": "fleet-mcp", "publicEnv": {"UPSTREAM": "https://b.example"}, "enabled": False},
        ),
        (
            {"command": "fleet-mcp", "env": {"TOKEN": "secret-stdio"}},
            {"url": "https://other.example/mcp", "enabled": False},
        ),
    ],
)
async def test_user_upsert_drops_literal_credentials_when_target_changes(
    tmp_path, ara_config_dir, asgi_client, initial, update,
):
    config_path = ara_config_dir / "mcp.json"
    config_path.write_bytes(to_json({"mcpServers": {"fleet": {**initial, "events": ["ready"], "disabled": True}}}))
    runtime = _runtime(tmp_path)
    try:
        async with asgi_client(create_agui_app(runtime, serve_web=False), base_url="http://localhost") as client:
            res = await client.put("/mcp/fleet", json=update)
            assert res.is_success, res.text
            entry = from_json(config_path.read_bytes())["mcpServers"]["fleet"]
            assert entry.get("events") == ["ready"]
            assert "env" not in entry and "headers" not in entry
            assert res.json()["extensions"]["mcp"]["servers"][0]["hasLiteralCredentials"] is False
    finally:
        await runtime.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "peer,host,origin,token,status",
    [
        ("127.0.0.1", "evil.example", None, None, 403),
        ("127.0.0.1", "localhost", "https://evil.example", None, 403),
        ("127.0.0.1", "localhost", "https://evil.example", "test-token", 403),
        ("192.0.2.12", "127.0.0.1", None, None, 403),
        ("::ffff:192.0.2.12", "127.0.0.1", None, None, 403),
        ("127.0.0.1", "testserver", None, None, 403),
        ("testclient", "testserver", None, None, 200),
        ("::1", "[::1]:8000", "http://localhost:5173", None, 200),
        ("::ffff:127.0.0.1", "localhost", None, None, 200),
        ("192.0.2.12", "ara.example", None, "test-token", 200),
    ],
)
async def test_stdio_admin_socket_and_origin_admission(tmp_path, ara_config_dir, peer, host, origin, token, status):
    runtime = _runtime(tmp_path)
    app = create_agui_app(runtime, serve_web=False, auth_token=token)
    headers = {"Host": host}
    if origin:
        headers["Origin"] = origin
    if token:
        headers["Authorization"] = f"Bearer {token}"
    transport = httpx2.ASGITransport(app=app, client=(peer, 123))
    try:
        async with httpx2.AsyncClient(transport=transport, base_url="http://localhost", headers=headers) as client:
            res = await client.put("/mcp/fleet", json={"command": "fleet-mcp", "enabled": False})
            assert res.status_code == status, res.text
            assert (ara_config_dir / "mcp.json").exists() == (status == 200)
            if origin == "https://evil.example" or host in ("evil.example", "testserver") and peer != "testclient":
                delete = await client.delete("/mcp/fleet")
                update = await client.put("/runtime/mcp-credentials", json={"runtimeId": runtime.runtime_id, "servers": {}})
                assert delete.status_code == update.status_code == 403
                assert update.headers["cache-control"] == "no-store"
            if token and status == 200:
                unauthenticated = await client.put(
                    "/mcp/fleet", headers={"Authorization": ""}, json={"command": "fleet-mcp", "enabled": False},
                )
                assert unauthenticated.status_code == 401
    finally:
        await runtime.aclose()


@pytest.mark.anyio
async def test_credential_overlay_merges_and_isolates_invalid_entries(tmp_path, ara_config_dir, asgi_client):
    runtime = _runtime(tmp_path)
    path = "/runtime/mcp-credentials"
    try:
        async with asgi_client(create_agui_app(runtime, serve_web=False), base_url="http://localhost") as client:
            servers = {}
            for name in ("first", "second"):
                created = await client.put(f"/mcp/{name}", json={
                    "url": f"https://{name}.example/mcp", "managedSecrets": True, "headerNames": ["X-Token"],
                })
                assert created.is_success, created.text
                row = next(row for row in created.json()["extensions"]["mcp"]["servers"] if row["name"] == name)
                servers[name] = {"targetDigest": row["targetDigest"], "headerSecrets": {"X-Token": f"{name}-secret"}}

            packet = {"runtimeId": runtime.runtime_id}
            first = await client.put(path, json={**packet, "servers": {"first": servers["first"]}})
            assert first.json()["rejected"] == {}
            second = await client.put(path, json={**packet, "servers": {
                "first": {"headerSecrets": {"X-Token": "malformed-secret"}},
                "second": servers["second"],
                "missing": {**servers["second"], "targetDigest": "0" * 64},
            }})
            assert second.is_success and "secret" not in second.text
            assert second.json()["rejected"] == {"first": "invalid_credentials", "missing": "target_mismatch"}
            revision = second.json()["revision"]
            empty = await client.put(path, json={**packet, "servers": {}})
            assert empty.json()["revision"] == revision
            configured = await client.get("/extensions")
            assert [row["hasCredentials"] for row in configured.json()["mcp"]["servers"]] == [True, True]

            cleared = await client.put(path, json={**packet, "servers": {}, "remove": ["first"]})
            assert cleared.json()["revision"] > revision
            configured = await client.get("/extensions")
            assert [row["hasCredentials"] for row in configured.json()["mcp"]["servers"]] == [False, True]
            replaced = await client.put(path, json={**packet, "servers": {"first": servers["first"]}, "replace": True})
            assert replaced.json()["rejected"] == {}
            configured = await client.get("/extensions")
            assert [row["hasCredentials"] for row in configured.json()["mcp"]["servers"]] == [True, False]

        worker_dir = tmp_path / "project"
        worker_dir.mkdir()
        worker = _runtime(worker_dir)
        try:
            worker_app = create_agui_app(worker, serve_web=False, child_worker=True, auth_token="worker-token")
            async with asgi_client(worker_app, headers={"Authorization": "Bearer worker-token"}) as worker_client:
                rows = (await worker_client.get("/extensions")).json()["mcp"]["servers"]
                assert [row["hasCredentials"] for row in rows] == [False, False]
                mismatch = await worker_client.put(path, json={**packet, "servers": servers})
                assert mismatch.status_code == 409 and mismatch.json()["code"] == "runtime_mismatch"
        finally:
            await worker.aclose()
    finally:
        await runtime.aclose()


@pytest.mark.anyio
async def test_hub_checks_caller_before_relaying_mcp_delete(tmp_path, asgi_client):
    class Hub:
        primary_id = "root"
        relays = 0

        async def proxy_request(self, _request, *, project_id, subpath):
            self.relays += 1
            return JSONResponse({"project": project_id, "path": subpath})

    hub = Hub()
    runtime = _runtime(tmp_path)
    try:
        app = create_agui_app(runtime, serve_web=False, hub=hub)
        async with asgi_client(app, base_url="http://localhost") as client:
            url = "/p/project/mcp/fleet"
            assert (await client.delete(url, headers={"Host": "evil.example"})).status_code == 403
            assert (await client.delete(url, headers={"Origin": "https://evil.example"})).status_code == 403
            assert hub.relays == 0
            assert (await client.delete(url)).json() == {"project": "project", "path": "mcp/fleet"}
            assert hub.relays == 1
    finally:
        await runtime.aclose()
