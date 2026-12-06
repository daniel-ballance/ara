"""Refcounted `PluginGeneration` snapshots and static tool-name inspection."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from pydantic import BaseModel
from pydantic_ai.capabilities import AbstractCapability, Capability, Hooks
from pydantic_ai.toolsets import FunctionToolset

from ara.core.a2ui import StatusChip
from ara.core.a2ui.custom_components import CustomUIComponentSpec
from ara.core.plugins.contract import (
    ActionHandler,
    CommandSpec,
    Extension,
    ExtensionSource,
    Host,
    PluginLoadError,
    PluginSummary,
    PromptTemplate,
    SlashCommand,
)
from ara.core.plugins.lifespan import LifespanHandle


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
    custom_ui_components: dict[str, CustomUIComponentSpec] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._by_name = {ext.name: ext for ext in self.extensions}
        self._command_table = self._build_command_table()
        self._action_table = self._build_action_table()
        self.custom_ui_components = self._build_ui_component_table()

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

    def _build_ui_component_table(self) -> dict[str, CustomUIComponentSpec]:
        table: dict[str, CustomUIComponentSpec] = {}
        for loaded in self.extensions:
            for comp_name, spec in loaded.extension._ui_components.items():
                stamped = spec if spec.extension_name == loaded.name else spec.model_copy(
                    update={"extension_name": loaded.name}
                )
                table[comp_name] = stamped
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


def extract_static_tool_names(loaded: LoadedExtension) -> list[str]:
    """Extract statically declared tool names for duplicate-tool collision checks."""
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


_extract_static_tool_names = extract_static_tool_names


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
