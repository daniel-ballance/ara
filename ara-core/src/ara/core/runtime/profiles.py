"""Agent introspection and per-thread agent profile / workspace resolution."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic_ai import Agent
from pydantic_ai.capabilities import PrefixTools
from pydantic_ai.models import Model

from ara.core.runtime.types import AgentProfile, normalize_reasoning_effort
from ara.core.sessions import SessionStore, SessionSummary, validate_session_id
from ara.state_paths import StateLayout

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


def _iter_capabilities_recursive(cap: Any) -> list[Any]:
    """Flatten nested `CombinedCapability` trees so safety checks cannot miss nested `Shell`."""
    if cap is None:
        return []
    nested = getattr(cap, "capabilities", None)
    if isinstance(nested, Sequence):
        out: list[Any] = []
        for child in nested:
            out.extend(_iter_capabilities_recursive(child))
        return out
    return [cap]


def _unwrap_prefix(cap: Any) -> tuple[str, Any]:
    prefix = ""
    while isinstance(cap, PrefixTools):
        prefix += f"{cap.prefix}_"
        cap = cap.wrapped
    return prefix, cap


def _is_hard_read_only_agent(agent: Agent[Any, Any]) -> bool:
    """Return True when `agent` is a read-only spec (FileSystem(read_only=True) and no Shell)."""
    root_cap = getattr(agent, "root_capability", None)
    has_ro_fs = False
    for cap in _iter_capabilities_recursive(root_cap):
        _, cap = _unwrap_prefix(cap)
        name = (
            cap.get_serialization_name()
            if callable(getattr(cap, "get_serialization_name", None))
            else None
        ) or type(cap).__name__
        if name == "Shell":
            return False
        if name == "FileSystem":
            if not getattr(cap, "read_only", False):
                return False
            # Harness keeps its default tool tuple on read-only filesystems and
            # filters it at toolset creation. Only explicit write lists conflict.
            from pydantic_ai_harness import FileSystem

            tools = getattr(cap, "tools", ()) or ()
            if tools is not FileSystem.tools and set(tools) & {
                "write_file", "edit_file", "create_directory",
            }:
                return False
            has_ro_fs = True
    return has_ro_fs


def _collect_agent_tool_names(agent: Agent[Any, Any]) -> set[str]:
    """Collect statically declared tool names on `agent` for extension collision validation."""
    names: set[str] = set()
    # SHIM(pydantic-ai): Inspect private `_function_toolset` for static tool-name collision checks.
    # Remove when: `Agent` exposes a public read-only static tool-name or function-toolset property.
    fn_ts = getattr(agent, "_function_toolset", None)
    if fn_ts is not None and isinstance(getattr(fn_ts, "tools", None), dict):
        names.update(fn_ts.tools.keys())
    root_cap = getattr(agent, "root_capability", None)
    for cap in _iter_capabilities_recursive(root_cap):
        prefix, cap = _unwrap_prefix(cap)
        raw_tools = getattr(cap, "tools", None)
        if isinstance(raw_tools, Sequence) and not isinstance(raw_tools, (str, bytes)):
            for item in raw_tools:
                if isinstance(item, str):
                    names.add(prefix + item)
        try:
            ts = cap.get_toolset()
        except Exception:
            ts = None
        if ts is not None and isinstance(getattr(ts, "tools", None), dict):
            names.update(prefix + key for key in ts.tools)
    return names

logger = logging.getLogger("ara.core.session")


class ThreadProfiles:
    """Per-thread agent profiles, ownership checks, and effective workspaces/state layouts."""

    def __init__(self, rt: AraRuntime) -> None:
        self._rt = rt

    @staticmethod
    def make_profile(name, spec_path, agent, *, allow_extensions=None) -> AgentProfile:
        readonly = _is_hard_read_only_agent(agent)
        model = agent.model
        label = f"{model.system}:{model.model_name}" if isinstance(model, Model) else model
        settings = agent.model_settings or {}
        effort = normalize_reasoning_effort(settings.get("thinking"))
        return AgentProfile(
            name, spec_path, agent, readonly,
            not readonly if allow_extensions is None else allow_extensions,
            frozenset(_collect_agent_tool_names(agent)), label, effort,
        )

    def owned_session(self, thread_id: str, *, exact: bool = True) -> SessionSummary | None:
        rt = self._rt
        validate_session_id(thread_id)
        store = rt._session_store or SessionStore()
        try:
            meta = store.load_meta(thread_id, exact=exact)
        except FileNotFoundError:
            return None
        if meta.workspace_dir != str(rt.workspace_dir):
            raise FileNotFoundError("Session not found.")
        return meta

    def context_location(self, thread_id: str | None, *, create: bool = False):
        from ara.core.context_store import resolve_context_location

        rt = self._rt
        return resolve_context_location(
            rt.workspace_dir, store=rt._session_store or SessionStore(),
            mode=rt.project_mode, scratch=rt.is_chats_worker, thread_id=thread_id,
            create=create, layout=rt.state_layout,
        )

    def workspace_for(self, thread_id: str | None) -> Path:
        """Return the effective workspace for a thread."""
        rt = self._rt
        if thread_id is not None:
            if rt.is_chats_worker:
                return rt.context_location(thread_id).workspace
            if rt.project_mode == "code":
                wt = rt._thread_worktrees.get(thread_id)
                if wt is None and rt._session_store is not None:
                    meta = rt.owned_session(thread_id)
                    if meta and meta.worktree_path and meta.branch:
                        wt = (Path(meta.worktree_path), meta.branch)
                        rt._thread_worktrees[thread_id] = wt
                if wt is not None and wt[0].is_dir():
                    return wt[0]
        return rt.workspace_dir

    def state_for(self, thread_id: str) -> StateLayout:
        rt = self._rt
        if rt.is_chats_worker:
            return rt.context_location(thread_id).layout
        return rt.state_layout

    def resolve_thread_profile(self, thread_id: str, *, requested_agent: str | None = None) -> AgentProfile:
        from ara.packages import discover_agent_specs

        rt = self._rt
        meta = rt.owned_session(thread_id) if rt.is_chats_worker or requested_agent else None
        if meta is None and rt._step_durability and rt._session_store is not None:
            try:
                meta = rt._session_store.load_meta(thread_id, exact=True)
            except FileNotFoundError:
                pass
        default = rt._default_profile
        effective = (
            meta.agent_name if meta and (meta.message_count or not requested_agent)
            else requested_agent or default.name
        )
        workspace = rt.workspace_for(thread_id)
        layout = self.state_for(thread_id)
        if requested_agent is not None:
            if not isinstance(requested_agent, str) or not requested_agent:
                raise ValueError("Agent must be a name.")
            choices = discover_agent_specs(None if rt.is_chats_worker else rt.workspace_dir)
            if requested_agent not in choices:
                raise ValueError(f"Unknown or untrusted agent: {requested_agent}")
        else:
            choices = None
        if effective == default.name and layout == rt.state_layout and not requested_agent:
            return default
        choices = choices or discover_agent_specs(None if rt.is_chats_worker else rt.workspace_dir)
        choice = choices.get(effective)
        if choice is None:
            if requested_agent is not None:
                raise ValueError(f"Unknown or untrusted agent: {effective}")
            # Existing session references a removed or untrusted spec; degrade to the default profile.
            logger.warning("Persisted session %s references unavailable agent %r; falling back to %r", thread_id, effective, default.name)
            return default
        if (
            effective == default.name
            and workspace == rt.workspace_dir
            and layout == rt.state_layout
            and choice.path == default.spec_path
        ):
            return default
        key = (effective, str(workspace), str(layout.state_dir), choice.path.stat().st_mtime_ns)
        if key in rt._profile_cache:
            rt._profile_cache.move_to_end(key)
            return rt._profile_cache[key]
        from ara.main import load_bound_agent

        agent = load_bound_agent(
            choice.path, workspace_dir=workspace, state_dir=layout.state_dir,
            mode=rt.project_mode, model=rt._profile_model,
        )
        profile = self.make_profile(effective, choice.path, agent)
        rt._profile_cache[key] = profile
        if len(rt._profile_cache) > 32:
            rt._profile_cache.popitem(last=False)
        return profile
