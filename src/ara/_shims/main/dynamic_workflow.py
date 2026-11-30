"""YAML-spec adapter for `pydantic_ai_harness.DynamicWorkflow`.

SHIM(pydantic-ai-harness): `DynamicWorkflow` expects live `Agent` / `WorkflowAgent`
instances rather than YAML definitions, and `DynamicWorkflowToolset._run_sub_agent`
does not yet forward `ctx.workspace` to child runs (upstream #13135).
Remove when: `pydantic_ai_harness.DynamicWorkflow` supports declarative YAML
sub-agents and automatic parent-workspace forwarding.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast

from pydantic_ai import Agent
from pydantic_ai.agent.spec import AgentSpec, CapabilitySpec
from pydantic_ai.capabilities import CAPABILITY_TYPES, AbstractCapability
from pydantic_ai.models import Model
from pydantic_ai.tools import RunContext
from pydantic_ai.usage import UsageLimits
from pydantic_ai.workspaces import ReadOnlyWorkspace
from pydantic_core import to_jsonable_python

from ara._shims.main.model_spec import _resolve_model_spec
from ara._shims.main.sub_agents import AraModelResolver


def _build_workflow_agent(entry: dict[str, Any]) -> tuple[Any, bool]:
    """Build a `(WorkflowAgent, read_only)` pair from a YAML workflow-agent mapping."""
    from pydantic_ai_harness.dynamic_workflow import WorkflowAgent

    from ara._shims.main import has_capability_shim, resolve_capability_type
    from ara.main import AGENTS_DIR, load_agent

    read_only = bool(entry.get("read_only", False))
    name = entry.get("name")
    description = entry.get("description")

    spec_ref = entry.get("spec")
    if spec_ref is not None:
        spec_path = Path(spec_ref)
        if not spec_path.is_file():
            spec_path = AGENTS_DIR / f"{spec_ref}.yaml"
        model_override = (
            _resolve_model_spec(entry["model"], settings=entry.get("settings"))
            if "model" in entry
            else None
        )
        sub_agent = load_agent(spec_path, model=model_override)
        return WorkflowAgent(sub_agent, name=name, description=description), read_only

    if not name or not description:
        raise ValueError(
            "Inline DynamicWorkflow agents require both `name` and `description` "
            "(or a sibling `spec:` YAML reference)."
        )

    raw_caps = entry.get("capabilities") or []
    spec_dict: dict[str, Any] = {
        "name": name,
        "description": description,
        "capabilities": raw_caps,
    }
    if "instructions" in entry:
        spec_dict["instructions"] = entry["instructions"]

    agent_spec = AgentSpec.model_validate(spec_dict)
    custom: list[type[AbstractCapability[Any]]] = []
    seen: set[str] = set()
    for cap in agent_spec.capabilities:
        if cap.name in seen:
            continue
        if cap.name in CAPABILITY_TYPES and not has_capability_shim(cap.name):
            continue
        cls = resolve_capability_type(cap.name)
        if cls is not None:
            custom.append(cls)
            seen.add(cap.name)

    resolved_model = (
        _resolve_model_spec(entry["model"], settings=entry.get("settings"))
        if "model" in entry
        else None
    )

    sub_agent = Agent.from_spec(
        agent_spec,
        custom_capability_types=custom,
        model=resolved_model,
        capabilities=[AraModelResolver()],
    )
    return WorkflowAgent(sub_agent, name=name, description=description), read_only


def build_dynamic_workflow_type() -> type[AbstractCapability[Any]]:
    """Build a YAML-loadable `DynamicWorkflow` that forwards `ctx.workspace` to sub-agents."""
    from pydantic_ai_harness.dynamic_workflow import DynamicWorkflow, DynamicWorkflowToolset
    from pydantic_ai_harness.dynamic_workflow._toolset import (
        _MODEL_SAFE_EXCEPTION_MESSAGE_TYPES,
        ServingModelRecorder,
        cancel_pending_output,
        find_deny_unanswered,
        resumable_output_reason,
    )

    class _WorkspaceDynamicWorkflowToolset(DynamicWorkflowToolset[Any]):
        def __init__(self, *args: Any, read_only_agents: frozenset[str] = frozenset(), **kwargs: Any) -> None:
            self._read_only_agents = read_only_agents
            super().__init__(*args, **kwargs)

        async def get_tools(self, ctx: RunContext[Any]) -> dict[str, Any]:
            tools = await super().get_tools(ctx)
            # SHIM(pydantic-ai-harness): `run_workflow` returns dynamic script output
            # with no static schema, so `IncludeToolReturnSchemas(tools='all')` emits
            # a UserWarning unless `include_return_schema=False` is set on the tool def.
            # Remove when: `DynamicWorkflowToolset.get_tools()` sets `include_return_schema=False`.
            tool = tools.get(self.tool_name)
            if tool is not None and tool.tool_def.include_return_schema is None:
                tools = {
                    **tools,
                    self.tool_name: replace(
                        tool, tool_def=replace(tool.tool_def, include_return_schema=False)
                    ),
                }
            return tools

        async def _run_sub_agent(self, agent_name: str, task: str, ctx: RunContext[Any]) -> Any:
            ctx_model = ctx.model
            inherited_model = (
                cast("Model[Any]", ctx_model)
                if self.inherit_model and isinstance(ctx_model, Model)
                else None
            )
            serving_model = ServingModelRecorder()
            usage_limits = self.sub_agent_usage_limits
            if usage_limits is None and self.forward_usage:
                usage_limits = ctx.usage_limits
            deny = find_deny_unanswered(ctx)

            # Forward the active parent workspace so workspace-backed workflow
            # sub-agents (FileSystem, Shell, RepoContext) work without duplicating
            # LocalWorkspace paths, enforcing ReadOnlyWorkspace for read-only roles.
            workspace = None
            if ctx.workspace is not None and ctx.workspace.attached:
                workspace = (
                    ReadOnlyWorkspace(ctx.workspace)
                    if agent_name in self._read_only_agents
                    else ctx.workspace
                )

            try:
                result = await self._by_name[agent_name].agent.run(
                    task,
                    deps=ctx.deps,
                    model=inherited_model,
                    usage=ctx.usage if self.forward_usage else None,
                    usage_limits=usage_limits,
                    workspace=workspace,
                    capabilities=[serving_model, *([deny] if deny is not None else [])],
                )
                reason = resumable_output_reason(result.output)
                if reason is None:
                    return to_jsonable_python(result.output)
                await cancel_pending_output(result.output, serving_model)
            except Exception as exc:
                message = f"sub-agent {agent_name!r} raised {type(exc).__name__}"
                if isinstance(exc, _MODEL_SAFE_EXCEPTION_MESSAGE_TYPES):
                    message = f"{message}: {exc}"
                raise RuntimeError(message) from exc
            raise RuntimeError(
                f"sub-agent {agent_name!r} {reason}; a workflow script cannot resume it, "
                "so do the task another way, or without this sub-agent"
            )

    @dataclass(init=False)
    class _SpecDynamicWorkflow(DynamicWorkflow[Any]):
        _read_only_agents: frozenset[str]

        def __init__(
            self,
            *args: Any,
            read_only_agents: frozenset[str] = frozenset(),
            **kwargs: Any,
        ) -> None:
            self._read_only_agents = read_only_agents
            super().__init__(*args, **kwargs)

        @classmethod
        def get_serialization_name(cls) -> str:
            return "DynamicWorkflow"

        def get_toolset(self) -> DynamicWorkflowToolset[Any]:
            return _WorkspaceDynamicWorkflowToolset(
                agents=self._catalog,
                tool_name=self.tool_name,
                max_agent_calls=self.max_agent_calls,
                max_retries=self.max_retries,
                forward_usage=self.forward_usage,
                inherit_model=self.inherit_model,
                sub_agent_usage_limits=self.sub_agent_usage_limits,
                resource_limits=self.resource_limits,
                call_scheduler=self.call_scheduler,
                toolset_id=self.id,
                owning_capability=self,
                read_only_agents=self._read_only_agents,
            )

        @classmethod
        def from_spec(
            cls,
            *,
            agents: list[dict[str, Any]],
            sub_agent_usage_limits: dict[str, Any] | None = None,
            **kwargs: Any,
        ) -> DynamicWorkflow[Any]:
            built_agents: list[Any] = []
            read_only_names: set[str] = set()
            for entry in agents:
                wf_agent, is_ro = _build_workflow_agent(entry)
                built_agents.append(wf_agent)
                if is_ro and wf_agent.resolved_name:
                    read_only_names.add(str(wf_agent.resolved_name))

            parsed_limits = (
                UsageLimits(**sub_agent_usage_limits)
                if isinstance(sub_agent_usage_limits, dict)
                else None
            )
            return cls(
                agents=built_agents,
                sub_agent_usage_limits=parsed_limits,
                read_only_agents=frozenset(read_only_names),
                **kwargs,
            )

    return _SpecDynamicWorkflow
