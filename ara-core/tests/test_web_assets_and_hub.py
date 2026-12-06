"""Tests for Slice 4 backend: `WebAssetIndex`, `/customizations`, `/ext/{id}`, Bearer auth & trust gating."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic_ai import Agent, ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from ara.core.server import create_agui_app
from ara.core.session import AraRuntime
from ara.packages import check_extensions_isolated
from ara.trust import trust_workspace


def test_customizations_and_assets_require_auth_and_respect_workspace_trust(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    proj = tmp_path / "proj"
    web_dir = proj / ".ara" / "web"
    themes_dir = proj / ".ara" / "themes"
    web_dir.mkdir(parents=True)
    themes_dir.mkdir(parents=True)

    monkeypatch.setenv("ARA_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("ARA_NO_OVERLAY", "1")
    monkeypatch.delenv("ARA_TRUST_PROJECT", raising=False)

    (themes_dir / "nord.toml").write_text(
        'name = "nord"\nlabel = "Nord"\ndark = true\nbackground = "#2e3440"\naccent = "#88c0d0"\n',
        encoding="utf-8",
    )
    (themes_dir / "atom-one.toml").write_text(
        'name = "atom-one"\nlabel = "Atom One"\n'
        '[dark]\nbackground = "#282c34"\nsurface = "#21252b"\nforeground = "#abb2bf"\naccent = "#528bff"\n'
        '[light]\nbackground = "#fafafa"\nsurface = "#f0f0f1"\nforeground = "#383a42"\naccent = "#526fff"\n',
        encoding="utf-8",
    )
    (web_dir / "custom.css").write_text(".custom-rule { color: green; }\n", encoding="utf-8")
    (web_dir / "widget.js").write_text("export function activate(api) { api.toast('hi'); }\n", encoding="utf-8")

    rt = AraRuntime(
        Agent(FunctionModel(lambda _m, _i: ModelResponse(parts=[TextPart("ok")])), name="ara"),
        workspace_dir=proj,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )
    app = create_agui_app(rt, auth_token="secret-tok", serve_web=False)
    headers = {"Authorization": "Bearer secret-tok"}

    async def _run() -> None:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://ara.local",
        ) as client:
            # 1. Without Bearer token -> 401!
            r_unauth = await client.get("/customizations")
            assert r_unauth.status_code == 401

            # 2. Untrusted workspace -> pure TOML theme loads, `.ara/web/` JS/CSS are gated!
            r1 = await client.get("/customizations", headers=headers)
            assert r1.status_code == 200
            assert r1.headers.get("cache-control") == "no-store"
            m1 = r1.json()
            assert [t["id"] for t in m1["themes"]] == ["atom-one", "nord"]
            atom = m1["themes"][0]
            nord = m1["themes"][1]
            assert atom["modes"] == ["light", "dark"]
            assert "light-dark(#fafafa, #282c34)" in atom["css"]
            assert "color-scheme:" not in atom["css"]
            assert atom["seeds"]["--canvas"] == "light-dark(#fafafa, #282c34)"
            assert nord["modes"] == ["dark"]
            assert "color-scheme: dark;" in nord["css"]
            assert m1["styles"] == []
            assert m1["scripts"] == []
            assert any("web" in item for item in m1["untrusted"])

            # 3. Trust workspace + POST /reload -> WebAssetIndex refreshes & serves opaque content-hashed assets!
            trust_workspace(proj)
            r_reload = await client.post("/reload", headers=headers)
            assert r_reload.status_code == 200

            r2 = await client.get("/customizations", headers=headers)
            assert r2.status_code == 200
            m2 = r2.json()
            assert m2["revision"] != m1["revision"]
            assert len(m2["styles"]) == 1 and m2["styles"][0]["name"] == "custom"
            assert len(m2["scripts"]) == 1 and m2["scripts"][0]["name"] == "widget"

            # 4. Asset endpoints enforce Bearer auth and return `nosniff` + `no-store`.
            css_url = m2["styles"][0]["url"]
            js_url = m2["scripts"][0]["url"]
            assert (await client.get(css_url)).status_code == 401
            r_css = await client.get(css_url, headers=headers)
            assert r_css.status_code == 200
            assert "custom-rule" in r_css.text
            assert r_css.headers.get("x-content-type-options") == "nosniff"
            assert r_css.headers.get("cache-control") == "no-store"

            r_js = await client.get(js_url, headers=headers)
            assert r_js.status_code == 200
            assert "activate" in r_js.text

            # Unknown asset ID -> 404
            assert (await client.get("/ext/s-doesnotexist", headers=headers)).status_code == 404

        await rt.aclose()

    asyncio.run(_run())

    # 5. `ara pkg check` validates `.ara/themes/*.toml` (both whole-workspace and single-file).
    report = check_extensions_isolated(proj)
    assert report["ok"] is True
    assert "atom-one" in report["themes"]
    assert "nord" in report["themes"]
    single = check_extensions_isolated(proj, target_path=themes_dir / "atom-one.toml")
    assert single["ok"] is True
    assert single["themes"] == ["atom-one"]


_IMMUTABLE = "public, max-age=31536000, immutable"


@pytest.fixture
def web_shell_app(tmp_path: Path, make_runtime) -> Iterator[Any]:
    """Bearer-protected `ara serve` app serving a minimal built `ara-web/dist` shell."""
    web_dist = tmp_path / "dist"
    (web_dist / "assets").mkdir(parents=True)
    (web_dist / "icons").mkdir(parents=True)
    (web_dist / "index.html").write_text(
        '<!doctype html><title>Ara Web</title><script type="module" src="/assets/index-ABC123.js"></script>',
        encoding="utf-8",
    )
    (web_dist / "manifest.webmanifest").write_text('{"id":"/","name":"Ara"}', encoding="utf-8")
    (web_dist / "sw.js").write_text("self.addEventListener('install', () => {});\n", encoding="utf-8")
    (web_dist / "assets" / "index-ABC123.js").write_text("console.log('ara');\n", encoding="utf-8")
    (web_dist / "icons" / "favicon.svg").write_text("<svg/>", encoding="utf-8")
    for icon in ("apple-touch-icon.png", "icon-192.png"):
        (web_dist / "icons" / icon).write_bytes(b"\x89PNG\r\n\x1a\n")
    rt = make_runtime(tmp_path, enable_a2ui=False)
    yield create_agui_app(rt, auth_token="tok-123", web_dir=web_dist, serve_web=True)
    asyncio.run(rt.aclose())


@pytest.mark.parametrize(
    ("path", "cache_control", "content_type"),
    [
        ("/", "no-cache", "text/html"),
        ("/index.html", "no-cache", "text/html"),
        ("/manifest.webmanifest", "no-cache", "application/manifest+json"),
        ("/sw.js", "no-cache", "javascript"),
        ("/assets/index-ABC123.js", _IMMUTABLE, "javascript"),
        ("/icons/icon-192.png", None, "image/png"),
        ("/apple-touch-icon.png", None, "image/png"),
        ("/favicon.svg", None, "image/svg"),
    ],
)
def test_web_shell_is_public_with_correct_cache_headers(
    web_shell_app: Any, asgi_client, path: str, cache_control: str | None, content_type: str
) -> None:
    """Shell/PWA files load without Bearer auth: HTML/manifest/SW revalidate, hashed assets are immutable."""

    async def _run() -> None:
        async with asgi_client(web_shell_app, base_url="http://ara.local") as client:
            for resp in (await client.get(path), await client.head(path)):
                assert resp.status_code == 200, path
                assert content_type in resp.headers.get("content-type", ""), path
                if cache_control is not None:
                    assert resp.headers.get("cache-control") == cache_control, path
                if path == "/sw.js":
                    assert resp.headers.get("service-worker-allowed") == "/"

    asyncio.run(_run())


def test_web_shell_keeps_api_routes_protected_and_assets_revalidate(
    web_shell_app: Any, asgi_client, tmp_path: Path
) -> None:
    """API routes stay Bearer-protected beside the public shell; ETags and missing assets behave."""

    async def _run() -> None:
        async with asgi_client(web_shell_app, base_url="http://ara.local") as client:
            assert "Ara Web" in (await client.get("/")).text
            assert (await client.get("/health")).status_code == 401
            assert (await client.get("/sessions")).status_code == 401

            authed = await client.get("/health", headers={"Authorization": "Bearer tok-123"})
            assert authed.status_code == 200
            health = authed.json()
            assert health["status"] == "ok"
            assert health["workspaceName"] == tmp_path.name
            assert health["workspaceDir"] == str(tmp_path.resolve())
            assert isinstance(health["agentName"], str) and health["agentName"]
            assert "gitBranch" in health

            asset = await client.get("/assets/index-ABC123.js")
            etag = asset.headers.get("etag")
            assert etag
            not_modified = await client.get("/assets/index-ABC123.js", headers={"If-None-Match": etag})
            assert not_modified.status_code == 304
            assert not_modified.headers.get("cache-control") == _IMMUTABLE

            missing = await client.get("/assets/index-MISSING.js")
            assert missing.status_code == 404
            assert "immutable" not in (missing.headers.get("cache-control") or "")

    asyncio.run(_run())
