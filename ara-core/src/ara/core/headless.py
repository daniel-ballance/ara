"""UI-framework-free headless streaming runner for `ara run` (scripts & pipes)."""

from __future__ import annotations

import logging
import os
import sys
import time
from pathlib import Path
from typing import Any, TextIO, cast

from ag_ui.core import (
    ActivitySnapshotEvent,
    CustomEvent,
    RunErrorEvent,
    RunFinishedCancelledOutcome,
    RunFinishedEvent,
    RunFinishedInterruptOutcome,
    TextMessageChunkEvent,
    TextMessageContentEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)
from pydantic_ai_harness.permissions import PermissionMode

from ara.core.session import ASK_USER_EVENT_NAME, NOTICE_EVENT_NAME, AraRuntime
from ara.core.sessions import SessionStore
from ara.telemetry import (
    configure_telemetry,
    log_event,
    record_span_cancelled,
    record_span_error,
    record_span_input,
    record_span_ok,
    record_span_output,
    shutdown_telemetry,
    start_active_span,
)

logger = logging.getLogger("ara.cli.headless")

_VALID_MODES: tuple[PermissionMode, ...] = ("full", "auto", "read-only")


async def stream_headless_runtime(
    runtime: AraRuntime,
    prompt: str,
    *,
    json_events: bool = False,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Stream one turn from `runtime` to `stdout` (text or AG-UI NDJSON) and return exit code."""
    out = stdout or sys.stdout
    err = stderr or sys.stderr
    wrote_text = False
    exit_code = 0
    started_at = time.monotonic()
    output_chunks: list[str] = []

    with start_active_span(
        "ara.cli.run",
        tracer_name="ara.cli",
        kind="client",
        openinference_kind="CHAIN",
        attributes={
            "ara.interface": "headless",
            "ara.thread_id": runtime.thread_id,
            "session.id": runtime.thread_id,
            "gen_ai.conversation.id": runtime.thread_id,
            "ara.model": runtime.model_label,
            "ara.json_events": json_events,
        },
    ) as span:
        record_span_input(span, prompt)
        log_event(
            logger,
            logging.INFO,
            "Headless run started",
            event="headless.start",
            interface="headless",
            model=runtime.model_label,
        )
        async for ev in runtime.stream_run(prompt):
            if isinstance(ev, (TextMessageContentEvent, TextMessageChunkEvent)) and ev.delta:
                output_chunks.append(ev.delta)
            # Never hang in headless mode if an interactive AskUser/elicitation event fires.
            if (
                isinstance(ev, CustomEvent)
                and ev.name == ASK_USER_EVENT_NAME
                and isinstance(ev.value, dict)
            ):
                req_id = str(ev.value.get("request_id") or "")
                if req_id:
                    runtime.answer_ask_user(req_id, {}, {}, cancelled=True)
                exit_code = 2
                if json_events:
                    out.write(ev.model_dump_json(by_alias=True, exclude_none=True) + "\n")
                    out.flush()
                else:
                    err.write(
                        "Interactive question cannot be answered in headless mode (cancelled).\n"
                    )
                    err.flush()
                continue

            if (
                isinstance(ev, CustomEvent)
                and ev.name == NOTICE_EVENT_NAME
                and isinstance(ev.value, dict)
                and ev.value.get("code") == "approval_unavailable"
            ):
                exit_code = 2

            if json_events:
                out.write(ev.model_dump_json(by_alias=True, exclude_none=True) + "\n")
                out.flush()
                if isinstance(ev, RunErrorEvent):
                    record_span_error(span, ev.message)
                    exit_code = 1
                elif isinstance(ev, RunFinishedEvent):
                    if isinstance(ev.outcome, RunFinishedCancelledOutcome):
                        record_span_cancelled(span)
                        exit_code = 130
                    elif isinstance(ev.outcome, RunFinishedInterruptOutcome):
                        exit_code = 2
                continue

            match ev:
                case TextMessageContentEvent(delta=delta):
                    if delta:
                        out.write(delta)
                        out.flush()
                        wrote_text = True
                case TextMessageChunkEvent(delta=delta):
                    if delta:
                        out.write(delta)
                        out.flush()
                        wrote_text = True
                case ToolCallStartEvent(tool_call_name=name):
                    err.write(f"→ {name}\n")
                    err.flush()
                case ToolCallResultEvent(content=content):
                    preview = " ".join(str(content).split())[:120]
                    if preview:
                        err.write(f"  ✓ {preview}\n")
                        err.flush()
                case ActivitySnapshotEvent(activity_type="a2ui-surface", content=content):
                    from ara.core.a2ui import A2UI_OPERATIONS_KEY, extract_surface_summary

                    ops = content.get(A2UI_OPERATIONS_KEY) if isinstance(content, dict) else None
                    title = extract_surface_summary(ops) if isinstance(ops, list) else None
                    if title:
                        err.write(f"◈ {title}\n")
                        err.flush()
                case CustomEvent(name=name, value=value) if name == NOTICE_EVENT_NAME and isinstance(value, dict):
                    text = str(value.get("text") or "").strip()
                    if text:
                        err.write(f"· {text}\n")
                        err.flush()
                case RunErrorEvent(message=message):
                    record_span_error(span, message)
                    err.write(f"Error: {message}\n")
                    err.flush()
                    exit_code = 1
                case RunFinishedEvent(outcome=outcome):
                    if isinstance(outcome, RunFinishedCancelledOutcome):
                        record_span_cancelled(span)
                        err.write("Cancelled.\n")
                        err.flush()
                        exit_code = 130
                    elif isinstance(outcome, RunFinishedInterruptOutcome) and outcome.interrupts:
                        msg = outcome.interrupts[0].message or "Tool approval required"
                        err.write(
                            f"Approval required in headless mode: {msg}\n"
                            "Re-run with `--permission-mode full` or run interactively with `ara`.\n"
                        )
                        err.flush()
                        exit_code = 2

        if output_chunks:
            record_span_output(span, "".join(output_chunks))

        if not json_events and wrote_text:
            out.write("\n")
            out.flush()

        duration_ms = int((time.monotonic() - started_at) * 1000)
        elapsed_label = f"{duration_ms / 1000:.1f}s" if duration_ms >= 1000 else f"{duration_ms}ms"
        if exit_code == 0:
            record_span_ok(span)
        outcome_label = "ok" if exit_code == 0 else ("cancelled" if exit_code == 130 else "error")
        log_event(
            logger,
            logging.INFO,
            f"Headless run finished ({outcome_label}, {runtime.model_label}, {elapsed_label})",
            event="headless.finish",
            interface="headless",
            model=runtime.model_label,
            duration_ms=duration_ms,
            outcome=outcome_label,
        )
        return exit_code


async def run_headless(
    prompt: str,
    *,
    agent_name: str | None = None,
    model_override: str | None = None,
    permission_mode: str | None = None,
    continue_session: bool = False,
    resume_session: str | None = None,
    json_events: bool = False,
    workspace_dir: Path | None = None,
    session_store: SessionStore | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Load an Ara agent into `AraRuntime`, optionally resume, and stream one headless run."""
    from ara.main import load_bound_agent
    from ara.core.projects import ProjectRegistry
    from ara.state_paths import migrate_legacy_dbs, resolve_project_state_layout
    from ara.packages import resolve_agent_spec
    from ara.settings import get_settings, load_dotenv_into_environ

    load_dotenv_into_environ()
    os.environ["PYDANTIC_AI_NO_BANNER"] = "1"

    settings = get_settings()
    resolved_agent = agent_name or settings.agent
    raw_mode = permission_mode or settings.tui.permission_mode
    if raw_mode not in _VALID_MODES:
        raise ValueError(
            f"Invalid permission mode {raw_mode!r}; expected full, auto, or read-only."
        )

    ws_root = (workspace_dir or Path.cwd()).resolve()
    spec_path = resolve_agent_spec(resolved_agent, workspace_dir=ws_root)

    configure_telemetry(service_name="ara-cli", settings=settings.telemetry)
    runtime: AraRuntime | None = None
    try:
        selected_model = model_override or settings.model
        layout = resolve_project_state_layout(ws_root)
        project_mode = ProjectRegistry().mode_for_workspace(ws_root)
        migrate_legacy_dbs(ws_root, layout)
        agent = load_bound_agent(
            spec_path, workspace_dir=ws_root, state_dir=layout.state_dir,
            mode=project_mode, model=selected_model,
        )
        runtime = AraRuntime(
            agent,
            model=selected_model,
            workspace_dir=ws_root,
            permission_mode=cast(PermissionMode, raw_mode),
            session_store=session_store,
            enable_persistence=True,
            project_mode=project_mode, state_dir=layout.state_dir,
            default_agent_spec_path=spec_path,
            enable_ask_user=False,
        )
        if resume_session:
            runtime.resume_session(resume_session, restore_model=(model_override is None))
        elif continue_session:
            runtime.resume_latest(restore_model=(model_override is None))
        return await stream_headless_runtime(
            runtime,
            prompt,
            json_events=json_events,
            stdout=stdout,
            stderr=stderr,
        )
    finally:
        if runtime is not None:
            await runtime.aclose()
        shutdown_telemetry()
