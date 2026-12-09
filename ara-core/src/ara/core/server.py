"""Minimal Starlette AG-UI 1.0 HTTP SSE server exposing `AraRuntime` (`ara serve`).

This module only assembles the app: each route group lives in `ara.core.http`
(`routes_runtime`, `routes_agui`, `routes_extensions`, `routes_sessions`,
`routes_threads`, `routes_canvas`, `routes_projects`, `web_shell`) and the ASGI
middleware stack in `ara.core.http.middleware`.
"""

from __future__ import annotations

import asyncio
import ipaddress
import sys
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from starlette.applications import Starlette
from starlette.middleware.cors import CORSMiddleware
from starlette.routing import BaseRoute

from ara.core.http.common import ServerContext
from ara.core.http.middleware import (
    _BearerAuthMiddleware,
    _PrimaryProjectPrefixStripper,
    drain_admission_middleware,
    owned_threads_middleware,
)
from ara.core.http.routes_agui import build_agui_routes
from ara.core.http.routes_canvas import build_canvas_routes
from ara.core.http.routes_extensions import build_extension_routes
from ara.core.http.routes_runtime import build_drain_route, build_runtime_routes
from ara.core.http.routes_sessions import build_session_routes
from ara.core.http.routes_threads import build_thread_routes
from ara.core.http.routes_ui import build_ui_capability_routes
from ara.core.http.web_shell import _resolve_web_dir, build_web_shell_routes, resolve_web_dir
from ara.core.session import AraRuntime
from ara.telemetry import (
    OTelASGIMiddleware,
    configure_telemetry,
    flush_telemetry,
    shutdown_telemetry,
)

__all__ = [
    "_resolve_web_dir",
    "create_agui_app",
    "resolve_web_dir",
    "serve_agui",
]


def _is_loopback_host(host: str) -> bool:
    cleaned = host.strip().rstrip(".").lower()
    if cleaned in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


def create_agui_app(
    runtime: AraRuntime,
    *,
    auth_token: str | None = None,
    cors_origins: Sequence[str] | None = None,
    events_keepalive_seconds: float = 15.0,
    web_dir: Path | None = None,
    serve_web: bool = True,
    hub: Any | None = None,
    bot_service: Any | None = None,
    child_worker: bool = False,
) -> Any:
    """Create a Starlette ASGI app serving `runtime` with optional Bearer auth, CORS, Hub, and OTel."""
    from ara.core.assets import WebAssetIndex

    ctx = ServerContext(
        runtime=runtime,
        hub=hub,
        shutdown_event=asyncio.Event(),
        events_keepalive_seconds=events_keepalive_seconds,
        has_server_token=bool(auth_token),
        bot_service=bot_service,
    )
    asset_index = WebAssetIndex(
        runtime.workspace_dir,
        allow_extensions=runtime.allow_extensions,
        load_packages=runtime.plugins.load_entry_points,
    )

    def _refresh_assets(_result: Any = None) -> None:
        asset_index.refresh()

    runtime.add_reload_listener(_refresh_assets)

    @asynccontextmanager
    async def _lifespan(_app: Starlette) -> AsyncIterator[None]:
        await runtime.start()
        if hub is not None:
            hub.start()
        if bot_service is not None:
            bot_service.start()
        try:
            yield
        finally:
            ctx.shutdown_event.set()
            runtime.remove_reload_listener(_refresh_assets)
            if bot_service is not None:
                await bot_service.close()
            if hub is not None:
                await hub.aclose()
            await runtime.aclose()
            flush_telemetry()

    routes: list[BaseRoute] = [
        *build_runtime_routes(ctx, asset_index=asset_index),
        *build_agui_routes(ctx),
        *build_extension_routes(ctx),
        *build_session_routes(ctx),
        *build_thread_routes(ctx),
        *build_canvas_routes(ctx),
        *build_ui_capability_routes(ctx),
    ]
    if child_worker and auth_token and hub is None:
        routes.append(build_drain_route(ctx))
    if hub is not None:
        from ara.core.http.routes_projects import build_project_routes

        routes.extend(build_project_routes(ctx))
    if bot_service is not None:
        from ara.core.http.routes_bots import build_bot_routes

        routes.extend(build_bot_routes(ctx))
    resolved_web_dir = resolve_web_dir(web_dir) if serve_web else None
    if resolved_web_dir is not None:
        routes.extend(build_web_shell_routes(resolved_web_dir))

    # ASGI stack (outermost last): OTel -> CORS -> Bearer auth -> drain admission
    # -> primary-project prefix stripper -> thread ownership -> Starlette routes.
    app: Any = owned_threads_middleware(Starlette(lifespan=_lifespan, routes=routes), ctx)
    if hub is not None:
        app = _PrimaryProjectPrefixStripper(app, hub.primary_id)
    if child_worker:
        app = drain_admission_middleware(app, ctx)
    resolved_origins = [o.strip() for o in (cors_origins or ()) if o.strip()]
    if auth_token:
        app = _BearerAuthMiddleware(
            app,
            token=auth_token,
            allow_cors_preflight=bool(resolved_origins),
            allow_public_web_shell=resolved_web_dir is not None,
        )
    if resolved_origins:
        app = CORSMiddleware(
            app,
            allow_origins=resolved_origins,
            allow_credentials=False,
            allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "Accept", "Last-Event-ID", "traceparent", "tracestate"],
        )
    wrapped: Any = OTelASGIMiddleware(app)
    wrapped.shutdown_event = ctx.shutdown_event
    return wrapped


def _build_hub_and_bots(
    *,
    workspace_root: Path,
    resolved_agent: str,
    selected_model: str | None,
    raw_mode: str,
    settings: Any,
    registry: Any,
    primary: Any,
    resolved_host: str,
    resolved_port: int,
    resolved_token: str | None,
) -> tuple[Any, Any]:
    from ara.core.bots.hub_service import BotHubService
    from ara.core.hub import ProjectHub

    internal_host = "127.0.0.1" if resolved_host in ("0.0.0.0", "::", "") else resolved_host
    bot_service = BotHubService(
        public_base_url=settings.server.public_base_url,
        hub_internal_url=f"http://{internal_host}:{resolved_port}",
        hub_auth_token=resolved_token,
        trust_tailscale_headers=settings.server.trust_tailscale_headers,
        allow_dev_user_header=settings.server.allow_dev_user_header,
    )
    hub = ProjectHub(
        primary_workspace=workspace_root,
        primary_agent=resolved_agent,
        primary_model=selected_model,
        primary_permission_mode=raw_mode,
        telemetry_settings=settings.telemetry,
        registry=registry,
        primary_project=primary,
        worker_idle_timeout_seconds=settings.server.worker_idle_timeout_seconds,
        worker_idle_check_interval_seconds=settings.server.worker_idle_check_interval_seconds,
        extra_project_lookup=bot_service.lookup_hub_project,
        worker_spawn_hook=bot_service.worker_spawn_overrides,
    )
    bot_service.bind_hub(hub)
    return hub, bot_service


def serve_agui(
    *,
    agent_name: str | None = None,
    model_override: str | None = None,
    host: str | None = None,
    port: int | None = None,
    permission_mode: str | None = None,
    token: str | None = None,
    cors_origins: Sequence[str] | None = None,
    serve_web: bool = True,
    enable_hub: bool = True,
    project_mode: Literal["code", "chat"] | None = None,
    project_id: str | None = None,
    chats_worker: bool = False,
) -> None:
    """Load an Ara agent into `AraRuntime` and serve it via Uvicorn on `http://host:port/ag-ui`."""
    import os
    import uvicorn
    from typing import cast
    from pydantic_ai_harness.permissions import PermissionMode

    from ara.main import load_bound_agent
    from ara.core.projects import ProjectRegistry
    from ara.state_paths import resolve_project_state_layout, migrate_legacy_dbs
    from ara.packages import resolve_agent_spec
    from ara.settings import get_settings, load_dotenv_into_environ

    load_dotenv_into_environ()
    os.environ["PYDANTIC_AI_NO_BANNER"] = "1"

    settings = get_settings()
    resolved_agent = agent_name or settings.agent
    resolved_host = host or settings.server.host
    resolved_port = port if port is not None else settings.server.port
    resolved_token = (
        token
        if token is not None
        else (settings.server.token.get_secret_value() if settings.server.token else None)
    )
    resolved_cors = (
        list(cors_origins) if cors_origins is not None else list(settings.server.cors_origins)
    )
    raw_mode = permission_mode or settings.tui.permission_mode
    if raw_mode not in ("full", "auto", "read-only"):
        raise ValueError(f"Invalid permission mode {raw_mode!r}; expected full, auto, or read-only.")

    if not resolved_token and (not _is_loopback_host(resolved_host) or resolved_cors):
        sys.stderr.write(
            f"Warning: starting `ara serve` on {resolved_host!r}"
            f"{' with CORS enabled' if resolved_cors else ''} without "
            "`ARA_SERVER_TOKEN` / `--token` leaves the agent unauthenticated.\n"
        )
        sys.stderr.flush()

    workspace_root = Path.cwd().resolve()
    registry = ProjectRegistry()
    primary = registry.ensure_workspace(workspace_root, agent=resolved_agent) if enable_hub else None
    effective_mode = (
        primary.mode if primary else "chat" if chats_worker
        else project_mode or registry.mode_for_workspace(workspace_root)
    )
    layout = resolve_project_state_layout(workspace_root, chats_worker=chats_worker)
    spec_path = resolve_agent_spec(resolved_agent, workspace_dir=None if chats_worker else workspace_root)
    migrate_legacy_dbs(workspace_root, layout)

    configure_telemetry(service_name="ara-core", settings=settings.telemetry)
    try:
        selected_model = model_override or settings.model
        agent = load_bound_agent(
            spec_path, workspace_dir=workspace_root, state_dir=layout.state_dir,
            mode=effective_mode, model=selected_model,
        )
        runtime = AraRuntime(
            agent,
            model=selected_model,
            workspace_dir=workspace_root,
            permission_mode=cast(PermissionMode, raw_mode),
            enable_persistence=True,
            project_mode=effective_mode, state_dir=layout.state_dir, is_chats_worker=chats_worker,
            default_agent_spec_path=spec_path, default_agent_name=spec_path.stem,
        )
        hub, bot_service = (
            _build_hub_and_bots(
                workspace_root=workspace_root, resolved_agent=resolved_agent,
                selected_model=selected_model, raw_mode=raw_mode, settings=settings,
                registry=registry, primary=primary, resolved_host=resolved_host,
                resolved_port=resolved_port, resolved_token=resolved_token,
            )
            if enable_hub
            else (None, None)
        )
        app = create_agui_app(
            runtime,
            auth_token=resolved_token,
            cors_origins=resolved_cors,
            web_dir=settings.server.web_dir,
            serve_web=serve_web,
            hub=hub,
            bot_service=bot_service,
            child_worker=project_id is not None and not enable_hub,
        )

        class _GracefulSSEServer(uvicorn.Server):
            """Signal open `/events` SSE streams to close immediately on SIGINT/SIGTERM."""

            async def serve(self, sockets=None):
                async def shutdown_on_drain():
                    await app.shutdown_event.wait()
                    self.should_exit = True

                watcher = asyncio.create_task(shutdown_on_drain())
                try:
                    await super().serve(sockets)
                finally:
                    watcher.cancel()
                    await asyncio.gather(watcher, return_exceptions=True)

            def handle_exit(self, sig: int, frame: Any) -> None:
                app.shutdown_event.set()
                super().handle_exit(sig, frame)

        config = uvicorn.Config(
            app,
            host=resolved_host,
            port=resolved_port,
            timeout_graceful_shutdown=3,
        )
        _GracefulSSEServer(config).run()
    finally:
        shutdown_telemetry()
