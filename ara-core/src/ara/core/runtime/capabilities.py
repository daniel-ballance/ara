"""Per-run capability assembly: permissions, AskUser, nested approvals, Canvas, steering,
chat workspace context, and the leased extension generation's capabilities."""

from __future__ import annotations

import asyncio
from functools import partial
from typing import TYPE_CHECKING, Any

from ag_ui.core import CustomEvent
from pydantic_ai import DeferredToolRequests, DeferredToolResults, RunContext, ToolApproved, ToolDenied
from pydantic_ai.capabilities import HandleDeferredToolCalls
from pydantic_ai_harness.ask_user import AskUser, AskUserRequest, AskUserResponse
from pydantic_ai_harness.permissions import PermissionMode, Permissions, ask_permissions

from ara.core.plugins import PluginGeneration
from ara.core.protocol import NOTICE_EVENT_NAME

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


class RunCapabilities:
    """Builds the capability list for one run (seam: `AraRuntime.runtime_capabilities`)."""

    def __init__(self, rt: AraRuntime) -> None:
        self._rt = rt

    def _audit_mcp_denial(
        self, call: Any, policy_meta: dict[str, Any], reason: str, *, thread_id: str | None
    ) -> None:
        self._rt._modules.audit.record(
            call_id=call.tool_call_id,
            phase="blocked",
            scope_id=thread_id or "",
            actor="model",
            server=str(policy_meta.get("server") or ""),
            tool=str(policy_meta.get("exposedTool") or call.tool_name),
            read_only=bool(policy_meta.get("readOnly", False)),
            destructive=bool(policy_meta.get("destructive", False)),
            autonomy_mode=self._rt._modules.autonomy.mode,
            args=call.args_as_dict() if hasattr(call, "args_as_dict") else {},
            error=reason,
        )

    async def _resolve_nested_approvals(
        self,
        ctx: RunContext[Any],
        requests: DeferredToolRequests,
        *,
        prompt_lock: asyncio.Lock,
        thread_id: str | None,
    ) -> DeferredToolResults | None:
        # A nested manager carries the enclosing tool's context. Top-level
        # calls keep their standard AG-UI run-finished interrupt and resume.
        if ctx.tool_call_id is None or not requests.approvals:
            return None
        rt = self._rt
        meta_map = requests.metadata if isinstance(requests.metadata, dict) else {}
        if not rt._enable_ask_user:
            results = DeferredToolResults()
            for call in requests.approvals:
                reason = f"Denied {call.tool_name}: approval requires an interactive session."
                results.approvals[call.tool_call_id] = ToolDenied(reason)
                meta = meta_map.get(call.tool_call_id)
                if isinstance(meta, dict) and isinstance(meta.get("ara_mcp_policy"), dict):
                    self._audit_mcp_denial(call, meta["ara_mcp_policy"], reason, thread_id=thread_id)
                rt.publish_event(
                    CustomEvent(name=NOTICE_EVENT_NAME, value={"text": reason, "code": "approval_unavailable"}),
                    thread_id=thread_id,
                )
            return results
        results = None
        if rt._enable_permissions:
            async with prompt_lock:
                results = await ask_permissions(
                    requests, partial(rt._ask.approve_nested_call, thread_id=thread_id)
                )

        results = results or DeferredToolResults()
        for call in requests.approvals:
            if call.tool_call_id in results.approvals:
                continue
            meta = meta_map.get(call.tool_call_id)
            policy_meta = meta.get("ara_mcp_policy") if isinstance(meta, dict) else None
            if isinstance(policy_meta, dict):
                async with prompt_lock:
                    decision = await rt._ask.approve_mcp_policy_call(call, policy_meta, thread_id=thread_id)
                if decision.approved:
                    results.approvals[call.tool_call_id] = ToolApproved()
                else:
                    reason = decision.reason or f"Denied {call.tool_name}: rejected by operator."
                    self._audit_mcp_denial(call, policy_meta, reason, thread_id=thread_id)
                    results.approvals[call.tool_call_id] = ToolDenied(reason)
                continue
            results.approvals[call.tool_call_id] = ToolDenied(
                f"Denied {call.tool_name}: nested approval is outside Ara Permissions."
            )
        return results

    def runtime_capabilities(
        self,
        *,
        thread_id: str | None = None,
        permission_mode: PermissionMode | None = None,
        generation: PluginGeneration | None = None,
        allow_extensions: bool | None = None,
    ) -> list[Any]:
        rt = self._rt
        capabilities: list[Any] = []
        effective_mode: PermissionMode = permission_mode or rt._permission_mode
        if rt._enable_permissions:
            if permission_mode is not None and permission_mode != rt._permission_mode:
                capabilities.append(Permissions(mode=permission_mode))
            elif rt._permissions_cap is not None:
                capabilities.append(rt._permissions_cap)
        # Both clients present one interactive card per thread at a time.
        prompt_lock = asyncio.Lock()
        if rt._enable_ask_user:
            async def answer(request: AskUserRequest) -> AskUserResponse:
                async with prompt_lock:
                    return await rt._answer_ask_user(request, thread_id=thread_id)

            capabilities.append(AskUser(answerer=answer))

        capabilities.append(
            HandleDeferredToolCalls(
                handler=partial(self._resolve_nested_approvals, prompt_lock=prompt_lock, thread_id=thread_id)
            )
        )
        if rt._enable_a2ui:
            capabilities.append(rt._build_canvas_capability(thread_id or rt._thread_id))
        if thread_id is not None:
            capabilities.append(rt._queue.build_steering_hook(thread_id))
        if rt.project_mode == "chat":
            from ara.core.context_store import WorkspaceContextCapability

            capabilities.append(WorkspaceContextCapability(rt._profiles.state_for(thread_id or rt._thread_id)))
        from ara.core.bots.capability import build_bot_worker_capabilities

        capabilities.extend(build_bot_worker_capabilities(rt.workspace_dir))
        if (rt._allow_extensions if allow_extensions is None else allow_extensions) and effective_mode != "read-only":
            active_gen = generation or rt.plugins.current
            capabilities.extend(active_gen.capabilities())
            if rt._enable_ask_user and rt._extension_help_cap is not None:
                capabilities.append(rt._extension_help_cap)
        return capabilities
