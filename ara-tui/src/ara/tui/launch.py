"""CLI launcher entrypoint (`launch_tui`) for `ara` / `ara tui`."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, cast

from ara.settings import get_settings, load_dotenv_into_environ
from ara.telemetry import configure_telemetry, shutdown_telemetry
from ara.tui.transport import AGUITransport, HttpAGUITransport, InProcessAGUITransport
from ara.tui.transport.protocol import CanvasLayoutMode

if TYPE_CHECKING:
    from pydantic_ai_harness.permissions import PermissionMode

VALID_PERMISSION_MODES: tuple[PermissionMode, ...] = ("full", "auto", "read-only")


def launch_tui(
    *,
    agent_name: str | None = None,
    model_override: str | None = None,
    url: str | None = None,
    token: str | None = None,
    permission_mode: str | None = None,
    initial_prompt: str | None = None,
    continue_session: bool = False,
    resume_session: str | None = None,
    layout: CanvasLayoutMode | None = None,
) -> None:
    """Entrypoint invoked by `ara` / `ara tui`."""
    from ara.tui.app import AraTuiApp

    load_dotenv_into_environ()
    os.environ["PYDANTIC_AI_NO_BANNER"] = "1"

    settings = get_settings()
    tui_cfg = settings.tui
    resolved_agent = agent_name or settings.agent
    resolved_url = url or tui_cfg.url
    resolved_token = (
        token
        if token is not None
        else (tui_cfg.token.get_secret_value() if tui_cfg.token else None)
    )
    raw_mode = permission_mode or tui_cfg.permission_mode
    if raw_mode not in VALID_PERMISSION_MODES:
        raise ValueError(
            f"Invalid permission mode {raw_mode!r}; expected full, auto, or read-only."
        )
    resolved_mode = cast("PermissionMode", raw_mode)

    workspace_dir = Path.cwd().resolve()
    configure_telemetry(
        service_name="ara-tui" if resolved_url else "ara",
        settings=settings.telemetry,
    )
    try:
        if resolved_url:
            transport: AGUITransport = HttpAGUITransport(resolved_url, token=resolved_token)
        else:
            from ara.core.projects import ProjectRegistry
            from ara.main import load_bound_agent
            from ara.packages import resolve_agent_spec
            from ara.state_paths import migrate_legacy_dbs, resolve_project_state_layout

            spec_path = resolve_agent_spec(resolved_agent, workspace_dir=workspace_dir)
            selected_model = model_override or settings.model
            state_layout = resolve_project_state_layout(workspace_dir)
            project_mode = ProjectRegistry().mode_for_workspace(workspace_dir)
            migrate_legacy_dbs(workspace_dir, state_layout)
            agent = load_bound_agent(
                spec_path,
                workspace_dir=workspace_dir,
                state_dir=state_layout.state_dir,
                mode=project_mode,
                model=selected_model,
            )
            transport = InProcessAGUITransport(
                agent,
                model=selected_model,
                workspace_dir=workspace_dir,
                permission_mode=resolved_mode,
                enable_persistence=True,
                project_mode=project_mode,
                state_dir=state_layout.state_dir,
                default_agent_spec_path=spec_path,
            )

        app = AraTuiApp(
            transport,
            workspace_dir=workspace_dir,
            expand_tools=tui_cfg.expand_tools,
            show_thinking=tui_cfg.show_thinking,
            permission_mode=resolved_mode,
            theme_name=tui_cfg.theme,
            initial_prompt=initial_prompt,
            continue_session=continue_session,
            resume_session=resume_session,
            layout=layout or tui_cfg.layout,
        )
        app.run()
    finally:
        shutdown_telemetry()
