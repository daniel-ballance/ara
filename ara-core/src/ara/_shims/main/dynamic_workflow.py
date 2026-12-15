"""YAML-spec adapter for `pydantic_ai_harness.DynamicWorkflow`.

SHIM(pydantic-ai-harness): `DynamicWorkflow` expects live `Agent` / `WorkflowAgent`
instances rather than YAML definitions, and the workflow toolset
does not yet forward `ctx.workspace` to child runs (upstream #13135).
Remove when: `pydantic_ai_harness.DynamicWorkflow` supports declarative YAML
sub-agents and automatic parent-workspace forwarding.
"""

from contextvars import ContextVar
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast

from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.agent.spec import AgentSpec
from pydantic_ai.capabilities import AbstractCapability, CombinedCapability
from pydantic_ai.tools import RunContext, ToolAnnotations
from pydantic_ai.toolsets import ToolsetTool, WrapperToolset
from pydantic_ai.usage import UsageLimits
from pydantic_ai.workspaces import ReadOnlyWorkspace, Workspace

from ara._shims.main._models import ModelSpec, resolve_model_spec
from ara._shims.main._spec import load_agent_spec
from ara.agent_spec import active_spec_binding, bind_agent_spec, construct_agent_from_spec

_EMPTY_CAPABILITY: CombinedCapability[Any] = CombinedCapability([])

# A workflow catalog is shared between runs. Never cache a parent's workspace on the agent.
_WORKFLOW_WORKSPACE: ContextVar[Workspace | None] = ContextVar("ara_workflow_workspace", default=None)


class _WorkflowToolset(WrapperToolset[Any]):
    @property
    def id(self) -> str | None:
        return self.wrapped.id

    async def call_tool(
        self, name: str, tool_args: dict[str, Any], ctx: RunContext[Any], tool: ToolsetTool[Any],
    ) -> Any:
        with _WORKFLOW_WORKSPACE.set(ctx.workspace):
            return await super().call_tool(name, tool_args, ctx, tool)

    async def get_tools(self, ctx: RunContext[Any]) -> dict[str, ToolsetTool[Any]]:
        # SHIM(pydantic-ai-harness): run_workflow returns dynamic script output with no static schema.
        # Remove when: DynamicWorkflow opts out of IncludeToolReturnSchemas for this tool.
        tools = dict(await super().get_tools(ctx))
        for name, tool in tools.items():
            definition = tool.tool_def
            tools[name] = replace(tool, tool_def=replace(
                definition,
                include_return_schema=definition.include_return_schema or False,
                annotations=replace(definition.annotations or ToolAnnotations(), long_running=True),
            ))
        return tools


class _LazyWorkflowAgent:
    """Defer full `Agent` + toolset construction for a workflow sub-agent until first invocation."""

    output_type: Any = str

    def __init__(
        self,
        spec: AgentSpec,
        *,
        read_only: bool = False,
        model_spec: str | ModelSpec | None = None,
        model_settings: dict[str, Any] | None = None,
    ) -> None:
        self._read_only = read_only
        self._binding = active_spec_binding()
        self._spec = spec
        self._model_spec = model_spec
        self._model_settings = model_settings
        self._agent: Agent[None, str] | None = None
        self.name: str | None = spec.name
        self.description: str | None = spec.description if isinstance(spec.description, str) else None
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
            self._agent = construct_agent_from_spec(self._spec, model=resolved_model, binding=self._binding)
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
        workspace = _WORKFLOW_WORKSPACE.get()
        if workspace is not None and workspace.attached:
            kwargs["workspace"] = ReadOnlyWorkspace(workspace) if self._read_only else workspace
        return await self.resolve().run(*args, **kwargs)

    def __getattr__(self, item: str) -> Any:
        return getattr(self.resolve(), item)


class _WorkflowEntry(BaseModel):
    """Options shared by inline and file-backed workflow agents."""

    spec: str | None = None
    name: str | None = None
    description: str | None = None
    read_only: bool = False
    allow_output_schema: bool = False
    model: str | ModelSpec | None = None
    settings: dict[str, Any] | None = None


def _build_workflow_agent(entry: dict[str, Any]) -> Any:
    """Build a `WorkflowAgent` from a YAML workflow-agent mapping."""
    from pydantic_ai_harness.dynamic_workflow import WorkflowAgent

    options = _WorkflowEntry.model_validate(entry)
    if options.spec is not None:
        from ara.packages import resolve_agent_spec

        binding = active_spec_binding()
        spec_path = resolve_agent_spec(options.spec, workspace_dir=binding.workspace_dir if binding else Path.cwd())
        spec = load_agent_spec(spec_path)
        if binding is not None:
            spec = bind_agent_spec(spec, binding=binding)
    else:
        if not options.name or not options.description:
            raise ValueError(
                "Inline DynamicWorkflow agents require both `name` and `description` "
                "(or a sibling `spec:` YAML reference)."
            )
        spec = AgentSpec.model_validate({
            "name": options.name,
            "description": options.description,
            "capabilities": entry.get("capabilities") or [],
            **({"instructions": entry["instructions"]} if "instructions" in entry else {}),
        })
    lazy_agent = _LazyWorkflowAgent(
        spec, read_only=options.read_only, model_spec=options.model, model_settings=options.settings,
    )
    return WorkflowAgent(
        cast(Any, lazy_agent), name=options.name, description=options.description,
        allow_output_schema=options.allow_output_schema,
    )


def build_dynamic_workflow_type() -> type[AbstractCapability[Any]]:
    """Build a YAML-loadable `DynamicWorkflow` that forwards `ctx.workspace` to sub-agents."""
    from pydantic_ai_harness.dynamic_workflow import DynamicWorkflow

    @dataclass(init=False)
    class _SpecDynamicWorkflow(DynamicWorkflow[Any]):
        @classmethod
        def get_serialization_name(cls) -> str:
            return "DynamicWorkflow"

        def get_toolset(self) -> Any:
            return _WorkflowToolset(super().get_toolset())

        @classmethod
        def from_spec(
            cls,
            *,
            agents: list[dict[str, Any]],
            sub_agent_usage_limits: dict[str, Any] | None = None,
            **kwargs: Any,
        ) -> DynamicWorkflow[Any]:
            parsed_limits = (
                UsageLimits(**sub_agent_usage_limits)
                if isinstance(sub_agent_usage_limits, dict)
                else None
            )
            return cls(
                agents=[_build_workflow_agent(entry) for entry in agents],
                sub_agent_usage_limits=parsed_limits,
                **kwargs,
            )

    return _SpecDynamicWorkflow
