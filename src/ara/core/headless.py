"""UI-framework-free headless streaming runner for `ara run` (scripts & pipes)."""

from __future__ import annotations

import os
import sys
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

    async for ev in runtime.stream_run(prompt):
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
                err.write("Interactive question cannot be answered in headless mode (cancelled).\n")
                err.flush()
            continue

        if json_events:
            out.write(ev.model_dump_json(by_alias=True, exclude_none=True) + "\n")
            out.flush()
            if isinstance(ev, RunErrorEvent):
                exit_code = 1
            elif isinstance(ev, RunFinishedEvent):
                if isinstance(ev.outcome, RunFinishedCancelledOutcome):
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
            case ActivitySnapshotEvent(activity_type="a2ui", content=content):
                title = content.get("title") if isinstance(content, dict) else None
                if title:
                    err.write(f"◈ {title}\n")
                    err.flush()
            case CustomEvent(name=name, value=value) if name == NOTICE_EVENT_NAME and isinstance(value, dict):
                text = str(value.get("text") or "").strip()
                if text:
                    err.write(f"· {text}\n")
                    err.flush()
            case RunErrorEvent(message=message):
                err.write(f"Error: {message}\n")
                err.flush()
                exit_code = 1
            case RunFinishedEvent(outcome=outcome):
                if isinstance(outcome, RunFinishedCancelledOutcome):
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

    if not json_events and wrote_text:
        out.write("\n")
        out.flush()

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
    from ara._shims.main._spec import AGENTS_DIR
    from ara.main import load_agent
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

    spec_path = AGENTS_DIR / f"{resolved_agent}.yaml"
    if not spec_path.is_file():
        raise FileNotFoundError(f"Agent spec not found: {spec_path}")

    selected_model = model_override or settings.model
    agent: Any = load_agent(spec_path, model=selected_model)
    runtime = AraRuntime(
        agent,
        model=selected_model,
        workspace_dir=(workspace_dir or Path.cwd()).resolve(),
        permission_mode=cast(PermissionMode, raw_mode),
        session_store=session_store,
        enable_persistence=True,
        enable_ask_user=False,
    )
    try:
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
        await runtime.aclose()
