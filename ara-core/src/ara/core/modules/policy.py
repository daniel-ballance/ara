"""Declarative host-side `tool_policy` and `observe`/`assist` autonomy mode enforcement."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
import logging
import tomllib
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic_core import from_json

from ara.apps import discover_apps
from ara.settings import user_config_dir

logger = logging.getLogger(__name__)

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
    speculate: bool | None = None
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

    def allows_speculation(
        self,
        *,
        server_name: str,
        raw_tool_name: str,
        exposed_name: str,
    ) -> bool:
        """Return False when any matching host rule disables speculative execution for this tool."""
        for rule in self.rules:
            if rule.speculate is False and _matches_tool_pattern(
                rule.tool_pattern,
                server_name=server_name,
                raw_tool_name=raw_tool_name,
                exposed_name=exposed_name,
            ):
                return False
        return True


def _stricter_mode(a: AutonomyMode, b: AutonomyMode) -> AutonomyMode:
    return "observe" if "observe" in (a, b) else "assist"


class _HostModulesPolicyFile(BaseModel):
    """Host-side `[modules]` policy schema read strictly from `~/.config/ara/`."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    autonomy_mode: AutonomyMode = Field(default="assist", alias="autonomyMode")
    autonomy_ceiling: AutonomyMode = Field(default="assist", alias="autonomyCeiling")
    default_write_action: Literal["confirm", "deny"] = Field(default="confirm", alias="defaultWriteAction")
    rules: list[ToolPolicyRule] = Field(default_factory=list)


def load_host_module_policy(
    workspace_dir: Path | None = None,
    *,
    config_dir: Path | None = None,
) -> tuple[AutonomyMode, AutonomyMode, ToolPolicy]:
    """Load host-owned autonomy mode, ceiling, and `ToolPolicy` strictly outside the workspace.

    Reads `~/.config/ara/config.toml` (`[modules]`) and optional `~/.config/ara/tool_policy.json`.
    Workspace files (`.ara.toml`, `.env`) are never consulted for policy rules or raising ceilings;
    discovered `ara.apps` manifests can only lower the ceiling to `'observe'`.
    """
    cfg_dir = config_dir if config_dir is not None else user_config_dir()
    raw_section: dict[str, Any] = {}
    config_toml = cfg_dir / "config.toml"
    if config_toml.is_file():
        try:
            parsed = tomllib.loads(config_toml.read_text(encoding="utf-8"))
            section = parsed.get("modules")
            if isinstance(section, dict):
                raw_section = dict(section)
        except Exception:
            logger.warning("Ignoring unreadable host module policy in %s", config_toml, exc_info=True)

    policy_json = cfg_dir / "tool_policy.json"
    if policy_json.is_file():
        try:
            parsed_json = from_json(policy_json.read_bytes())
            if isinstance(parsed_json, dict):
                raw_section.setdefault("default_write_action", parsed_json.get("defaultWriteAction", parsed_json.get("default_write_action", "confirm")))
                json_rules = parsed_json.get("rules")
                if isinstance(json_rules, list) and not raw_section.get("rules"):
                    raw_section["rules"] = json_rules
        except Exception:
            logger.warning("Ignoring unreadable host tool policy in %s", policy_json, exc_info=True)

    try:
        loaded = _HostModulesPolicyFile.model_validate(raw_section)
    except Exception:
        logger.warning("Invalid host [modules] policy configuration; falling back to safe defaults.", exc_info=True)
        loaded = _HostModulesPolicyFile()

    ceiling: AutonomyMode = loaded.autonomy_ceiling
    if workspace_dir is not None:
        try:
            manifests, _errors = discover_apps(workspace_dir)
            for manifest in manifests:
                if manifest.autonomy_ceiling == "observe":
                    ceiling = "observe"
                    break
        except Exception:
            logger.debug("App manifest ceiling discovery failed", exc_info=True)

    effective_mode = _stricter_mode(loaded.autonomy_mode, ceiling)
    policy = ToolPolicy(rules=loaded.rules, default_write_action=loaded.default_write_action)
    return effective_mode, ceiling, policy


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
        ceiling: AutonomyMode = "assist",
    ) -> None:
        if ceiling not in ("observe", "assist"):
            raise ValueError(f"Unsupported autonomy_ceiling {ceiling!r}; MVP permits only 'observe' or 'assist'.")
        if mode not in ("observe", "assist"):
            raise ValueError(f"Unsupported autonomy_mode {mode!r}; MVP permits only 'observe' or 'assist'.")
        self._ceiling: AutonomyMode = ceiling
        self._mode: AutonomyMode = _stricter_mode(mode, ceiling)
        self._policy: ToolPolicy = policy or ToolPolicy()

    @property
    def mode(self) -> AutonomyMode:
        return self._mode

    @property
    def ceiling(self) -> AutonomyMode:
        return self._ceiling

    @property
    def policy(self) -> ToolPolicy:
        return self._policy

    def set_ceiling(self, ceiling: AutonomyMode) -> None:
        if ceiling not in ("observe", "assist"):
            raise ValueError(f"Unsupported autonomy_ceiling {ceiling!r}; MVP permits only 'observe' or 'assist'.")
        self._ceiling = ceiling
        self._mode = _stricter_mode(self._mode, ceiling)

    def set_mode(self, mode: AutonomyMode) -> None:
        if mode not in ("observe", "assist"):
            raise ValueError(f"Unsupported autonomy_mode {mode!r}; MVP permits only 'observe' or 'assist'.")
        if mode == "assist" and self._ceiling == "observe":
            raise PermissionError("Cannot enable 'assist' mode: host autonomy ceiling is 'observe'.")
        self._mode = mode

    def set_policy(self, policy: ToolPolicy) -> None:
        self._policy = policy

    def allows_speculation(
        self,
        *,
        server_name: str,
        raw_tool_name: str,
        exposed_name: str,
    ) -> bool:
        return self._policy.allows_speculation(
            server_name=server_name,
            raw_tool_name=raw_tool_name,
            exposed_name=exposed_name,
        )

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
            "autonomyCeiling": self._ceiling,
            "policy": self._policy.model_dump(mode="json", by_alias=True),
        }
