"""Confirmation policy and bounded, process-local single-use challenges."""

from __future__ import annotations

import json
import secrets
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from threading import Lock
from typing import Any, Literal

from ara.core.canvas.binding_spec import ToolBinding


@dataclass(frozen=True, slots=True)
class ResolvedMCPToolInfo:
    """Canonical tool metadata and the exact callable selected during lookup."""

    server_name: str
    raw_tool_name: str
    exposed_name: str
    title: str | None = None
    read_only: bool = False
    destructive: bool = False
    annotations: dict[str, Any] = field(default_factory=dict)
    schema_digest: str = ""
    handle: Callable[[dict[str, Any], str], Awaitable[Any]] | None = None
    generation: tuple[int, int, str] = (0, 0, "")
    is_current: Callable[[], bool] = lambda: True
    lease: Callable[[], AbstractContextManager[None]] = nullcontext


def should_require_confirmation(
    binding: ToolBinding,
    *,
    tool_info: ResolvedMCPToolInfo,
    trusted_template: bool,
    tainted: bool = False,
    policy_confirm_reason: str | None = None,
) -> tuple[bool, str | None]:
    if tool_info.destructive:
        message = binding.confirm_message or f"Run `{tool_info.exposed_name}`?"
        if not message.casefold().startswith("destructive action:"):
            message = f"Destructive action: {message}"
        return True, message
    if tainted and not tool_info.read_only:
        return True, binding.confirm_message or (
            f"Inputs include agent-proposed @page/* values; confirm `{tool_info.exposed_name}` before executing."
        )
    if binding.preview_tool is not None:
        return True, binding.confirm_message or f"Review preview and confirm `{tool_info.exposed_name}`?"
    if not tool_info.read_only and not trusted_template:
        return True, binding.confirm_message or (
            f"This button on an untrusted tile will invoke MCP tool `{tool_info.exposed_name}`."
        )
    if policy_confirm_reason is not None:
        return True, binding.confirm_message or policy_confirm_reason
    if binding.confirm is True:
        return True, binding.confirm_message or f"Run {tool_info.title or tool_info.exposed_name}?"
    return False, None


def allows_automatic_binding(binding: ToolBinding, tool: ResolvedMCPToolInfo) -> bool:
    return (
        tool.read_only
        and not tool.destructive
        and binding.confirm is not True
        and binding.preview_tool is None
    )


def canonical_args_json(args: dict[str, Any]) -> str:
    return json.dumps(args, sort_keys=True, ensure_ascii=True, allow_nan=False, separators=(",", ":"))


@dataclass(frozen=True, slots=True)
class ConfirmationScope:
    runtime_id: str
    thread_id: str
    instance_id: str
    source_component_id: str
    action_name: str
    canonical_server: str
    canonical_tool: str
    tool_generation: tuple[int, int, str]
    content_rev: int
    trust_state: tuple[bool, bool]
    scope_kind: Literal["thread", "module"] = "thread"
    view_id: str = ""
    plan_digest: str = ""
    page_rev: int = 0


@dataclass(frozen=True, slots=True)
class _Challenge:
    scope: ConfirmationScope
    canonical_args_json: str
    deadline: float


class ConfirmationStore:
    """Synchronous admission store. Callers check and consume under the thread lock."""

    def __init__(
        self, *, clock: Callable[[], float] = time.monotonic,
        ttl: float = 120, capacity: int = 128,
    ) -> None:
        if ttl <= 0 or capacity <= 0:
            raise ValueError("Confirmation TTL and capacity must be positive.")
        self._clock = clock
        self._ttl = ttl
        self._capacity = capacity
        self._lock = Lock()
        self._pending: OrderedDict[str, _Challenge] = OrderedDict()

    def _expire(self, now: float) -> None:
        while self._pending and next(iter(self._pending.values())).deadline <= now:
            self._pending.popitem(last=False)

    def issue(self, scope: ConfirmationScope, canonical_args: str) -> tuple[str, str]:
        if len(canonical_args) > 256 * 1024:
            raise ValueError("Canvas confirmation arguments exceed 256 KiB.")
        with self._lock:
            now = self._clock()
            self._expire(now)
            while len(self._pending) >= self._capacity:
                self._pending.popitem(last=False)
            token = secrets.token_urlsafe(32)
            self._pending[token] = _Challenge(scope, canonical_args, now + self._ttl)
        expires_at = datetime.now(UTC) + timedelta(seconds=self._ttl)
        return token, expires_at.isoformat()

    def peek_plan_digest(self, token: str | None) -> str:
        """Return the pinned `plan_digest` for an active challenge token without consuming it."""
        if token is None or len(token) != 43:
            return ""
        with self._lock:
            self._expire(self._clock())
            challenge = self._pending.get(token)
            return challenge.scope.plan_digest if challenge is not None else ""

    def consume(
        self, token: str | None, scope: ConfirmationScope, canonical_args: str | None = None,
        *, resolve_submitted_args: Callable[[dict[str, Any]], str] | None = None,
    ) -> dict[str, Any] | None:
        if token is None or len(token) != 43:
            return None
        with self._lock:
            self._expire(self._clock())
            challenge = self._pending.get(token)
            if challenge is None or challenge.scope != scope:
                return None
            args = json.loads(challenge.canonical_args_json)
            if resolve_submitted_args is not None:
                canonical_args = resolve_submitted_args(args)
            if canonical_args is not None and challenge.canonical_args_json != canonical_args:
                return None
            if self._pending.pop(token, None) is not challenge:
                return None
        return args

    def clear(self, thread_id: str | None = None) -> None:
        with self._lock:
            if thread_id is None:
                self._pending.clear()
            else:
                for token, challenge in list(self._pending.items()):
                    if challenge.scope.thread_id == thread_id:
                        self._pending.pop(token, None)
