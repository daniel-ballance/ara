"""Declarative host-side `tool_policy` and `observe`/`assist` autonomy mode enforcement."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

AutonomyMode = Literal["observe", "assist"]
ToolPolicyAction = Literal["allow", "confirm", "deny"]


def _matches_tool_pattern(
    pattern: str,
    *,
    server_name: str,
    raw_tool_name: str,
    exposed_name: str,
) -> bool:
    pat = pattern.strip()
    if not pat:
        return False
    if pat in ("*", "*:*"):
        return True
    if ":" in pat:
        srv_pat, tool_pat = pat.split(":", 1)
        srv_ok = srv_pat == "*" or srv_pat == server_name
        tool_ok = tool_pat == "*" or tool_pat == raw_tool_name
        return srv_ok and tool_ok
    return pat in (exposed_name, raw_tool_name, f"{server_name}_{raw_tool_name}")


def _matches_args(when_args: Mapping[str, Any] | None, args: Mapping[str, Any]) -> bool:
    if not when_args:
        return True
    for key, expected in when_args.items():
        if key not in args:
            return False
        actual = args[key]
        if isinstance(expected, list):
            if actual not in expected:
                return False
        elif actual != expected:
            return False
    return True


class ToolPolicyRule(BaseModel):
    """One declarative host-side rule matching an MCP tool + optional argument constraints."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    tool_pattern: str = Field(alias="toolPattern")
    action: ToolPolicyAction = "confirm"
    when_args: dict[str, Any] | None = Field(default=None, alias="whenArgs")
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class ToolPolicyDecision:
    action: ToolPolicyAction
    reason: str | None = None
    matched_rule: str | None = None


class ToolPolicy(BaseModel):
    """Host-side policy evaluated at the `PersistentMCPToolset` and Canvas admission chokepoints."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    rules: list[ToolPolicyRule] = Field(default_factory=list)
    default_write_action: Literal["confirm", "deny"] = Field(default="confirm", alias="defaultWriteAction")

    def evaluate(
        self,
        *,
        server_name: str,
        raw_tool_name: str,
        exposed_name: str,
        args: Mapping[str, Any] | None = None,
        read_only: bool,
        destructive: bool,
        autonomy_mode: AutonomyMode,
    ) -> ToolPolicyDecision:
        clean_args = args or {}
        # 1. Explicit host-side deny rules always win regardless of autonomy mode or tool annotations.
        for rule in self.rules:
            if rule.action == "deny" and _matches_tool_pattern(
                rule.tool_pattern,
                server_name=server_name,
                raw_tool_name=raw_tool_name,
                exposed_name=exposed_name,
            ) and _matches_args(rule.when_args, clean_args):
                return ToolPolicyDecision(
                    action="deny",
                    reason=rule.reason or f"Tool `{server_name}:{raw_tool_name}` is blocked by host tool_policy.",
                    matched_rule=rule.tool_pattern,
                )

        # 2. Observe mode strictly denies every mutating or destructive tool at admission.
        is_mutating = (not read_only) or destructive
        if autonomy_mode == "observe" and is_mutating:
            return ToolPolicyDecision(
                action="deny",
                reason=f"Observe mode blocks mutating MCP tool `{server_name}:{raw_tool_name}`.",
                matched_rule="autonomy:observe",
            )

        # 3. First matching non-deny rule.
        for rule in self.rules:
            if _matches_tool_pattern(
                rule.tool_pattern,
                server_name=server_name,
                raw_tool_name=raw_tool_name,
                exposed_name=exposed_name,
            ) and _matches_args(rule.when_args, clean_args):
                effective: ToolPolicyAction = rule.action
                if destructive and effective == "allow":
                    effective = "confirm"
                return ToolPolicyDecision(
                    action=effective,
                    reason=rule.reason,
                    matched_rule=rule.tool_pattern,
                )

        # 4. Defaults: read-only tools allowed; writes default to confirm (or deny).
        if not is_mutating:
            return ToolPolicyDecision(action="allow")
        return ToolPolicyDecision(
            action=self.default_write_action,
            reason=f"Tool `{server_name}:{raw_tool_name}` requires operator confirmation in {autonomy_mode} mode.",
        )


class AutonomyPolicyController:
    """Mutable runtime controller for `autonomy_mode` (`observe`/`assist`) and host `tool_policy`.

    Re-read synchronously at every `PersistentMCPToolset.get_tools()` and `call_tool()` admission
    so a downgrade to `observe` takes effect before the very next MCP call (`ObserveNeverMutates`).
    """

    def __init__(
        self,
        *,
        mode: AutonomyMode = "assist",
        policy: ToolPolicy | None = None,
    ) -> None:
        self._mode: AutonomyMode = mode
        self._policy: ToolPolicy = policy or ToolPolicy()

    @property
    def mode(self) -> AutonomyMode:
        return self._mode

    @property
    def policy(self) -> ToolPolicy:
        return self._policy

    def set_mode(self, mode: AutonomyMode) -> None:
        if mode not in ("observe", "assist"):
            raise ValueError(f"Unsupported autonomy_mode {mode!r}; MVP permits only 'observe' or 'assist'.")
        self._mode = mode

    def set_policy(self, policy: ToolPolicy) -> None:
        self._policy = policy

    def is_tool_visible_to_agent(
        self,
        *,
        server_name: str,
        raw_tool_name: str,
        exposed_name: str,
        read_only: bool,
        destructive: bool,
    ) -> bool:
        decision = self._policy.evaluate(
            server_name=server_name,
            raw_tool_name=raw_tool_name,
            exposed_name=exposed_name,
            args={},
            read_only=read_only,
            destructive=destructive,
            autonomy_mode=self._mode,
        )
        return decision.action != "deny"

    def evaluate_call(
        self,
        *,
        server_name: str,
        raw_tool_name: str,
        exposed_name: str,
        args: Mapping[str, Any] | None,
        read_only: bool,
        destructive: bool,
    ) -> ToolPolicyDecision:
        return self._policy.evaluate(
            server_name=server_name,
            raw_tool_name=raw_tool_name,
            exposed_name=exposed_name,
            args=args,
            read_only=read_only,
            destructive=destructive,
            autonomy_mode=self._mode,
        )

    def snapshot(self) -> dict[str, Any]:
        return {
            "autonomyMode": self._mode,
            "policy": self._policy.model_dump(mode="json", by_alias=True),
        }
