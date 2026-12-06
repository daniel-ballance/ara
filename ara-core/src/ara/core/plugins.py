"""UI-framework-free core extension system for `ara-core`.

Extensions compose upstream `pydantic_ai.capabilities.Capability` and
`pydantic_ai.capabilities.Hooks` directly while adding Ara protocol primitives:
  - `@ext.tool` / `@ext.tool_plain` / `@ext.instructions` -> `Capability`
  - `ext.hooks` -> native `Hooks`
  - `ext.use(cap_or_factory)` -> arbitrary `AbstractCapability` or `Callable[[Host], AbstractCapability]`
  - `@ext.lifespan` -> runtime-scoped async context manager in a dedicated clean-context task
  - `@ext.command` -> slash commands executed in `ara-core`
  - `@ext.action` -> direct zero-LLM-token A2UI button/choice handlers
  - `@ext.status` -> structured `StatusChip` badges

Discovery spans workspace `.ara/plugins/*.py` (trust-gated), `~/.ara/plugins/*.py`,
and `ara.plugins` entry points, plus `.ara/prompts/*.md`, `~/.ara/prompts/*.md`,
and package `prompts/*.md` templates. Disabled extensions are never imported.
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import importlib
import importlib.metadata
import inspect
import re
import sys
import threading
import types
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Generic, Literal, Protocol, TypeVar, overload
from uuid import uuid4

from pydantic import BaseModel, Field, ValidationError
from pydantic_ai.capabilities import AbstractCapability, Capability, Hooks
from pydantic_ai.toolsets import AbstractToolset, FunctionToolset
from pydantic_core import to_json

lazy from a2ui.builder.core.base_node import ComponentBuilderNode
from ara.core.a2ui import ActionEvent, StatusChip
from ara.plugin_config import is_plugin_enabled, plugin_raw_config, read_plugin_configs
from ara.trust import discover_untrusted_project_items, is_workspace_trusted

ConfigT = TypeVar("ConfigT", bound=BaseModel)

ExtensionSource = Literal["builtin", "workspace", "user", "package"]

# Per-turn / per-command / per-action active Host mapping (keyed by extension name).
_ACTIVE_HOSTS_VAR: contextvars.ContextVar[Mapping[str, Host[Any]] | None] = (
    contextvars.ContextVar("ara_active_hosts", default=None)
)

_LOAD_LOCKS: dict[str, threading.RLock] = {}
_LOAD_LOCKS_GUARD = threading.Lock()
_CAP_ID_SAFE_RE = re.compile(r"[^a-zA-Z0-9._-]+")


def _safe_capability_id(prefix: str, name: str) -> str:
    """Return a valid Pydantic AI capability id (guaranteed free of `:`)."""
    cleaned = _CAP_ID_SAFE_RE.sub("-", name).strip("-") or "ext"
    return f"{prefix}-{cleaned}"


def _load_lock(module_name: str) -> threading.RLock:
    with _LOAD_LOCKS_GUARD:
        return _LOAD_LOCKS.setdefault(module_name, threading.RLock())


def bind_active_hosts(hosts: Mapping[str, Host[Any]]) -> contextvars.Token[Mapping[str, Host[Any]] | None]:
    """Bind per-extension `Host` instances into the current execution context."""
    return _ACTIVE_HOSTS_VAR.set(hosts)


def reset_active_hosts(token: contextvars.Token[Mapping[str, Host[Any]] | None]) -> None:
    """Restore previous active-hosts ContextVar binding."""
    _ACTIVE_HOSTS_VAR.reset(token)


class Host(Protocol[ConfigT]):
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
    def config(self) -> ConfigT: ...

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


# ── Declarative Extension API ────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class _ToolReg:
    plain: bool
    func: Callable[..., Any]
    kwargs: dict[str, Any]


@dataclass(frozen=True, slots=True)
class _InstructionReg:
    item: Any


class Extension(Generic[ConfigT]):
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
            self._lifespan_factory = fn  # type: ignore[assignment]
        return fn

    def host(self, ctx: Any = None) -> Host[ConfigT]:
        """Return the active `Host` bound to the current turn, command, or action context."""
        del ctx
        hosts = _ACTIVE_HOSTS_VAR.get()
        key = self._bound_name or self.name
        if hosts is None or key is None or key not in hosts:
            raise RuntimeError(
                f"Extension {key or '<unnamed>'!r} has no active Host in the current execution context."
            )
        return hosts[key]  # type: ignore[return-value]

    def materialize_capability(self, resolved_name: str) -> Capability[Any] | None:
        """Build an upstream `Capability(id=...)` lazily once `resolved_name` is known."""
        if not self._tool_regs and not self._instruction_regs:
            return None
        cap: Capability[Any] = Capability(id=_safe_capability_id("ext", resolved_name))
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
        self._hooks.id = _safe_capability_id("ext", f"{resolved_name}-hooks")
        return self._hooks


# ── Lifespan Task Runner ─────────────────────────────────────────────────────


class LifespanHandle:
    """Runs an extension's `@ext.lifespan` enter+exit inside one clean-context `asyncio.Task`."""

    def __init__(
        self,
        name: str,
        factory: LifespanFactory,
        host: Any,
        *,
        start_timeout: float = 15.0,
        stop_timeout: float = 15.0,
    ) -> None:
        self.name = name
        self._factory = factory
        self._host = host
        self._start_timeout = start_timeout
        self._stop_timeout = stop_timeout
        self._task: asyncio.Task[None] | None = None
        self._ready = asyncio.Event()
        self._stop = asyncio.Event()
        self._startup_error: BaseException | None = None
        self.state: Any = None
        self.started: bool = False

    async def start(self) -> Any:
        """Enter the lifespan in a fresh-context task and return the yielded state."""
        if self.started:
            return self.state

        async def _runner() -> None:
            cm = self._factory(self._host)
            entered = False
            try:
                self.state = await cm.__aenter__()
                entered = True
            except BaseException as exc:
                self._startup_error = exc
                self._ready.set()
                return
            self._ready.set()
            try:
                await self._stop.wait()
            finally:
                if entered:
                    try:
                        await cm.__aexit__(None, None, None)
                    except BaseException:
                        pass

        # Fresh empty Context prevents inheriting command sinks or turn thread IDs.
        self._task = asyncio.create_task(
            _runner(),
            name=f"ara-ext-lifespan-{self.name}",
            context=contextvars.Context(),
        )
        try:
            await asyncio.wait_for(self._ready.wait(), timeout=self._start_timeout)
        except BaseException:
            # Clean up owner task on timeout or caller cancellation so it is never stranded.
            await self.stop()
            raise
        if self._startup_error is not None:
            err = self._startup_error
            await self.stop()
            raise err
        self.started = True
        return self.state

    async def stop(self) -> None:
        """Signal the lifespan task to exit cleanly, cancelling if teardown exceeds timeout."""
        task = self._task
        self._task = None
        self.started = False
        if task is None:
            return
        self._stop.set()
        if task.done():
            return
        cancelled = False
        if not self._ready.is_set():
            # Runner is still inside `__aenter__` and will never observe `_stop`;
            # cancel immediately instead of stalling for the full `stop_timeout`.
            task.cancel()
        else:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=self._stop_timeout)
                return
            except TimeoutError:
                task.cancel()
            except asyncio.CancelledError:
                cancelled = True
                task.cancel()
        # Drain cancelled lifespan task even across repeated direct Task.cancel() deliveries.
        while not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=2.0)
                break
            except asyncio.CancelledError:
                cancelled = True
                task.cancel()
            except BaseException:
                break
        if cancelled:
            raise asyncio.CancelledError


# ── Loaded Extension & Refcounted Generation ─────────────────────────────────


@dataclass
class LoadedExtension:
    """One admitted extension inside a `PluginGeneration`."""

    name: str
    extension: Extension[Any]
    source: ExtensionSource
    source_label: str
    fingerprint: str
    config_fingerprint: str
    config_value: BaseModel
    capability: Capability[Any] | None = None
    hooks: Hooks[Any] | None = None
    resolved_uses: list[AbstractCapability[Any]] = field(default_factory=list)
    lifespan: LifespanHandle | None = None
    host: Any = None
    started: bool = False
    instance_uid: str = field(default_factory=lambda: uuid4().hex[:16])

    def all_capabilities(self) -> list[AbstractCapability[Any]]:
        caps: list[AbstractCapability[Any]] = []
        if self.capability is not None:
            caps.append(self.capability)
        if self.hooks is not None:
            caps.append(self.hooks)
        caps.extend(self.resolved_uses)
        return caps

    def commands(self) -> list[SlashCommand]:
        return [
            SlashCommand(
                name=c.normalized_name(),
                description=c.description,
                handler=c.handler,
                extension_name=self.name,
            )
            for c in self.extension._commands
        ]

    def summary(self) -> PluginSummary:
        return PluginSummary(
            name=self.name,
            description=self.extension.description,
            source=self.source,
            enabled=True,
            commands=[c.normalized_name() for c in self.extension._commands],
            actions=sorted(self.extension._actions.keys()),
            capability_count=len(self.all_capabilities()) or (
                (1 if self.capability is not None else 0)
                + (1 if self.hooks is not None else 0)
                + len(self.extension._uses)
            ),
            has_status_chips=bool(self.extension._status_handlers),
        )


@dataclass
class PluginGeneration:
    """Immutable, refcounted snapshot of active extensions, prompts, commands, and actions."""

    generation_id: int
    extensions: tuple[LoadedExtension, ...] = ()
    prompts: dict[str, PromptTemplate] = field(default_factory=dict)
    errors: tuple[PluginLoadError, ...] = ()
    untrusted_workspace: bool = False
    untrusted_items: tuple[str, ...] = ()
    refcount: int = 0
    retired: bool = False
    _drain_event: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    _by_name: dict[str, LoadedExtension] = field(init=False, repr=False)
    _command_table: dict[str, tuple[str, SlashCommand]] = field(init=False, repr=False)
    _action_table: dict[tuple[str, str], tuple[LoadedExtension, ActionHandler]] = field(
        init=False, repr=False
    )

    def __post_init__(self) -> None:
        self._by_name = {ext.name: ext for ext in self.extensions}
        self._command_table = self._build_command_table()
        self._action_table = self._build_action_table()

    def _build_command_table(self) -> dict[str, tuple[str, SlashCommand]]:
        table: dict[str, tuple[str, SlashCommand]] = {}
        # Prompts register first; explicit extension commands override prompt names.
        for tpl in self.prompts.values():
            norm = f"/{tpl.name}".lower()

            async def _run_prompt(host: Host[Any], arg: str, _tpl: PromptTemplate = tpl) -> None:
                await host.send_prompt(_tpl.render(arg))

            table[norm] = (
                tpl.source,
                SlashCommand(
                    name=norm,
                    description=tpl.description or f"Prompt template: {tpl.name}",
                    handler=_run_prompt,
                    extension_name="ara",
                ),
            )
        # Non-builtins register before core `ara` so core management commands can never be hijacked.
        ordered = [e for e in self.extensions if e.name != "ara"] + [
            e for e in self.extensions if e.name == "ara"
        ]
        for loaded in ordered:
            for cmd in loaded.commands():
                norm = cmd.normalized_name().lower()
                table[norm] = (loaded.name, cmd)
        return table

    def _build_action_table(self) -> dict[tuple[str, str], tuple[LoadedExtension, ActionHandler]]:
        table: dict[tuple[str, str], tuple[LoadedExtension, ActionHandler]] = {}
        for loaded in self.extensions:
            for action_id, handler in loaded.extension._actions.items():
                table[(loaded.name, action_id)] = (loaded, handler)
        return table

    def get(self, name: str) -> LoadedExtension | None:
        return self._by_name.get(name)

    def acquire(self) -> None:
        self.refcount += 1

    def release(self) -> None:
        self.refcount = max(0, self.refcount - 1)
        if self.retired and self.refcount == 0:
            self._drain_event.set()

    def mark_retired(self) -> None:
        self.retired = True
        if self.refcount == 0:
            self._drain_event.set()

    async def wait_drained(self) -> None:
        await self._drain_event.wait()

    def hosts_map(self) -> dict[str, Host[Any]]:
        return {ext.name: ext.host for ext in self.extensions if ext.host is not None}

    def commands(self) -> dict[str, SlashCommand]:
        return {name: cmd for name, (_src, cmd) in self._command_table.items()}

    def command_specs(self) -> list[CommandSpec]:
        return [
            CommandSpec(name=name, description=cmd.description, source=src)
            for name, (src, cmd) in self._command_table.items()
        ]

    def resolve_action(
        self, extension_name: str, action_id: str
    ) -> tuple[LoadedExtension, ActionHandler] | None:
        return self._action_table.get((extension_name, action_id))

    def capabilities(self) -> list[AbstractCapability[Any]]:
        caps: list[AbstractCapability[Any]] = []
        for ext in self.extensions:
            caps.extend(ext.all_capabilities())
        return caps

    def status_chips(self) -> list[StatusChip]:
        chips: list[StatusChip] = []
        for loaded in self.extensions:
            if loaded.host is None:
                continue
            for fn in loaded.extension._status_handlers:
                try:
                    out = fn(loaded.host)
                except Exception:
                    continue
                if isinstance(out, StatusChip):
                    chips.append(out)
                elif isinstance(out, Sequence) and not isinstance(out, (str, bytes)):
                    chips.extend(c for c in out if isinstance(c, StatusChip))
        return chips

    def summaries(self) -> list[PluginSummary]:
        return [ext.summary() for ext in self.extensions]

    def static_tool_names(self) -> dict[str, str]:
        """Return `{tool_name: extension_name}` for statically inspectable tools."""
        seen: dict[str, str] = {}
        for loaded in self.extensions:
            for tool_name in _extract_static_tool_names(loaded):
                seen[tool_name] = loaded.name
        return seen


def _extract_static_tool_names(loaded: LoadedExtension) -> list[str]:
    names: list[str] = []
    if loaded.capability is not None:
        ts = loaded.capability.get_toolset()
        if isinstance(ts, FunctionToolset):
            names.extend(ts.tools.keys())
    for cap in loaded.resolved_uses:
        try:
            ts = cap.get_toolset()
        except Exception:
            continue
        names.extend(_toolset_static_names(ts))
    # Also inspect raw static `ext._uses` before start() runs.
    if not loaded.resolved_uses:
        for item in loaded.extension._uses:
            if isinstance(item, AbstractCapability):
                try:
                    ts = item.get_toolset()
                except Exception:
                    continue
                names.extend(_toolset_static_names(ts))
    return names


def _toolset_static_names(toolset: Any) -> list[str]:
    if isinstance(toolset, FunctionToolset):
        return list(toolset.tools.keys())
    inner = getattr(toolset, "toolsets", None)
    if isinstance(inner, Sequence):
        out: list[str] = []
        for child in inner:
            out.extend(_toolset_static_names(child))
        return out
    wrapped = getattr(toolset, "wrapped", None)
    if wrapped is not None:
        return _toolset_static_names(wrapped)
    return []


# ── Harness-Aligned Loose Module Loader ──────────────────────────────────────


def _module_key(path: Path, code: bytes) -> str:
    digest = hashlib.sha256(str(path.resolve()).encode() + b"\0" + code).hexdigest()[:12]
    return f"_ara_ext_{path.stem}_{digest}"


def load_source_module(path: Path) -> tuple[types.ModuleType, str]:
    """Load a loose Python file using Harness `capability_creation._validate` discipline.

    Registers the module in `sys.modules` under a path+content-hash key so
    `from __future__ import annotations` resolves cleanly for Pydantic models
    and tools, uses `compile(..., dont_inherit=True)`, and rolls back
    `sys.modules` on any `BaseException`.
    """
    code = path.read_bytes()
    content_hash = hashlib.sha256(code).hexdigest()[:16]
    mod_name = _module_key(path, code)
    module = types.ModuleType(mod_name)
    module.__file__ = str(path.resolve())
    compiled = compile(code, str(path), "exec", dont_inherit=True)

    lock = _load_lock(mod_name)
    with lock:
        had_prev = mod_name in sys.modules
        prev = sys.modules.get(mod_name)
        sys.modules[mod_name] = module
        try:
            exec(compiled, module.__dict__)
        except BaseException:
            if sys.modules.get(mod_name) is module:
                if had_prev:
                    sys.modules[mod_name] = prev  # type: ignore[assignment]
                else:
                    sys.modules.pop(mod_name, None)
            raise
    return module, content_hash


def _validate_capability_instance(cap: AbstractCapability[Any]) -> None:
    """Run Harness-aligned static getter validation on a bare `AbstractCapability`."""
    inst = cap.get_instructions()
    if inst is not None:
        items = [inst] if isinstance(inst, str) or callable(inst) else list(inst)
        for item in items:
            if not isinstance(item, str) and not callable(item) and not hasattr(item, "content"):
                raise TypeError(f"Invalid get_instructions() item: {type(item).__name__}")
    ts = cap.get_toolset()
    if ts is not None and not isinstance(ts, AbstractToolset) and not callable(ts):
        raise TypeError(f"get_toolset() returned invalid type {type(ts).__name__}")
    ms = cap.get_model_settings()
    if ms is not None and not callable(ms) and not isinstance(ms, Mapping):
        raise TypeError(f"get_model_settings() returned invalid type {type(ms).__name__}")


def _coerce_extension(obj: Any, *, name: str) -> Extension[Any]:
    """Normalize an exported `Extension`, factory, or bare `AbstractCapability` into an `Extension`."""
    if isinstance(obj, Extension):
        return obj
    if isinstance(obj, AbstractCapability):
        _validate_capability_instance(obj)
        wrapped: Extension[Any] = Extension(
            description=getattr(obj, "description", None) or f"Capability: {type(obj).__name__}"
        )
        wrapped.use(obj)
        return wrapped
    if isinstance(obj, type) and issubclass(obj, AbstractCapability):
        instance = obj()
        return _coerce_extension(instance, name=name)
    if callable(obj):
        return _coerce_extension(obj(), name=name)
    raise TypeError(
        f"Extension {name!r} must export `ext = Extension(...)`, `create_extension()`, "
        f"or an `AbstractCapability` subclass; got {type(obj).__name__}"
    )


def _load_extension_from_file(path: Path, *, name: str) -> tuple[Extension[Any], str]:
    module, content_hash = load_source_module(path)
    try:
        if hasattr(module, "ext"):
            return _coerce_extension(getattr(module, "ext"), name=name), content_hash
        if hasattr(module, "create_extension") and callable(module.create_extension):
            return _coerce_extension(module.create_extension(), name=name), content_hash

        # Fallback: single bare `AbstractCapability` subclass defined in this file.
        caps: list[type[AbstractCapability[Any]]] = []
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if (
                issubclass(obj, AbstractCapability)
                and obj is not AbstractCapability
                and obj.__module__ == module.__name__
            ):
                caps.append(obj)
        if len(caps) == 1:
            return _coerce_extension(caps[0], name=name), content_hash
        if len(caps) > 1:
            names = ", ".join(sorted(c.__name__ for c in caps))
            raise ValueError(f"Expected one AbstractCapability subclass or `ext`, found: {names}")
        raise ValueError(
            "Module must define `ext = Extension(...)`, `create_extension()`, "
            "or a single `AbstractCapability` subclass"
        )
    except BaseException:
        # Roll back module registration if validation/coercion fails.
        if sys.modules.get(module.__name__) is module:
            sys.modules.pop(module.__name__, None)
        raise


def _load_prompt_template(path: Path, *, source: str = "prompt") -> PromptTemplate:
    text = path.read_text(encoding="utf-8").strip()
    description = ""
    body = text
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            frontmatter, body = parts[1], parts[2].strip()
            for line in frontmatter.splitlines():
                if line.strip().lower().startswith("description:"):
                    description = line.split(":", 1)[1].strip().strip("\"'")
                    break
    if not description:
        first_line = next((ln.strip().lstrip("# ") for ln in body.splitlines() if ln.strip()), "")
        description = first_line[:60]
    return PromptTemplate(name=path.stem, description=description, body=body, source=source)


def _config_fingerprint(raw_cfg: dict[str, Any], ext: Extension[Any]) -> str:
    extra = ""
    if ext._config_fingerprint_fn is not None:
        try:
            extra = ext._config_fingerprint_fn()
        except Exception:
            extra = ""
    payload = to_json(raw_cfg) + b"\0" + extra.encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


def _validate_extension_config(
    ext: Extension[Any], raw_cfg: dict[str, Any]
) -> BaseModel:
    model = ext.config_model or EmptyConfig
    return model.model_validate(raw_cfg)


# ── Plugin Registry ──────────────────────────────────────────────────────────


class PluginRegistry:
    """Discovers, validates, and builds refcounted `PluginGeneration` snapshots."""

    def __init__(
        self,
        *,
        workspace_dir: Path | None = None,
        plugin_dirs: Sequence[tuple[Path, ExtensionSource]] | Sequence[Path] = (),
        prompt_dirs: Sequence[Path] = (),
        builtins: Sequence[Extension[Any]] = (),
        load_entry_points: bool = True,
        trust_workspace_override: bool | None = None,
        allow_project_code: bool = True,
    ) -> None:
        self._workspace_dir = workspace_dir.resolve() if workspace_dir is not None else None
        self._explicit_plugin_dirs: list[tuple[Path, ExtensionSource]] = [
            (item[0].expanduser(), item[1])
            if isinstance(item, tuple)
            else (item.expanduser(), "user")
            for item in plugin_dirs
        ]
        self._explicit_prompt_dirs = [p.expanduser() for p in prompt_dirs]
        self._builtins: list[Extension[Any]] = list(builtins)
        self._load_entry_points = load_entry_points
        self._trust_override = trust_workspace_override
        self._allow_project_code = allow_project_code
        self._generation_counter = 0
        self._current = PluginGeneration(generation_id=0)

    @classmethod
    def for_workspace(
        cls,
        workspace_dir: Path,
        *,
        builtins: Sequence[Extension[Any]] = (),
        load_entry_points: bool = True,
        trust_workspace_override: bool | None = None,
    ) -> PluginRegistry:
        return cls(
            workspace_dir=workspace_dir.resolve(),
            builtins=builtins,
            load_entry_points=load_entry_points,
            trust_workspace_override=trust_workspace_override,
        )

    @property
    def workspace_dir(self) -> Path | None:
        return self._workspace_dir

    @property
    def builtins(self) -> tuple[Extension[Any], ...]:
        return tuple(self._builtins)

    @property
    def explicit_plugin_dirs(self) -> tuple[tuple[Path, ExtensionSource], ...]:
        return tuple(self._explicit_plugin_dirs)

    @property
    def load_entry_points(self) -> bool:
        return self._load_entry_points

    @property
    def trust_override(self) -> bool | None:
        return self._trust_override

    @property
    def current(self) -> PluginGeneration:
        return self._current

    @property
    def plugins(self) -> tuple[LoadedExtension, ...]:
        return self._current.extensions

    @property
    def prompts(self) -> dict[str, PromptTemplate]:
        return dict(self._current.prompts)

    @property
    def errors(self) -> tuple[PluginLoadError, ...]:
        return self._current.errors

    def set_builtins(self, builtins: Sequence[Extension[Any]]) -> None:
        self._builtins = list(builtins)

    def _is_trusted(self) -> bool:
        if not self._allow_project_code or self._workspace_dir is None:
            return False
        if self._trust_override is not None:
            return self._trust_override
        return is_workspace_trusted(self._workspace_dir)

    def prepare(
        self,
        *,
        previous: PluginGeneration | None = None,
        base_tool_names: Iterable[str] = (),
        builtins_override: Sequence[Extension[Any]] | None = None,
    ) -> tuple[PluginGeneration, ReloadResult]:
        """Discover and validate a candidate `PluginGeneration` without mutating `self._current`."""
        self._generation_counter += 1
        gen_id = self._generation_counter
        prev_gen = previous if previous is not None else self._current

        trusted = self._is_trusted()
        untrusted_items: list[str] = (
            discover_untrusted_project_items(self._workspace_dir)
            if (self._workspace_dir is not None and self._allow_project_code and not trusted)
            else []
        )

        # Activate user uv overlay lazily only when entry points are enabled.
        if self._load_entry_points:
            try:
                from ara.packages import activate_overlay

                activate_overlay()
                importlib.invalidate_caches()
            except Exception:
                pass

        configs = read_plugin_configs(self._workspace_dir, trusted=trusted)
        loaded: list[LoadedExtension] = []
        errors: list[PluginLoadError] = []
        seen_names: set[str] = set()
        used_tools: dict[str, str] = {t: "<agent>" for t in base_tool_names}

        def _try_admit(
            name: str,
            source: ExtensionSource,
            source_label: str,
            fingerprint: str,
            loader: Callable[[], Extension[Any]],
            *,
            preloaded_ext: Extension[Any] | None = None,
        ) -> None:
            if name in seen_names:
                return
            if name != "ara" and not is_plugin_enabled(name, configs):
                seen_names.add(name)
                return

            raw_cfg = plugin_raw_config(name, configs)
            # Reuse unchanged already-loaded extension from previous generation (warm MCP, etc.)
            prev_loaded = prev_gen.get(name) if prev_gen is not None else None
            if (
                prev_loaded is not None
                and prev_loaded.source == source
                and prev_loaded.fingerprint == fingerprint
                and prev_loaded.started
            ):
                fp_target = preloaded_ext if preloaded_ext is not None else prev_loaded.extension
                cfg_fp = _config_fingerprint(raw_cfg, fp_target)
                if prev_loaded.config_fingerprint == cfg_fp:
                    # Still verify no tool-name collision against newly added plugins.
                    new_tools = _extract_static_tool_names(prev_loaded)
                    clash = [t for t in new_tools if t in used_tools and used_tools[t] != name]
                    if clash:
                        errors.append(
                            PluginLoadError(
                                source=source_label,
                                error=f"Duplicate tool name(s) {clash} already provided by {used_tools[clash[0]]!r}",
                            )
                        )
                        return
                    for t in new_tools:
                        used_tools[t] = name
                    loaded.append(prev_loaded)
                    seen_names.add(name)
                    return

            try:
                ext = preloaded_ext if preloaded_ext is not None else loader()
                cfg_fp = _config_fingerprint(raw_cfg, ext)
                cfg_val = _validate_extension_config(ext, raw_cfg)
                ext._bound_name = name
                cap = ext.materialize_capability(name)
                hooks = ext.materialize_hooks(name)
                entry = LoadedExtension(
                    name=name,
                    extension=ext,
                    source=source,
                    source_label=source_label,
                    fingerprint=fingerprint,
                    config_fingerprint=cfg_fp,
                    config_value=cfg_val,
                    capability=cap,
                    hooks=hooks,
                )
                new_tools = _extract_static_tool_names(entry)
                clash = [t for t in new_tools if t in used_tools]
                if clash:
                    raise ValueError(
                        f"Duplicate tool name(s) {clash} already provided by {used_tools[clash[0]]!r}"
                    )
                for t in new_tools:
                    used_tools[t] = name
                loaded.append(entry)
                seen_names.add(name)
            except ValidationError as exc:
                errors.append(
                    PluginLoadError(source=source_label, error=f"Config validation failed: {exc}")
                )
            except BaseException as exc:
                if isinstance(exc, KeyboardInterrupt):
                    raise
                errors.append(
                    PluginLoadError(source=source_label, error=f"{type(exc).__name__}: {exc}")
                )

        # 1. Builtins (core `ara`, `mcp`, etc.) — `ara` is reserved and always first.
        active_builtins = list(builtins_override) if builtins_override is not None else list(self._builtins)
        for builtin in active_builtins:
            bname = builtin.name or "builtin"
            bfp = (
                f"builtin:{bname}"
                if builtin._config_fingerprint_fn is not None
                else f"builtin:{id(builtin)}"
            )
            _try_admit(
                bname,
                "builtin",
                f"builtin:{bname}",
                bfp,
                lambda _b=builtin: _b,
                preloaded_ext=builtin,
            )

        # 2. Loose directories: workspace `.ara/plugins/` (when trusted) > `~/.ara/plugins/`.
        scan_dirs: list[tuple[Path, ExtensionSource]] = []
        if self._explicit_plugin_dirs:
            scan_dirs.extend(self._explicit_plugin_dirs)
        elif self._workspace_dir is not None:
            if trusted:
                scan_dirs.append((self._workspace_dir / ".ara" / "plugins", "workspace"))
            scan_dirs.append((Path.home() / ".ara" / "plugins", "user"))

        for directory, src in scan_dirs:
            if not directory.is_dir():
                continue
            for path in sorted(directory.glob("*.py")):
                if path.name.startswith("_"):
                    continue
                stem = path.stem
                if stem == "ara":
                    errors.append(
                        PluginLoadError(
                            source=str(path),
                            error="Plugin name 'ara' is reserved for core commands.",
                        )
                    )
                    continue
                if stem in seen_names:
                    continue
                if not is_plugin_enabled(stem, configs):
                    seen_names.add(stem)
                    continue
                try:
                    file_hash = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
                except OSError as exc:
                    errors.append(PluginLoadError(source=str(path), error=str(exc)))
                    continue
                _try_admit(
                    stem,
                    src,
                    str(path),
                    f"file:{path.resolve()}:{file_hash}",
                    lambda _p=path, _n=stem: _load_extension_from_file(_p, name=_n)[0],
                )

        # 3. Installed `ara.plugins` entry points.
        if self._load_entry_points:
            for ep in importlib.metadata.entry_points(group="ara.plugins"):
                ep_name = ep.name
                if ep_name == "ara":
                    errors.append(
                        PluginLoadError(
                            source=f"entrypoint:{ep_name}",
                            error="Plugin name 'ara' is reserved for core commands.",
                        )
                    )
                    continue
                if ep_name in seen_names:
                    continue
                if not is_plugin_enabled(ep_name, configs):
                    seen_names.add(ep_name)
                    continue
                _try_admit(
                    ep_name,
                    "package",
                    f"entrypoint:{ep_name}",
                    f"ep:{ep.value}",
                    lambda _ep=ep, _n=ep_name: _coerce_extension(_ep.load(), name=_n),
                )

        # 4. Prompts: workspace `.ara/prompts/` > `~/.ara/prompts/` > package `prompts/`.
        prompts: dict[str, PromptTemplate] = {}
        prompt_dirs: list[tuple[Path, str]] = []
        if self._explicit_prompt_dirs:
            prompt_dirs.extend((d, "prompt") for d in self._explicit_prompt_dirs)
        elif self._workspace_dir is not None:
            prompt_dirs.append((self._workspace_dir / ".ara" / "prompts", "workspace"))
            prompt_dirs.append((Path.home() / ".ara" / "prompts", "user"))
        if self._load_entry_points:
            try:
                from ara.packages import discover_resource_subdirs

                for pkg_name, pdir in discover_resource_subdirs("prompts"):
                    prompt_dirs.append((pdir, f"pkg:{pkg_name}"))
            except Exception:
                pass

        for pdir, psrc in prompt_dirs:
            if not pdir.is_dir():
                continue
            for path in sorted(pdir.glob("*.md")):
                if path.name.startswith("_"):
                    continue
                try:
                    tpl = _load_prompt_template(path, source=psrc)
                except Exception as exc:
                    errors.append(
                        PluginLoadError(source=str(path), error=f"{type(exc).__name__}: {exc}")
                    )
                    continue
                prompts.setdefault(tpl.name.lower(), tpl)

        generation = PluginGeneration(
            generation_id=gen_id,
            extensions=tuple(loaded),
            prompts=prompts,
            errors=tuple(errors),
            untrusted_workspace=bool(untrusted_items),
            untrusted_items=tuple(untrusted_items),
        )
        result = ReloadResult(
            loaded=[e.name for e in loaded],
            plugins=generation.summaries(),
            prompts=sorted(prompts.keys()),
            errors=list(errors),
            untrusted_workspace=bool(untrusted_items),
            untrusted_items=list(untrusted_items),
        )
        return generation, result

    def commit(self, generation: PluginGeneration) -> PluginGeneration:
        """Atomically replace `self._current` and return the previous generation."""
        old = self._current
        self._current = generation
        return old

    def reload(self, *, base_tool_names: Iterable[str] = ()) -> ReloadResult:
        """Synchronous prepare+commit for offline validation and test initialization."""
        gen, result = self.prepare(base_tool_names=base_tool_names)
        self.commit(gen)
        return result

    # Convenience proxies to `self._current`
    def capabilities(self) -> list[AbstractCapability[Any]]:
        return self._current.capabilities()

    def commands(self) -> dict[str, SlashCommand]:
        return self._current.commands()

    def command_specs(self) -> list[CommandSpec]:
        return self._current.command_specs()

    def status_chips(self) -> list[StatusChip]:
        return self._current.status_chips()

    def summaries(self) -> list[PluginSummary]:
        return self._current.summaries()
