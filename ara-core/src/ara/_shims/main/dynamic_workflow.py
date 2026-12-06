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
from pydantic_ai.agent.spec import AgentSpec
from pydantic_ai.capabilities import AbstractCapability, CombinedCapability
from pydantic_ai.models import Model
from pydantic_ai.tools import RunContext
from pydantic_ai.usage import UsageLimits
from pydantic_ai.workspaces import ReadOnlyWorkspace
from pydantic_core import to_jsonable_python

from ara._shims.main._models import resolve_model_spec
from ara._shims.main._spec import load_agent_spec
from ara.agent_spec import (
    _ACTIVE_SPEC_BINDING_VAR,
    _build_agent_from_spec,
    bind_agent_spec,
)

_EMPTY_CAPABILITY: CombinedCapability[Any] = CombinedCapability([])


class _LazyWorkflowAgent:
    """Defer full `Agent` + toolset construction for a workflow sub-agent until first invocation."""

    output_type: Any = str

    def __init__(
        self,
        spec: AgentSpec,
        *,
        model_spec: Any = None,
        model_settings: dict[str, Any] | None = None,
    ) -> None:
        self._binding = _ACTIVE_SPEC_BINDING_VAR.get()
        self._spec = spec
        self._model_spec = model_spec
        self._model_settings = model_settings
        self._agent: Agent[None, str] | None = None
        self.name: str | None = spec.name
        self.description: str | None = spec.description
        self._has_durability = any(
            cap.name.endswith("Durability") for cap in spec.capabilities
        )

    def resolve(self) -> Agent[None, str]:
        """Materialize and cache the underlying `Agent` on first use."""
        if self._agent is None:
            resolved_model = (
                resolve_model_spec(self._model_spec, settings=self._model_settings)
                if self._model_spec is not None
                else None
            )
            self._agent = _build_agent_from_spec(self._spec, model=resolved_model, binding=self._binding)
        return self._agent

    @property
    def root_capability(self) -> Any:
        if self._agent is not None:
            return self._agent.root_capability
        if self._has_durability:
            return self.resolve().root_capability
        return _EMPTY_CAPABILITY

    def output_json_schema(self, *, output_type: Any = None) -> dict[str, Any]:
        if output_type is None or output_type is str:
            return {"type": "string"}
        return self.resolve().output_json_schema(output_type=output_type)

    async def run(self, *args: Any, **kwargs: Any) -> Any:
        return await self.resolve().run(*args, **kwargs)

    def __getattr__(self, item: str) -> Any:
        return getattr(self.resolve(), item)


def _build_workflow_agent(entry: dict[str, Any]) -> tuple[Any, bool]:
    """Build a `(WorkflowAgent, read_only)` pair from a YAML workflow-agent mapping."""
    from pydantic_ai_harness.dynamic_workflow import WorkflowAgent

    read_only = bool(entry.get("read_only", False))
    name = entry.get("name")
    description = entry.get("description")
    model_spec = entry.get("model") if "model" in entry else None
    model_settings = entry.get("settings")

    spec_ref = entry.get("spec")
    if spec_ref is not None:
        from ara.packages import resolve_agent_spec

        binding = _ACTIVE_SPEC_BINDING_VAR.get()
        spec_path = resolve_agent_spec(spec_ref, workspace_dir=binding.workspace_dir if binding else Path.cwd())
        spec = load_agent_spec(spec_path)
        if binding is not None:
            spec = bind_agent_spec(spec, binding=binding)
        lazy_agent = _LazyWorkflowAgent(spec, model_spec=model_spec, model_settings=model_settings)
        return WorkflowAgent(cast(Any, lazy_agent), name=name, description=description), read_only

    if not name or not description:
        raise ValueError(
            "Inline DynamicWorkflow agents require both `name` and `description` "
            "(or a sibling `spec:` YAML reference)."
        )

    spec_dict: dict[str, Any] = {
        "name": name,
        "description": description,
        "capabilities": entry.get("capabilities") or [],
    }
    if "instructions" in entry:
        spec_dict["instructions"] = entry["instructions"]

    spec = AgentSpec.model_validate(spec_dict)
    lazy_agent = _LazyWorkflowAgent(spec, model_spec=model_spec, model_settings=model_settings)
    return WorkflowAgent(cast(Any, lazy_agent), name=name, description=description), read_only


def build_dynamic_workflow_type() -> type[AbstractCapability[Any]]:
    """Build a YAML-loadable `DynamicWorkflow` that forwards `ctx.workspace` to sub-agents."""
    from pydantic_ai_harness.dynamic_workflow import DynamicWorkflow, DynamicWorkflowToolset
    # SHIM(pydantic-ai-harness): `_run_sub_agent` override needs internal helpers from private `_toolset`
    # to mirror upstream error filtering, serving-model recording, and resumable-output cancellation.
    # Remove when: `DynamicWorkflowToolset._run_sub_agent` forwards `ctx.workspace` natively.
    from pydantic_ai_harness.dynamic_workflow._toolset import (
        _MODEL_SAFE_EXCEPTION_MESSAGE_TYPES,
        ServingModelRecorder,
        cancel_pending_output,
        find_deny_unanswered,
        resumable_output_reason,
    )

    class _WorkspaceDynamicWorkflowToolset(DynamicWorkflowToolset[Any]):
        def __init__(
            self,
            *args: Any,
            read_only_agents: frozenset[str] = frozenset(),
            **kwargs: Any,
        ) -> None:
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
