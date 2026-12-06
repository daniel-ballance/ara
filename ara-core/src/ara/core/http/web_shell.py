"""Built `ara-web` static bundle discovery and PWA shell routes (`/`, `/assets`, icons, `sw.js`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import FileResponse, Response
from starlette.routing import BaseRoute, Mount, Route
from starlette.staticfiles import StaticFiles


# `ara-core/src/ara/core/http/web_shell.py` -> repo root is `parents[5]`.
_REPO_ROOT_DEPTH = 5


def resolve_web_dir(explicit: Path | None = None) -> Path | None:
    """Locate a built `ara-web` static bundle (`index.html`), if present."""
    candidates: list[Path] = []
    if explicit is not None:
        candidates.append(explicit.expanduser().resolve())
    else:
        resolved = Path(__file__).resolve()
        if len(resolved.parents) > _REPO_ROOT_DEPTH:
            candidates.append(resolved.parents[_REPO_ROOT_DEPTH] / "ara-web" / "dist")
    for candidate in candidates:
        if (candidate / "index.html").is_file():
            return candidate
    return None


class _ImmutableStaticFiles(StaticFiles):
    """StaticFiles mount setting immutable caching on Vite content-hashed `/assets/*`."""

    async def get_response(self, path: str, scope: Any) -> Response:
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


def _is_public_web_shell_path(path: str) -> bool:
    """Static UI shell paths served before the browser submits a Bearer token."""
    return (
        path
        in (
            "/",
            "/index.html",
            "/favicon.ico",
            "/favicon.svg",
            "/apple-touch-icon.png",
            "/manifest.webmanifest",
            "/sw.js",
        )
        or path.startswith("/assets/")
        or path.startswith("/icons/")
    )


# Backwards-compatible private alias.
_resolve_web_dir = resolve_web_dir


def _file_route(path: str, file: Path, *, media_type: str, headers: dict[str, str] | None = None) -> Route:
    async def endpoint(_request: Request) -> FileResponse:
        return FileResponse(file, media_type=media_type, headers=headers)

    return Route(path, endpoint, methods=["GET", "HEAD"])


def build_web_shell_routes(web_dir: Path) -> list[BaseRoute]:
    """Serve `index.html`, PWA manifest/service worker, icons, and hashed `/assets` from `web_dir`."""
    no_cache = {"Cache-Control": "no-cache"}
    index_html = web_dir / "index.html"
    routes: list[BaseRoute] = [
        _file_route("/", index_html, media_type="text/html; charset=utf-8", headers=no_cache),
        _file_route("/index.html", index_html, media_type="text/html; charset=utf-8", headers=no_cache),
    ]
    manifest_file = web_dir / "manifest.webmanifest"
    if manifest_file.is_file():
        routes.append(
            _file_route(
                "/manifest.webmanifest", manifest_file,
                media_type="application/manifest+json; charset=utf-8", headers=no_cache,
            )
        )
    sw_file = web_dir / "sw.js"
    if sw_file.is_file():
        routes.append(
            _file_route(
                "/sw.js", sw_file, media_type="application/javascript; charset=utf-8",
                headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
            )
        )
    icons_dir = web_dir / "icons"
    if icons_dir.is_dir():
        routes.append(Mount("/icons", app=StaticFiles(directory=str(icons_dir)), name="web-icons"))
        favicon_svg = icons_dir / "favicon.svg"
        if favicon_svg.is_file():
            routes.append(_file_route("/favicon.svg", favicon_svg, media_type="image/svg+xml"))
        apple_icon = icons_dir / "apple-touch-icon.png"
        if apple_icon.is_file():
            routes.append(_file_route("/apple-touch-icon.png", apple_icon, media_type="image/png"))
    assets_dir = web_dir / "assets"
    if assets_dir.is_dir():
        routes.append(
            Mount("/assets", app=_ImmutableStaticFiles(directory=str(assets_dir)), name="web-assets")
        )
    return routes
