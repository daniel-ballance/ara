"""Declarative Core Extension contract (`Extension`, `Host`, commands, actions, prompts)."""

from __future__ import annotations

import contextvars
import inspect
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol, TypeVar, cast, overload

from pydantic import BaseModel, Field
from pydantic_ai.capabilities import AbstractCapability, Capability, Hooks

lazy from a2ui.builder.core.base_node import ComponentBuilderNode
from ara.core.a2ui import ActionEvent, StatusChip
from ara.core.a2ui.custom_components import CustomUIComponentSpec, UIComponentCategory

ConfigT = TypeVar("ConfigT", bound=BaseModel)
HostConfigT = TypeVar("HostConfigT", bound=BaseModel, covariant=True)

ExtensionSource = Literal["builtin", "workspace", "user", "package"]

# Per-turn / per-command / per-action active Host mapping (keyed by extension name).
ACTIVE_HOSTS_VAR: contextvars.ContextVar[Mapping[str, Host[Any]] | None] = (
    contextvars.ContextVar("ara_active_hosts", default=None)
)

_CAP_ID_SAFE_RE = re.compile(r"[^a-zA-Z0-9._-]+")


def safe_capability_id(prefix: str, name: str) -> str:
    """Return a valid Pydantic AI capability id (guaranteed free of `:`)."""
    cleaned = _CAP_ID_SAFE_RE.sub("-", name).strip("-") or "ext"
    return f"{prefix}-{cleaned}"


def bind_active_hosts(hosts: Mapping[str, Host[Any]]) -> contextvars.Token[Mapping[str, Host[Any]] | None]:
    """Bind per-extension `Host` instances into the current execution context."""
    return ACTIVE_HOSTS_VAR.set(hosts)


def reset_active_hosts(token: contextvars.Token[Mapping[str, Host[Any]] | None]) -> None:
    """Restore previous active-hosts ContextVar binding."""
    ACTIVE_HOSTS_VAR.reset(token)


class Host(Protocol[HostConfigT]):
    """Public host facade passed to extension lifespans, commands, actions, and tools."""

    @property
    def name(self) -> str: ...

    @property
    def project_dir(self) -> Path: ...

    @property
    def workspace_dir(self) -> Path: ...

    @property
    def thread_id(self) -> str | None: ...

    @property
    def config(self) -> HostConfigT: ...

    @property
    def state(self) -> Any: ...

    @property
    def can_ask_user(self) -> bool: ...

    async def surface(
        self,
        local_id: str,
        *,
        root: ComponentBuilderNode | None = None,
        components: Sequence[dict[str, Any] | ComponentBuilderNode] | None = None,
        data_model: dict[str, Any] | None = None,
        send_data_model: bool = False,
        title: str | None = None,
        target: Literal["inline", "canvas"] = "inline",
        size: Literal["compact", "normal", "wide"] = "normal",
        page_id: str | None = None,
        page_title: str | None = None,
        replace: bool = True,
        reveal_hint: Literal["none", "auto", "user"] | None = None,
        thread_id: str | None = None,
    ) -> str: ...

    async def update_components(
        self,
        local_id: str,
        *,
        root: ComponentBuilderNode | None = None,
        components: Sequence[dict[str, Any] | ComponentBuilderNode] | None = None,
        title: str | None = None,
        remove_component_ids: Sequence[str] | None = None,
        thread_id: str | None = None,
    ) -> None: ...

    async def update_data_model(
        self,
        local_id: str,
        *,
        value: Any,
        path: str | None = None,
        thread_id: str | None = None,
    ) -> None: ...

    async def apply_canvas_template(
        self,
        name: str,
        *,
        data: Mapping[str, Any] | None = None,
        mode: Literal["replace", "append", "new_page"] | None = None,
        tile_ids: Sequence[str] | None = None,
        page_id: str | None = None,
        page_title: str | None = None,
        reveal_hint: Literal["none", "auto", "user"] = "auto",
        thread_id: str | None = None,
    ) -> list[str]: ...

    async def delete_surface(
        self,
        local_id: str,
        *,
        thread_id: str | None = None,
    ) -> None: ...

    async def remove_surface(
        self,
        local_id: str,
        *,
        thread_id: str | None = None,
    ) -> None: ...

    async def notify(
        self,
        text: str,
        *,
        level: str = "info",
        thread_id: str | None = None,
    ) -> None: ...

    async def refresh_status(self) -> None: ...

    async def ask_user(
        self,
        request: Any,
        *,
        thread_id: str | None = None,
    ) -> Any: ...

    async def send_prompt(
        self,
        text: str,
        *,
        thread_id: str | None = None,
    ) -> None: ...

    async def request_reload(self) -> ReloadResult: ...


CommandHandler = Callable[[Host[Any], str], Awaitable[None] | None]
ActionHandler = Callable[[Host[Any], ActionEvent], Awaitable[None] | None]
StatusHandler = Callable[[Host[Any]], StatusChip | Sequence[StatusChip]]
LifespanFactory = Callable[[Host[Any]], AbstractAsyncContextManager[Any]]
CapabilityFactory = Callable[[Host[Any]], AbstractCapability[Any] | None]


@dataclass(frozen=True, slots=True)
class SlashCommand:
    """One slash command registered by an `Extension` or prompt template."""

    name: str
    description: str
    handler: CommandHandler
    extension_name: str = ""

    def normalized_name(self) -> str:
        return self.name if self.name.startswith("/") else f"/{self.name}"


class CommandSpec(BaseModel):
    """Serializable descriptor for a slash command (`/help`, palettes, HTTP `/health`)."""

    name: str
    description: str
    source: str = ""


class PluginLoadError(BaseModel):
    """One non-fatal error encountered while loading or starting an extension or prompt."""

    source: str
    error: str


class PluginSummary(BaseModel):
    """Serializable summary of one loaded core extension (matches `ara-web` `PluginSummary`)."""

    name: str
    description: str = ""
    source: str = ""
    enabled: bool = True
    commands: list[str] = Field(default_factory=list)
    actions: list[str] = Field(default_factory=list)
    capability_count: int = 0
    has_status_chips: bool = False


class ReloadResult(BaseModel):
    """Structured summary returned by `AraRuntime.request_reload()` and `POST /reload`."""

    loaded: list[str] = Field(default_factory=list)
    plugins: list[PluginSummary] = Field(default_factory=list)
    prompts: list[str] = Field(default_factory=list)
    errors: list[PluginLoadError] = Field(default_factory=list)
    untrusted_workspace: bool = False
    untrusted_items: list[str] = Field(default_factory=list)
    applies_next_turn: bool = False
    kept_previous: bool = False


class PromptTemplate(BaseModel):
    """Reusable markdown prompt template discovered from `.ara/prompts/*.md`."""

    name: str
    description: str = ""
    body: str
    source: str = "prompt"

    def render(self, args: str) -> str:
        cleaned = args.strip()
        if "{{args}}" in self.body:
            return self.body.replace("{{args}}", cleaned)
        return f"{self.body.rstrip()}\n\n{cleaned}" if cleaned else self.body


class EmptyConfig(BaseModel):
    """Default empty Pydantic config model when an extension declares no `config=`."""


@dataclass(frozen=True, slots=True)
class _ToolReg:
    plain: bool
    func: Callable[..., Any]
    kwargs: dict[str, Any]


@dataclass(frozen=True, slots=True)
class _InstructionReg:
    item: Any


class Extension[ConfigT: BaseModel]:
    """Declarative, decorator-first `ara-core` extension built on `Capability` + `Hooks`.

    Identity is assigned from the loose filename stem or `ara.plugins` entry-point
    name when loaded (or passed via `name=` for programmatic built-ins).
    """

    def __init__(
        self,
        description: str = "",
        *,
        name: str | None = None,
        config: type[ConfigT] | None = None,
        instructions: str | None = None,
    ) -> None:
        self.name: str | None = name
        self.description: str = description
        self.config_model: type[BaseModel] | None = config
        self._tool_regs: list[_ToolReg] = []
        self._instruction_regs: list[_InstructionReg] = []
        if instructions is not None:
            self._instruction_regs.append(_InstructionReg(instructions))
        self._hooks: Hooks[Any] | None = None
        self._uses: list[AbstractCapability[Any] | CapabilityFactory] = []
        self._commands: list[SlashCommand] = []
        self._actions: dict[str, ActionHandler] = {}
        self._ui_components: dict[str, CustomUIComponentSpec] = {}
        self._status_handlers: list[StatusHandler] = []
        self._lifespan_factory: LifespanFactory | None = None
        self._config_fingerprint_fn: Callable[[], str] | None = None
        self._bound_name: str | None = name

    @property
    def hooks(self) -> Hooks[Any]:
        """Native `pydantic_ai.capabilities.Hooks` instance (created lazily on first access)."""
        if self._hooks is None:
            self._hooks = Hooks()
        return self._hooks

    @overload
    def tool(self, func: Callable[..., Any], /) -> Callable[..., Any]: ...

    @overload
    def tool(self, /, **kwargs: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]: ...

    def tool(self, func: Callable[..., Any] | None = None, /, **kwargs: Any) -> Any:
        """Register a `RunContext`-taking tool (forwarded to `Capability.tool`)."""
        def _register(fn: Callable[..., Any]) -> Callable[..., Any]:
            self._tool_regs.append(_ToolReg(plain=False, func=fn, kwargs=dict(kwargs)))
            return fn

        return _register if func is None else _register(func)

    @overload
    def tool_plain(self, func: Callable[..., Any], /) -> Callable[..., Any]: ...

    @overload
    def tool_plain(self, /, **kwargs: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]: ...

    def tool_plain(self, func: Callable[..., Any] | None = None, /, **kwargs: Any) -> Any:
        """Register a plain (no `RunContext`) tool (forwarded to `Capability.tool_plain`)."""
        def _register(fn: Callable[..., Any]) -> Callable[..., Any]:
            self._tool_regs.append(_ToolReg(plain=True, func=fn, kwargs=dict(kwargs)))
            return fn

        return _register if func is None else _register(func)

    def instructions(self, func: Callable[..., Any]) -> Callable[..., Any]:
        """Register a dynamic instruction provider (forwarded to `Capability.instructions`)."""
        self._instruction_regs.append(_InstructionReg(func))
        return func

    def use(self, cap_or_factory: AbstractCapability[Any] | CapabilityFactory) -> None:
        """Attach an upstream `AbstractCapability` or a runtime `Callable[[Host], AbstractCapability]`."""
        self._uses.append(cap_or_factory)

    def command(
        self,
        name: str,
        description: str = "",
    ) -> Callable[[CommandHandler], CommandHandler]:
        """Register a slash command handler with fixed signature `(host: Host, arg: str)`."""
        norm = name if name.startswith("/") else f"/{name}"

        def _register(fn: CommandHandler) -> CommandHandler:
            self._commands.append(SlashCommand(name=norm, description=description, handler=fn))
            return fn

        return _register

    def action(self, action_id: str) -> Callable[[ActionHandler], ActionHandler]:
        """Register a direct zero-LLM-token A2UI action handler `(host: Host, event: ActionEvent)`."""
        cleaned = action_id.strip()
        if not cleaned:
            raise ValueError("action_id must be non-empty")

        def _register(fn: ActionHandler) -> ActionHandler:
            self._actions[cleaned] = fn
            return fn

        return _register

    def ui_component(
        self,
        name: str,
        *,
        props: Mapping[str, Mapping[str, Any]],
        required: Sequence[str] = (),
        description: str = "",
        category: UIComponentCategory = "data",
        keywords: Sequence[str] = (),
        notes: str = "",
        example: Mapping[str, Any] | None = None,
    ) -> CustomUIComponentSpec:
        """Register an app-specific custom A2UI component schema for validation and LLM discovery."""
        spec = CustomUIComponentSpec(
            name=name,
            props={str(k): dict(v) for k, v in props.items()},
            required=tuple(required),
            description=description,
            category=category,
            keywords=tuple(str(kw).strip().lower() for kw in keywords if str(kw).strip()),
            notes=notes,
            example=dict(example) if example is not None else None,
            extension_name=self.name or "",
        )
        self._ui_components[spec.name] = spec
        return spec

    def status(self, fn: StatusHandler) -> StatusHandler:
        """Register a status chip provider `(host: Host) -> StatusChip | Sequence[StatusChip]`."""
        self._status_handlers.append(fn)
        return fn

    def lifespan(self, fn: Callable[[Host[Any]], Any]) -> Callable[[Host[Any]], Any]:
        """Register a runtime-scoped async lifespan (`async def lifespan(host): ... yield state`).

        Accepts either a plain async generator function (auto-wrapped with
        `contextlib.asynccontextmanager`) or an already-wrapped async context manager factory.
        """
        if inspect.isasyncgenfunction(fn):
            self._lifespan_factory = asynccontextmanager(fn)
        else:
            self._lifespan_factory = cast(LifespanFactory, fn)
        return fn

    def host(self, ctx: Any = None) -> Host[ConfigT]:
        """Return the active `Host` bound to the current turn, command, or action context."""
        del ctx
        hosts = ACTIVE_HOSTS_VAR.get()
        key = self._bound_name or self.name
        if hosts is None or key is None or key not in hosts:
            raise RuntimeError(
                f"Extension {key or '<unnamed>'!r} has no active Host in the current execution context."
            )
        return cast(Host[ConfigT], hosts[key])

    def materialize_capability(self, resolved_name: str) -> Capability[Any] | None:
        """Build an upstream `Capability(id=...)` lazily once `resolved_name` is known."""
        if not self._tool_regs and not self._instruction_regs:
            return None
        cap: Capability[Any] = Capability(id=safe_capability_id("ext", resolved_name))
        for reg in self._tool_regs:
            if reg.plain:
                cap.tool_plain(**reg.kwargs)(reg.func)
            else:
                cap.tool(**reg.kwargs)(reg.func)
        for inst in self._instruction_regs:
            if isinstance(inst.item, str):
                text = inst.item

                @cap.instructions
                def _static(_ctx: Any, _text: str = text) -> str:
                    return _text
            else:
                cap.instructions(inst.item)
        return cap

    def materialize_hooks(self, resolved_name: str) -> Hooks[Any] | None:
        """Return the extension's `Hooks` with its stable id if any hooks were accessed."""
        if self._hooks is None:
            return None
        self._hooks.id = safe_capability_id("ext", f"{resolved_name}-hooks")
        return self._hooks
