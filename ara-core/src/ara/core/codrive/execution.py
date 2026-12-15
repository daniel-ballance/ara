"""Human admission and pinned MCP execution for declarative Canvas bindings."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager, ExitStack
from dataclasses import dataclass, replace
from typing import Any, Literal
from uuid import uuid4

from ara.core.a2ui import extract_button_actions
from ara.core.canvas import A2UIPayload, SurfaceRecord, ThreadSurfaceState
from ara.core.canvas.binding_spec import ToolBinding
from ara.core.codrive.activity import CanvasActivityEvent
from ara.core.codrive.args import (
    EXECUTOR_OWNED_PREVIEW_ARGS,
    compact_args_preview,
    normalize_mcp_result,
    overlay_binding_context,
    resolve_binding_args,
    resolve_binding_args_with_taint,
    summarize_tool_result,
)
from ara.core.codrive.mirroring import BindingMirrors
from ara.core.codrive.outcomes import (
    BindingCall,
    BindingOutcomes,
    active_binding,
    apply_binding_outcome,
    settle_cancelled,
)
from ara.core.codrive.policy import (
    ConfirmationScope,
    ConfirmationStore,
    ResolvedMCPToolInfo,
    allows_automatic_binding,
    canonical_args_json,
    should_require_confirmation,
)
from ara.core.modules.audit import AuditLedger
from ara.core.modules.page_state import PageStateStore
from ara.core.modules.policy import AutonomyPolicyController
from ara.core.modules.state import is_module_scope


@dataclass(frozen=True, slots=True)
class _HumanClick:
    thread_id: str
    instance_id: str
    action_id: str
    component_id: str
    label: str
    event_context: Mapping[str, Any] | None
    client_data_model: Mapping[str, Any] | None
    confirmed: bool
    token: str | None
    view_id: str = ""
    plan_digest: str | None = None

    @property
    def confirming(self) -> bool:
        return self.confirmed or self.token is not None


class CanvasToolBindingExecutor:
    def __init__(
        self, *,
        runtime_id: str,
        get_surface_lock: Callable[[str], AbstractAsyncContextManager[Any]],
        get_surface_state: Callable[[str], ThreadSurfaceState],
        commit_surface_state: Callable[..., Awaitable[Any]],
        publish_activity: Callable[[str, CanvasActivityEvent], None],
        resolve_mcp_tool: Callable[[str], Awaitable[ResolvedMCPToolInfo | None]],
        is_workspace_trusted: Callable[[], bool],
        is_open: Callable[[], bool],
        run_monty_handler: Callable[..., Awaitable[Any]] | None = None,
        record_user_event: Callable[[str, str, str], None] | None = None,
        spawn_bg_task: Callable[[Awaitable[Any]], Any] | None = None,
        confirmations: ConfirmationStore | None = None,
        page_states: PageStateStore | None = None,
        autonomy: AutonomyPolicyController | None = None,
        audit_ledger: AuditLedger | None = None,
    ) -> None:
        self._runtime_id = runtime_id
        self._is_workspace_trusted = is_workspace_trusted
        self._resolve = resolve_mcp_tool
        self._publish = publish_activity
        self._record_user_event = record_user_event
        self._confirmations = confirmations if confirmations is not None else ConfirmationStore()
        self._page_states = page_states
        self._autonomy = autonomy
        self._audit = audit_ledger
        self._inflight: set[asyncio.Task[Any]] = set()
        self._outcomes = BindingOutcomes(
            get_surface_lock=get_surface_lock, get_surface_state=get_surface_state,
            commit_surface_state=commit_surface_state, run_handler=run_monty_handler, is_open=is_open,
        )
        self._mirrors = BindingMirrors(
            self._outcomes, publish_activity, spawn_bg_task, self._execute_automatic,
        )

    def clear(self, thread_id: str | None = None) -> None:
        self._confirmations.clear(thread_id)
        self._mirrors.clear(thread_id)
        self._outcomes.clear(thread_id)

    async def hydrate_on_load(self, thread_id: str, instance_ids: list[str] | None = None) -> None:
        await self._mirrors.hydrate_on_load(thread_id, instance_ids)

    async def on_agent_tool_start(self, **kwargs: Any) -> None:
        await self._mirrors.on_agent_tool_start(**kwargs)

    async def on_agent_tool_finish(self, **kwargs: Any) -> None:
        await self._mirrors.on_agent_tool_finish(**kwargs)

    async def _track_call[T](self, operation: Awaitable[T]) -> T:
        task = asyncio.current_task()
        assert task is not None
        self._inflight.add(task)
        try:
            return await operation
        finally:
            self._inflight.discard(task)

    async def drain(self) -> None:
        """Cancel direct calls and wait for their cleanup and MCP lease release."""
        current = asyncio.current_task()
        inflight = self._inflight - {current}
        for task in inflight:
            task.cancel()
        if inflight:
            await asyncio.gather(*inflight, return_exceptions=True)

    def _find_click(self, click: _HumanClick) -> tuple[SurfaceRecord, ToolBinding]:
        if not self._outcomes.is_open():
            raise LookupError("The runtime has closed.")
        live = active_binding(self._outcomes.state(click.thread_id), click.instance_id, click.action_id)
        if live is None:
            raise LookupError(f"Surface {click.instance_id!r} or its action is no longer active.")
        record, binding = live
        assert isinstance(record.payload, A2UIPayload)
        component = click.component_id.split(":", 1)[0]
        if extract_button_actions(record.payload.components).get(component) != click.action_id:
            raise ValueError("Surface action does not match a rendered button.")
        return record, binding

    async def run_automatic_binding(self, thread_id: str, instance_id: str, action_id: str) -> None:
        """Execute a read-only binding directly for visibility-gated subscription refreshes."""
        state = self._outcomes.state(thread_id)
        live = active_binding(state, instance_id, action_id)
        if live is None:
            return
        await self._execute_automatic(thread_id, instance_id, action_id, live[1])

    def _page_context(self, scope_id: str, view_id: str) -> tuple[dict[str, Any], int, Callable[[str], bool] | None]:
        if self._page_states is None or not view_id:
            return {}, 0, None
        snap = self._page_states.get(scope_id, view_id)
        return (
            snap.data,
            snap.page_rev,
            lambda ptr: self._page_states.is_path_tainted(scope_id, view_id, ptr) if self._page_states else False,
        )

    def _check_policy(
        self,
        tool: ResolvedMCPToolInfo,
        args: Mapping[str, Any],
        *,
        scope_id: str = "",
        view_id: str = "",
    ) -> str | None:
        if self._autonomy is None:
            return None
        decision = self._autonomy.evaluate_call(
            server_name=tool.server_name,
            raw_tool_name=tool.raw_tool_name,
            exposed_name=tool.exposed_name,
            args=args,
            read_only=tool.read_only,
            destructive=tool.destructive,
        )
        if decision.action == "deny":
            reason = decision.reason or f"Tool {tool.exposed_name!r} is denied by policy."
            if self._audit is not None:
                self._audit.record(
                    call_id=f"blk_{uuid4().hex[:10]}",
                    phase="blocked",
                    scope_id=scope_id,
                    view_id=view_id,
                    actor="user",
                    server=tool.server_name,
                    tool=tool.exposed_name,
                    read_only=tool.read_only,
                    destructive=tool.destructive,
                    autonomy_mode=self._autonomy.mode,
                    args=args,
                    error=reason,
                )
            raise PermissionError(reason)
        if decision.action == "confirm" and decision.matched_rule is not None:
            return decision.reason
        return None

    async def _run_preview_tool(
        self, click: _HumanClick, binding: ToolBinding, base_args: dict[str, Any],
    ) -> tuple[dict[str, Any], str]:
        assert binding.preview_tool is not None
        preview_tool = await self._resolve(binding.preview_tool)
        if preview_tool is None or preview_tool.handle is None:
            raise ValueError(f"Preview MCP tool {binding.preview_tool!r} is not connected.")
        if not preview_tool.read_only or preview_tool.destructive:
            raise PermissionError(
                f"Preview tool {binding.preview_tool!r} must be read-only (readOnlyHint=True, destructiveHint=False)."
            )
        with ExitStack() as lease:
            lease.enter_context(preview_tool.lease())
            if not preview_tool.is_current() or not self._outcomes.is_open():
                raise LookupError(f"Preview tool {binding.preview_tool!r} reloaded before execution.")
            raw = await preview_tool.handle(base_args, click.thread_id)
        preview = normalize_mcp_result(raw)
        if not isinstance(preview, Mapping) or not isinstance(preview.get("plan_digest"), str) or not preview["plan_digest"].strip():
            raise ValueError(f"Preview tool {binding.preview_tool!r} did not return a valid `plan_digest`.")
        return dict(preview), preview["plan_digest"].strip()

    def _admit_args(
        self,
        click: _HumanClick,
        record: SurfaceRecord,
        binding: ToolBinding,
        tool: ResolvedMCPToolInfo,
        workspace_trusted: bool,
        *,
        preview_result: dict[str, Any] | None = None,
        preview_digest: str = "",
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        assert isinstance(record.payload, A2UIPayload)
        payload = record.payload
        template_trusted = payload.trusted_template and workspace_trusted
        page_data, page_rev, taint_fn = self._page_context(click.thread_id, click.view_id)

        def resolve_args_with_taint() -> tuple[dict[str, Any], bool]:
            return resolve_binding_args_with_taint(
                binding,
                event_context=click.event_context,
                data_model=payload.data_model if click.client_data_model is None else click.client_data_model,
                page_state=page_data,
                is_page_tainted=taint_fn,
            )

        base_args, tainted = resolve_args_with_taint()
        policy_confirm_reason = self._check_policy(
            tool, base_args, scope_id=click.thread_id, view_id=click.view_id,
        )
        needs_confirmation, reason = should_require_confirmation(
            binding,
            tool_info=tool,
            trusted_template=template_trusted,
            tainted=tainted,
            policy_confirm_reason=policy_confirm_reason,
        )
        if not (needs_confirmation or click.confirming):
            return base_args, None

        effective_digest = (
            preview_digest
            or (click.plan_digest.strip() if isinstance(click.plan_digest, str) and click.plan_digest.strip() else "")
            or (self._confirmations.peek_plan_digest(click.token) if click.confirming else "")
        )
        scope = ConfirmationScope(
            self._runtime_id,
            click.thread_id,
            click.instance_id,
            click.component_id,
            click.action_id,
            tool.server_name,
            tool.raw_tool_name,
            tool.generation,
            record.content_rev,
            (workspace_trusted, record.payload.trusted_template),
            scope_kind="module" if is_module_scope(click.thread_id) else "thread",
            view_id=click.view_id,
            plan_digest=effective_digest,
            page_rev=page_rev,
        )

        def submitted_args(pinned: dict[str, Any]) -> str:
            if click.client_data_model is not None:
                res, _ = resolve_args_with_taint()
                if binding.preview_tool is not None:
                    for key in EXECUTOR_OWNED_PREVIEW_ARGS:
                        if key in pinned:
                            res[key] = pinned[key]
                return canonical_args_json(res)
            overlaid = overlay_binding_context(binding, dict(pinned), click.event_context)
            if binding.preview_tool is not None:
                for key in EXECUTOR_OWNED_PREVIEW_ARGS:
                    if key in pinned:
                        overlaid[key] = pinned[key]
            return canonical_args_json(overlaid)

        submitted = submitted_args if click.event_context or click.client_data_model is not None else None
        approved = self._confirmations.consume(click.token, scope, resolve_submitted_args=submitted)
        if approved is not None:
            self._check_policy(tool, approved, scope_id=click.thread_id, view_id=click.view_id)
            return approved, None
        if binding.preview_tool is not None and click.confirming:
            raise LookupError(
                "Confirmation token is expired, already used, or selection/state changed since preview. "
                "Re-preview before confirming."
            )

        args_to_pin = dict(base_args)
        if preview_digest:
            args_to_pin["plan_digest"] = preview_digest
            args_to_pin["idempotency_key"] = f"idem_{uuid4().hex[:16]}"
        token, expiry = self._confirmations.issue(scope, canonical_args_json(args_to_pin))
        confirmation_payload: dict[str, Any] = {
            "tool": tool.exposed_name,
            "server": tool.server_name,
            "title": tool.title or tool.exposed_name,
            "args": args_to_pin,
            "destructive": tool.destructive,
            "trustedTemplate": template_trusted,
            "reason": reason or f"Run {tool.title or tool.exposed_name}?",
            "confirmationToken": token,
            "expiresAt": expiry,
        }
        if preview_digest:
            confirmation_payload["planDigest"] = preview_digest
        if preview_result is not None:
            confirmation_payload["preview"] = preview_result
        return args_to_pin, {
            "ok": False,
            "code": "confirmation_required",
            "mode": "mcp_tool",
            "instanceId": click.instance_id,
            "confirmation": confirmation_payload,
        }

    async def execute_human_binding(
        self, *, thread_id: str, instance_id: str, action_id: str,
        source_component_id: str, label: str, event_context: Mapping[str, Any] | None,
        client_data_model: Mapping[str, Any] | None, confirmed: bool = False,
        confirmation_token: str | None = None, surface_id: str | None = None,
        view_id: str = "", plan_digest: str | None = None,
    ) -> dict[str, Any]:
        click = _HumanClick(
            thread_id, instance_id, action_id, source_component_id, label, event_context,
            client_data_model, confirmed, confirmation_token, view_id, plan_digest,
        )
        return await self._track_call(self._execute_human(click, surface_id))

    async def _execute_human(self, click: _HumanClick, surface_id: str | None) -> dict[str, Any]:
        thread_id = click.thread_id
        call: BindingCall | None = None
        invoking = False
        try:
            async with self._outcomes.lock(thread_id):
                instance_id = self._outcomes.state(thread_id).resolve_instance_id(click.instance_id)
                if instance_id is not None:
                    click = replace(click, instance_id=instance_id)
                record, original = self._find_click(click)
                if surface_id is not None and surface_id != record.surface_id:
                    raise ValueError("Surface ID does not match the active surface.")
                assert isinstance(record.payload, A2UIPayload)
                page_data, pre_page_rev, _ = self._page_context(thread_id, click.view_id)
                pre_base_args = resolve_binding_args(
                    original,
                    event_context=click.event_context,
                    data_model=record.payload.data_model if click.client_data_model is None else click.client_data_model,
                    page_state=page_data,
                )
            tool = await self._resolve(original.tool)
            if tool is None:
                raise ValueError(f"MCP tool {original.tool!r} is not connected.")
            preview_result: dict[str, Any] | None = None
            preview_digest = ""
            if original.preview_tool is not None and not click.confirming:
                self._check_policy(tool, pre_base_args, scope_id=thread_id, view_id=click.view_id)
                preview_result, preview_digest = await self._run_preview_tool(click, original, pre_base_args)
            with ExitStack() as lease:
                async with self._outcomes.lock(thread_id):
                    record, binding = self._find_click(click)
                    if binding != original or not tool.is_current():
                        raise LookupError("The Canvas binding or MCP generation changed. Retry the action.")
                    if preview_digest:
                        _, cur_page_rev, _ = self._page_context(thread_id, click.view_id)
                        if cur_page_rev != pre_page_rev:
                            raise LookupError("Page selection changed during preview. Retry the action.")
                    workspace_trusted = self._is_workspace_trusted()
                    args, challenge = self._admit_args(
                        click,
                        record,
                        binding,
                        tool,
                        workspace_trusted,
                        preview_result=preview_result,
                        preview_digest=preview_digest,
                    )
                    if challenge is not None:
                        return challenge
                    lease.enter_context(tool.lease())
                    call = BindingCall(thread_id, record, click.action_id, binding, args, "user", click.label)
                    self._outcomes.reserve(call, {})
                    await self._outcomes.write_loading(call, {})
                    self._find_click(click)
                    if self._is_workspace_trusted() != workspace_trusted:
                        raise LookupError("Workspace trust changed. Retry the Canvas action.")
                invoking = True
                return await self._run_human(
                    call,
                    tool,
                    click.component_id,
                    view_id=click.view_id,
                    confirmed=click.confirming,
                    plan_digest=click.plan_digest,
                )
        except (asyncio.CancelledError, Exception) as exc:
            if call is not None and not call.committed:
                await settle_cancelled(self._outcomes, call)
            if click.confirming and not invoking and isinstance(exc, (LookupError, ValueError)):
                return {"ok": False, "code": "stale_confirmation", "mode": "mcp_tool", "detail": str(exc)}
            raise
        finally:
            if call is not None:
                self._outcomes.release(call)

    async def _tool_result(
        self, call: BindingCall, tool: ResolvedMCPToolInfo,
    ) -> tuple[Any, str | None]:
        try:
            if tool.handle is None:
                raise LookupError("The resolved MCP tool has no callable handle.")
            return normalize_mcp_result(await tool.handle(call.args, call.thread_id)), None
        except Exception as exc:
            return None, str(exc).strip() or type(exc).__name__

    def _audit_record(
        self,
        *,
        call_id: str,
        phase: Literal["intent", "completed", "failed", "blocked", "cancelled"],
        call: BindingCall,
        tool: ResolvedMCPToolInfo,
        view_id: str,
        confirmed: bool,
        plan_digest: str | None,
        summary: str | None = None,
        error: str | None = None,
        duration_ms: float | None = None,
    ) -> None:
        if self._audit is None:
            return
        self._audit.record(
            call_id=call_id,
            phase=phase,
            scope_id=call.thread_id,
            view_id=view_id,
            actor="user",
            server=tool.server_name,
            tool=tool.exposed_name,
            read_only=tool.read_only,
            destructive=tool.destructive,
            autonomy_mode=self._autonomy.mode if self._autonomy else "assist",
            confirmed=confirmed,
            plan_digest=plan_digest or (str(call.args.get("plan_digest")) if call.args.get("plan_digest") else None),
            args=call.args,
            summary=summary,
            error=error,
            duration_ms=duration_ms,
        )

    async def _run_human(
        self,
        call: BindingCall,
        tool: ResolvedMCPToolInfo,
        component_id: str,
        *,
        view_id: str = "",
        confirmed: bool = False,
        plan_digest: str | None = None,
    ) -> dict[str, Any]:
        started = time.monotonic()
        call_id = f"u_{uuid4().hex[:10]}"
        activity = CanvasActivityEvent(
            call_id=call_id, thread_id=call.thread_id, instance_id=call.instance_id,
            surface_id=call.record.surface_id, page_id=call.record.page_id, action_id=call.action_id,
            component_id=component_id, actor="user", tool=tool.exposed_name,
            phase="running", args_preview=compact_args_preview(call.args),
        )
        self._audit_record(
            call_id=call_id, phase="intent", call=call, tool=tool,
            view_id=view_id, confirmed=confirmed, plan_digest=plan_digest,
        )
        self._publish(call.thread_id, activity)
        try:
            result, error = await self._tool_result(call, tool)
            data_model, message = await apply_binding_outcome(self._outcomes, call, result=result, error=error)
        except asyncio.CancelledError:
            if call.committed:
                summary, duration = self._publish_human_outcome(call, tool, activity, started, result, error)
                self._audit_record(
                    call_id=call_id, phase="failed" if error else "completed", call=call, tool=tool,
                    view_id=view_id, confirmed=confirmed, plan_digest=plan_digest,
                    summary=summary, error=error, duration_ms=duration,
                )
            else:
                self._publish(call.thread_id, activity.model_copy(update={"phase": "cancelled", "summary": "cancelled"}))
                self._audit_record(
                    call_id=call_id, phase="cancelled", call=call, tool=tool,
                    view_id=view_id, confirmed=confirmed, plan_digest=plan_digest,
                    duration_ms=(time.monotonic() - started) * 1000.0,
                )
            raise
        except Exception as exc:
            self._publish(call.thread_id, activity.model_copy(update={"phase": "failed", "summary": str(exc)}))
            self._audit_record(
                call_id=call_id, phase="failed", call=call, tool=tool,
                view_id=view_id, confirmed=confirmed, plan_digest=plan_digest,
                error=str(exc), duration_ms=(time.monotonic() - started) * 1000.0,
            )
            raise
        summary, duration = self._publish_human_outcome(call, tool, activity, started, result, error)
        self._audit_record(
            call_id=call_id, phase="failed" if error else "completed", call=call, tool=tool,
            view_id=view_id, confirmed=confirmed, plan_digest=plan_digest,
            summary=summary, error=error, duration_ms=duration,
        )
        response = {
            "ok": error is None, "mode": "mcp_tool", "tool": tool.exposed_name,
            "instanceId": call.instance_id, "durationMs": duration,
        }
        if error:
            response["detail"] = error
        if message or error is None:
            response["message"] = message or f"{tool.title or tool.exposed_name}: {summary}"
        if call.record.placement == "inline" and data_model is not None:
            response["dataModel"] = data_model
        return response

    def _publish_human_outcome(
        self, call: BindingCall, tool: ResolvedMCPToolInfo, activity: CanvasActivityEvent,
        started: float, result: Any, error: str | None,
    ) -> tuple[str, int]:
        summary = error or summarize_tool_result(result)
        duration = int((time.monotonic() - started) * 1000)
        phase: Literal["completed", "failed"] = "failed" if error else "completed"
        self._publish(call.thread_id, activity.model_copy(
            update={"phase": phase, "summary": summary, "duration_ms": duration},
        ))
        if call.binding.notify_agent == "context" and self._record_user_event is not None:
            args_preview = ", ".join(f"{key}={value!r}" for key, value in list(activity.args_preview.items())[:4])
            self._record_user_event(
                call.thread_id, "mcp_tool",
                f"user ran {tool.exposed_name}({args_preview}) on tile {call.record.surface_id!r} -> {summary[:80]}",
            )
        if error is None:
            self._mirrors.schedule_refresh(call.thread_id, tool, exclude=(call.instance_id, call.action_id))
        return summary, duration

    async def _execute_automatic(
        self, thread_id: str, instance_id: str, action_id: str, expected: ToolBinding,
    ) -> None:
        await self._track_call(self._run_automatic(thread_id, instance_id, action_id, expected))

    async def _run_automatic(
        self, thread_id: str, instance_id: str, action_id: str, expected: ToolBinding,
    ) -> None:
        if not self._outcomes.is_open():
            return
        tool = await self._resolve(expected.tool)
        if tool is None or not allows_automatic_binding(expected, tool):
            return
        call: BindingCall | None = None
        try:
            with ExitStack() as lease:
                async with self._outcomes.lock(thread_id):
                    state = self._outcomes.state(thread_id)
                    live = active_binding(state, instance_id, action_id)
                    if not self._outcomes.is_open() or live is None or not tool.is_current():
                        return
                    record, binding = live
                    if record.placement != "canvas" or binding != expected:
                        return
                    assert isinstance(record.payload, A2UIPayload)
                    args = resolve_binding_args(binding, event_context=None, data_model=record.payload.data_model)
                    lease.enter_context(tool.lease())
                    call = BindingCall(thread_id, record, action_id, binding, args, "user", action_id)
                    self._outcomes.reserve(call, {})
                    await self._outcomes.write_loading(call, {})
                    if not self._outcomes.is_open() or active_binding(self._outcomes.state(thread_id), instance_id, action_id) is None:
                        raise LookupError("The Canvas surface is no longer active.")
                result, error = await self._tool_result(call, tool)
                await apply_binding_outcome(self._outcomes, call, result=result, error=error)
        except (asyncio.CancelledError, Exception):
            if call is not None and not call.committed:
                await settle_cancelled(self._outcomes, call)
            raise
        finally:
            if call is not None:
                self._outcomes.release(call)
