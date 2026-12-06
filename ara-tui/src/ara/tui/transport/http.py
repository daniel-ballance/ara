"""HTTP SSE AG-UI 1.0 client transport via `httpx2`."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlencode, urljoin
from uuid import uuid4

from ag_ui.core import (
    BaseEvent, InputContent, MessagesSnapshotEvent, RunAgentInput,
    RunFinishedCancelledOutcome, RunFinishedEvent, UserMessage,
)
from pydantic_core import to_json

from ara.core import (
    CommandSpec, InterruptDecision, ModelChoice, PluginSummary,
    ReloadResult, SessionSummary, StatusChip, build_resume_entries,
)
from ara.core.attachments import UserMessageContent
from ara.providers._http import create_async_http_client
from ara.telemetry import inject_trace_headers
from ara.tui.transport.protocol import UnsubscribeFn
from ara.tui.transport.sse import iter_sse_events, listen_background_events, stream_sse_post

if TYPE_CHECKING:
    from pydantic_ai_harness.permissions import PermissionMode

logger = logging.getLogger("ara.tui.transport")


def _dump_json(payload: Any) -> str:
    return to_json(payload).decode("utf-8")


def _utc_iso_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class HttpAGUITransport:
    """Connect `ara-tui` to `ara serve` or any external AG-UI 1.0 HTTP SSE endpoint via `httpx2`."""

    def __init__(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        token: str | None = None,
        thread_id: str | None = None,
        client: Any | None = None,
    ) -> None:
        self._url = url
        self._base_url = url.rsplit("/", 1)[0] + "/" if "/" in url else url
        self._headers = dict(headers or {})
        if token and not any(k.lower() == "authorization" for k in self._headers):
            self._headers["Authorization"] = f"Bearer {token}"
        self._thread_id = thread_id or str(uuid4())
        self._messages: list[Any] = []
        self._owns_client = client is None
        self._client = client if client is not None else create_async_http_client(timeout=None)
        self._active_task: asyncio.Task[None] | None = None
        self._active_request: tuple[asyncio.Event, str, str] | None = None
        self._bg_events_task: asyncio.Task[None] | None = None
        self._aux_tasks: set[asyncio.Task[Any]] = set()
        self._agent_name: str | None = None
        self._remote_model: str | None = None
        self._remote_model_display_name: str | None = None
        self._remote_reasoning_effort: str | None = None
        self._remote_permission_mode: PermissionMode = "auto"
        self._remote_context_window: int | None = None
        self._remote_read_only: bool = False
        self._remote_commands: list[CommandSpec] = []
        self._remote_plugins: list[PluginSummary] = []
        self._remote_chips: list[StatusChip] = []
        self._remote_surfaces: dict[str, Any] | None = None

    @property
    def thread_id(self) -> str: return self._thread_id
    @property
    def agent_name(self) -> str | None: return self._agent_name
    @agent_name.setter
    def agent_name(self, value: str | None) -> None: self._agent_name = value
    @property
    def model_label(self) -> str: return self._remote_model or f"remote:{self._url}"
    @property
    def model_display_name(self) -> str | None: return self._remote_model_display_name
    @property
    def reasoning_effort(self) -> str | None: return self._remote_reasoning_effort
    @property
    def permission_mode(self) -> PermissionMode: return self._remote_permission_mode
    @property
    def context_window(self) -> int | None: return self._remote_context_window
    @property
    def is_read_only_agent(self) -> bool: return self._remote_read_only
    @property
    def is_remote(self) -> bool: return True

    def _apply_model_metadata(self, data: dict[str, Any], *, clear_context_window: bool = False) -> None:
        if isinstance(data.get("model"), str):
            self._remote_model = data["model"]
        if isinstance(data.get("modelDisplayName"), str):
            self._remote_model_display_name = data["modelDisplayName"]
        if "reasoningEffort" in data:
            eff = data.get("reasoningEffort")
            self._remote_reasoning_effort = eff if isinstance(eff, str) else None
        ctx_win = data.get("contextWindow")
        if isinstance(ctx_win, int):
            self._remote_context_window = ctx_win
        elif clear_context_window:
            self._remote_context_window = None

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        error_label: str = "Remote request",
        ok_statuses: tuple[int, ...] = (200,),
        trace: bool = True,
    ) -> Any:
        headers = dict(self._headers)
        kwargs: dict[str, Any] = {}
        if payload is not None:
            headers["Content-Type"] = "application/json"
            kwargs["content"] = _dump_json(payload)
        if trace:
            inject_trace_headers(headers)
        resp = await self._client.request(method, urljoin(self._base_url, path), headers=headers, **kwargs)
        if resp.status_code not in ok_statuses:
            raise ValueError(f"{error_label} failed (HTTP {resp.status_code}): {resp.text}")
        return resp.json()

    async def _get_json(self, path: str, *, raise_for_status: bool = False) -> Any | None:
        try:
            resp = await self._client.get(urljoin(self._base_url, path), headers=self._headers)
        except Exception:
            if raise_for_status:
                raise
            return None
        if raise_for_status:
            resp.raise_for_status()
        elif resp.status_code != 200:
            return None
        try:
            return resp.json()
        except Exception:
            return None

    async def sync_metadata(self) -> None:
        """Best-effort fetch of `/health` from `ara serve` (silently skipped for generic AG-UI servers)."""
        data = await self._get_json("health")
        if not isinstance(data, dict):
            return
        if isinstance(data.get("agentName"), str):
            self._agent_name = data["agentName"]
        if isinstance(data.get("isReadOnlyAgent"), bool):
            self._remote_read_only = data["isReadOnlyAgent"]
        self._apply_model_metadata(data)
        self.apply_runtime_settings(data)
        self._remote_commands = [
            CommandSpec.model_validate(c) for c in (data.get("commands") or []) if isinstance(c, dict)
        ]
        self._remote_plugins = [
            PluginSummary.model_validate(p) for p in (data.get("plugins") or []) if isinstance(p, dict)
        ]
        self._remote_chips = [
            StatusChip.model_validate(c) for c in (data.get("statusChips") or []) if isinstance(c, dict)
        ]

    def apply_runtime_settings(self, settings: Any) -> None:
        if not isinstance(settings, dict):
            return
        if "reasoningEffort" in settings:
            eff = settings.get("reasoningEffort")
            self._remote_reasoning_effort = eff if isinstance(eff, str) else None
        mode = settings.get("permissionMode")
        if mode in ("auto", "full", "read-only"):
            self._remote_permission_mode = mode

    def list_commands(self) -> list[CommandSpec]: return list(self._remote_commands)
    def describe_plugins(self) -> list[PluginSummary]: return list(self._remote_plugins)
    def status_chips(self) -> list[StatusChip]: return list(self._remote_chips)
    def set_model(self, model_ref: str) -> str:
        raise ValueError("Use `switch_model()` for remote AG-UI endpoints.")
    def pop_next_queued(self) -> UserMessageContent | None: return None
    async def start(self) -> None: return None
    def reset(self) -> None:
        self._messages.clear()
        self._thread_id = str(uuid4())

    async def switch_model(self, model_ref: str) -> str:
        data = await self._request_json(
            "POST", "model", payload={"model": model_ref}, error_label="Remote model switch"
        )
        self._apply_model_metadata(data, clear_context_window=True)
        return self.model_label

    async def switch_reasoning_effort(self, effort: str | None) -> str | None:
        data = await self._request_json(
            "POST", "reasoning", payload={"effort": effort}, error_label="Remote reasoning effort update"
        )
        eff = data.get("reasoningEffort")
        self._remote_reasoning_effort = eff if isinstance(eff, str) else None
        return self._remote_reasoning_effort

    async def switch_permission_mode(self, mode: PermissionMode) -> PermissionMode:
        data = await self._request_json(
            "POST", "permission-mode", payload={"mode": mode}, error_label="Remote permission mode update"
        )
        updated = data.get("permissionMode")
        if updated in ("auto", "full", "read-only"):
            self._remote_permission_mode = updated
        return self._remote_permission_mode

    async def discover_models(self) -> list[ModelChoice]:
        data = await self._get_json("models")
        if not isinstance(data, dict):
            return []
        return [ModelChoice.model_validate(item) for item in (data.get("models") or []) if isinstance(item, dict)]

    async def list_sessions(
        self, *, all_workspaces: bool = False, query: str | None = None, limit: int = 50
    ) -> list[SessionSummary]:
        params = {k: v for k, v in (("all", "true" if all_workspaces else ""), ("query", (query or "").strip())) if v}
        data = await self._get_json(f"sessions?{urlencode(params)}" if params else "sessions", raise_for_status=True)
        return [
            SessionSummary.model_validate(item) for item in ((data or {}).get("sessions") or []) if isinstance(item, dict)
        ][:limit]

    def _apply_session_transition(self, data: dict[str, Any]) -> tuple[SessionSummary, MessagesSnapshotEvent]:
        summary = SessionSummary.model_validate(data["summary"])
        snapshot = MessagesSnapshotEvent.model_validate(data["snapshot"])
        self._apply_model_metadata(data)
        self._thread_id = summary.session_id
        self._messages[:] = list(snapshot.messages)
        self._remote_surfaces = data.get("surfaces") if isinstance(data.get("surfaces"), dict) else None
        return summary, snapshot

    async def fork_session(
        self, *, title: str | None = None, turn_index: int | None = None
    ) -> tuple[SessionSummary, MessagesSnapshotEvent]:
        payload: dict[str, Any] = {"session_id": self._thread_id}
        if title:
            payload["title"] = title
        if turn_index is not None:
            payload["turn_index"] = turn_index
        data = await self._request_json("POST", "sessions/fork", payload=payload, error_label="Remote fork")
        return self._apply_session_transition(data)

    async def delete_session(self, session_id: str) -> bool:
        resp = await self._client.delete(
            urljoin(self._base_url, f"sessions/{quote(session_id, safe='')}"), headers=self._headers
        )
        return resp.status_code == 200

    async def resume_session(self, session_id: str) -> tuple[SessionSummary, MessagesSnapshotEvent]:
        data = await self._request_json(
            "POST", f"sessions/{quote(session_id, safe='')}/resume", error_label="Remote resume"
        )
        return self._apply_session_transition(data)

    async def resume_latest(
        self, *, all_workspaces: bool = False
    ) -> tuple[SessionSummary, MessagesSnapshotEvent] | None:
        sessions = await self.list_sessions(all_workspaces=all_workspaces, limit=1)
        return await self.resume_session(sessions[0].session_id) if sessions else None

    async def get_surfaces(self) -> dict[str, Any] | None:
        if self._remote_surfaces is not None:
            cached, self._remote_surfaces = self._remote_surfaces, None
            return cached
        data = await self._get_json(f"threads/{quote(self._thread_id, safe='')}/surfaces")
        return data if isinstance(data, dict) else None

    async def promote_surface(self, instance_id: str) -> dict[str, Any] | None:
        tid, iid = quote(self._thread_id, safe=""), quote(instance_id, safe="")
        data = await self._request_json(
            "POST", f"threads/{tid}/surfaces/{iid}/promote", payload={}, error_label="Promote", trace=False
        )
        return data.get("commit") if isinstance(data, dict) else None

    async def arrange_canvas(self, order: list[str]) -> dict[str, Any] | None:
        tid = quote(self._thread_id, safe="")
        data = await self._request_json(
            "POST", f"threads/{tid}/surfaces/arrange", payload={"order": order}, error_label="Arrange", trace=False
        )
        return data.get("commit") if isinstance(data, dict) else None

    async def dismiss_surface(self, instance_id: str) -> dict[str, Any] | None:
        tid, iid = quote(self._thread_id, safe=""), quote(instance_id, safe="")
        data = await self._request_json(
            "DELETE", f"threads/{tid}/surfaces/{iid}", error_label="Dismiss", trace=False
        )
        return data.get("commit") if isinstance(data, dict) else None

    async def trigger_surface_action(
        self, instance_id: str, surface_id: str, action_id: str, *, label: str = "",
        payload: dict[str, Any] | None = None, data_model: dict[str, Any] | None = None,
        source_component_id: str = "root", timestamp: str | None = None, user_message: str | None = None,
    ) -> dict[str, Any]:
        action_obj: dict[str, Any] = {
            "name": action_id, "surfaceId": surface_id, "sourceComponentId": source_component_id,
            "timestamp": timestamp or _utc_iso_now(), "context": dict(payload or {}),
            **({"userMessage": user_message} if user_message else {}),
        }
        req_payload: dict[str, Any] = {
            "instanceId": instance_id, "surfaceId": surface_id, "action": action_obj,
            "actionId": action_id, "label": label or user_message or action_id,
            "payload": payload or {}, "startRun": False,
            **({"dataModel": data_model} if data_model is not None else {}),
        }
        return await self._request_json(
            "POST", f"threads/{quote(self._thread_id, safe='')}/surface-action",
            payload=req_payload, error_label="Surface action", trace=False,
        )

    async def enqueue_prompt(
        self, text: str = "", *, kind: str = "steer", content: Sequence[InputContent] | None = None
    ) -> Any:
        payload: dict[str, Any] = {"text": text, "kind": "steer" if kind == "steer" else "followUp"}
        if content:
            payload["content"] = [
                p.model_dump(mode="json", by_alias=True, exclude_none=True) for p in content
            ]
        data = await self._request_json(
            "POST",
            f"threads/{quote(self._thread_id, safe='')}/queue",
            payload=payload,
            error_label="Remote queue",
            ok_statuses=(200, 201),
        )
        return data.get("entry")

    async def list_turns(self) -> list[Any]:
        from ara.core.sessions import TurnNode

        data = await self._get_json(f"threads/{quote(self._thread_id, safe='')}/turns", raise_for_status=True)
        return [TurnNode.model_validate(t) for t in (data.get("turns") if isinstance(data, dict) else []) or ()]

    async def compact(self, *, focus: str | None = None) -> tuple[Any, MessagesSnapshotEvent]:
        from ara.core.session import CompactResult

        data = await self._request_json(
            "POST",
            f"threads/{quote(self._thread_id, safe='')}/compact",
            payload={"focus": focus} if focus else {},
            error_label="Remote compact",
        )
        res = CompactResult.model_validate(data["result"])
        snap = MessagesSnapshotEvent.model_validate(data["snapshot"])
        self._messages[:] = list(snap.messages)
        return res, snap

    async def export_transcript(self, *, fmt: str = "html") -> tuple[str, str, str]:
        chosen = "jsonl" if fmt == "jsonl" else "html"
        resp = await self._client.get(
            urljoin(self._base_url, f"threads/{quote(self._thread_id, safe='')}/export?format={chosen}"),
            headers=self._headers,
        )
        if resp.status_code != 200:
            raise ValueError(f"Remote export failed (HTTP {resp.status_code}): {resp.text}")
        return (
            resp.text,
            resp.headers.get("content-type", "text/html; charset=utf-8"),
            f"ara-{self._thread_id[:12]}.{chosen}",
        )

    def cancel(self) -> None:
        if self._active_task is None or self._active_task.done() or self._active_request is None:
            return
        reader = self._active_task
        started, thread_id, run_id = self._active_request

        async def _cancel_remote() -> None:
            ready = asyncio.create_task(started.wait())
            try:
                await asyncio.wait({ready, reader}, return_when=asyncio.FIRST_COMPLETED)
                if reader.done():
                    return
                resp = await self._client.post(
                    urljoin(self._base_url, f"threads/{quote(thread_id, safe='')}/cancel"),
                    params={"runId": run_id},
                    headers=self._headers,
                )
                if resp.status_code in (404, 405):
                    reader.cancel()
                else:
                    resp.raise_for_status()
            finally:
                ready.cancel()
                await asyncio.gather(ready, return_exceptions=True)

        task = asyncio.create_task(_cancel_remote(), name="ara-tui-cancel-remote")
        self._aux_tasks.add(task)
        task.add_done_callback(self._aux_tasks.discard)
        task.add_done_callback(lambda done: None if done.cancelled() else done.exception())

    async def submit_ask_user_answer(
        self, request_id: str, answers: dict[str, list[str]],
        custom_answers: dict[str, str] | None = None, *, cancelled: bool = False,
    ) -> tuple[bool, int, str]:
        """POST an interactive `AskUser` / MCP elicitation answer to `ara serve`."""
        body = _dump_json({"answers": answers, "custom_answers": custom_answers or {}, "cancelled": cancelled})
        headers = {"Content-Type": "application/json", **self._headers}
        inject_trace_headers(headers)
        resp = await asyncio.wait_for(
            self._client.post(urljoin(self._base_url, f"ask-user/{quote(request_id, safe='')}"), content=body, headers=headers),
            timeout=15.0,
        )
        return (True, 200, "") if resp.status_code == 200 else (False, resp.status_code, resp.text.strip()[:240])

    def answer_ask_user(
        self, request_id: str, answers: dict[str, list[str]],
        custom_answers: dict[str, str] | None = None, *, cancelled: bool = False,
    ) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(
            self.submit_ask_user_answer(request_id, answers, custom_answers, cancelled=cancelled),
            name=f"ara-tui-ask-user-{request_id[:8]}",
        )
        self._aux_tasks.add(task)

        def _on_done(t: asyncio.Task[tuple[bool, int, str]]) -> None:
            self._aux_tasks.discard(t)
            if t.cancelled():
                return
            if (exc := t.exception()) is not None:
                logger.warning("Failed to POST AskUser answer: %s", type(exc).__name__)
            elif not (res := t.result())[0]:
                logger.warning("Remote AskUser answer rejected (HTTP %d)", res[1])

        task.add_done_callback(_on_done)

    async def stream_background_events(self) -> AsyncIterator[BaseEvent]:
        """Consume idle background AG-UI push events (MCP completions, notices, wakeups) from `GET /events`."""
        url = urljoin(self._base_url, f"events?{urlencode({'thread_id': self._thread_id})}")
        headers = {"Accept": "text/event-stream", **self._headers}
        async with self._client.stream("GET", url, headers=headers) as response:
            if response.status_code in (401, 403):
                raise PermissionError(f"Background events unauthorized (HTTP {response.status_code})")
            if response.status_code in (404, 405, 501):
                return
            if response.status_code != 200:
                raise RuntimeError(f"Background events stream failed (HTTP {response.status_code})")
            async for event in iter_sse_events(response):
                yield event

    def subscribe_events(
        self,
        on_event: Callable[[BaseEvent], Any],
        on_wakeup: Callable[[str], Any],
    ) -> UnsubscribeFn:
        task = asyncio.create_task(
            listen_background_events(
                self.stream_background_events,
                get_thread_id=lambda: self._thread_id,
                on_event=on_event,
                on_wakeup=on_wakeup,
            ),
            name="ara-tui-remote-events",
        )
        self._bg_events_task = task

        async def _unsubscribe() -> None:
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            if self._bg_events_task is task:
                self._bg_events_task = None

        return _unsubscribe

    async def reload_plugins(self) -> ReloadResult:
        resp = await self._client.post(urljoin(self._base_url, "reload"), headers=self._headers)
        if resp.status_code != 200:
            raise RuntimeError(f"Remote reload failed (HTTP {resp.status_code})")
        data = resp.json()
        self._remote_commands = [
            CommandSpec.model_validate(c) for c in (data.get("commands") or []) if isinstance(c, dict)
        ]
        self._remote_chips = [
            StatusChip.model_validate(c) for c in (data.get("statusChips") or []) if isinstance(c, dict)
        ]
        await self.sync_metadata()
        return ReloadResult.model_validate(data)

    async def execute_command(self, raw: str) -> AsyncIterator[BaseEvent]:
        body = _dump_json({"command": raw, "threadId": self._thread_id})
        async for ev in self._stream_sse(urljoin(self._base_url, "commands"), body=body, run_id=str(uuid4()), track_as_run=False):
            yield ev

    async def dispatch_action(
        self,
        surface_id: str,
        action_name: str,
        *,
        source_component_id: str = "root",
        timestamp: str | None = None,
        context: dict[str, Any] | None = None,
        user_message: str | None = None,
    ) -> AsyncIterator[BaseEvent]:
        action_obj: dict[str, Any] = {
            "name": action_name,
            "surfaceId": surface_id,
            "sourceComponentId": source_component_id,
            "timestamp": timestamp or _utc_iso_now(),
            "context": dict(context or {}),
        }
        if user_message:
            action_obj["userMessage"] = user_message
        body = _dump_json({"version": "1.0", "action": action_obj, "threadId": self._thread_id})
        async for ev in self._stream_sse(urljoin(self._base_url, "a2ui/action"), body=body, run_id=str(uuid4()), track_as_run=False):
            yield ev

    async def stream_run(
        self,
        prompt: UserMessageContent | None = None,
        *,
        resume: list[InterruptDecision] | None = None,
        forwarded_props: dict[str, Any] | None = None,
    ) -> AsyncIterator[BaseEvent]:
        run_id = str(uuid4())
        history_start = len(self._messages)
        if prompt is not None:
            self._messages.append(UserMessage(id=f"user-{uuid4().hex[:10]}", role="user", content=prompt))
        run_input = RunAgentInput(
            thread_id=self._thread_id,
            run_id=run_id,
            protocol_version="1.0",
            state={},
            messages=list(self._messages),
            tools=[],
            context=[],
            forwarded_props=dict(forwarded_props or {}),
            resume=build_resume_entries(resume) if resume else None,
        )
        body = run_input.model_dump_json(by_alias=True, exclude_none=True)
        completed = False
        try:
            async for ev in self._stream_sse(self._url, body=body, run_id=run_id, track_as_run=True):
                if isinstance(ev, RunFinishedEvent):
                    completed = not isinstance(ev.outcome, RunFinishedCancelledOutcome)
                yield ev
        finally:
            if not completed:
                del self._messages[history_start:]

    async def _stream_sse(
        self, url: str, *, body: str, run_id: str, track_as_run: bool = True
    ) -> AsyncIterator[BaseEvent]:
        def _on_start(task: asyncio.Task[None], started: asyncio.Event) -> None:
            self._active_task = task
            self._active_request = (started, self._thread_id, run_id)

        def _on_end(task: asyncio.Task[None]) -> None:
            if self._active_task is task:
                self._active_task = None
                self._active_request = None

        async for ev in stream_sse_post(
            self._client,
            url,
            body=body,
            base_headers=self._headers,
            thread_id=self._thread_id,
            run_id=run_id,
            messages=self._messages,
            on_task_start=_on_start if track_as_run else None,
            on_task_end=_on_end if track_as_run else None,
        ):
            yield ev

    async def aclose(self) -> None:
        pending: list[asyncio.Task[Any]] = []
        for task in (self._active_task, self._bg_events_task, *list(self._aux_tasks)):
            if task is not None and not task.done():
                task.cancel()
                pending.append(task)
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._active_task = None
        self._active_request = None
        self._bg_events_task = None
        self._aux_tasks.clear()
        if self._owns_client:
            await self._client.aclose()
