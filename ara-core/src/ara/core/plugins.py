"""UI-framework-free core plugin system for `ara-core`.

Core plugins live in `.ara/plugins/*.py`, `~/.ara/plugins/*.py`, or `ara.plugins`
entry points (plus zero-code markdown prompt templates in `.ara/prompts/*.md`
and `~/.ara/prompts/*.md`).

Plugins extend the runtime and communicate with *any* connected interface purely
through protocol data:
  - `capabilities()` -> Pydantic AI `AbstractCapability` instances
  - `commands()`     -> Slash commands executed in `ara-core`
  - `status_chips()` -> Structured `StatusChip` badges (never Rich/HTML markup)
  - A2UI surfaces    -> Emitted via `ctx.emit_surface()` / `ctx.patch_surface()`

Interface-specific visual tweaks (Textual themes, custom Textual A2UI widgets,
React components) belong to interface customizations, never core plugins.
"""

from __future__ import annotations

import importlib.metadata
import inspect
import types
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, Field
from pydantic_ai.capabilities import AbstractCapability

from ara.core.a2ui import StatusChip


class PluginContext(Protocol):
    """Protocol-level host context passed to core plugin slash commands."""

    @property
    def workspace_dir(self) -> Path: ...

    async def emit_surface(
        self,
        surface_id: str,
        *,
        title: str | None = None,
        components: list[dict[str, Any]] | None = None,
        data: dict[str, Any] | None = None,
        replace: bool = True,
    ) -> None: ...

    async def patch_surface(
        self,
        surface_id: str,
        patch: list[dict[str, Any]],
    ) -> None: ...

    async def publish_status(self) -> None: ...

    async def notify(self, text: str, *, level: str = "info") -> None: ...

    async def send_prompt(self, prompt: str) -> None: ...


CommandHandler = Callable[[PluginContext, str], Awaitable[None] | None]


@dataclass(frozen=True, slots=True)
class SlashCommand:
    """One slash command registered by an `AraPlugin`."""

    name: str
    description: str
    handler: CommandHandler

    def normalized_name(self) -> str:
        return self.name if self.name.startswith("/") else f"/{self.name}"


class CommandSpec(BaseModel):
    """Serializable descriptor for a core plugin command (for `/help`, palettes, and HTTP `/health`)."""

    name: str
    description: str
    source: str = ""


class PluginLoadError(BaseModel):
    """One non-fatal error encountered while loading a plugin or prompt template."""

    source: str
    error: str


class PluginSummary(BaseModel):
    """Serializable summary of one loaded core plugin."""

    name: str
    description: str = ""
    commands: list[str] = Field(default_factory=list)
    capability_count: int = 0
    has_status_chips: bool = False


class ReloadResult(BaseModel):
    """Summary returned by `PluginRegistry.reload()`."""

    loaded: list[str] = Field(default_factory=list)
    prompts: list[str] = Field(default_factory=list)
    errors: list[PluginLoadError] = Field(default_factory=list)


class PromptTemplate(BaseModel):
    """Reusable markdown prompt template discovered from `.ara/prompts/*.md`."""

    name: str
    description: str = ""
    body: str

    def render(self, args: str) -> str:
        cleaned = args.strip()
        if "{{args}}" in self.body:
            return self.body.replace("{{args}}", cleaned)
        return f"{self.body.rstrip()}\n\n{cleaned}" if cleaned else self.body


class AraPlugin:
    """Base class for portable, UI-framework-free `ara-core` plugins."""

    name: str = "unnamed"
    description: str = ""

    def on_attach(self, runtime: Any) -> None:
        """Optional hook called when the plugin is attached to an `AraRuntime`."""

    async def aclose(self) -> None:
        """Optional async cleanup hook called on runtime shutdown or reload."""

    def capabilities(self) -> Sequence[AbstractCapability[Any]]:
        return ()

    def commands(self) -> Sequence[SlashCommand]:
        return ()

    def status_chips(self) -> Sequence[StatusChip]:
        return ()


class PluginRegistry:
    """Discovers and hot-reloads core `AraPlugin`s and `.ara/prompts/*.md` templates."""

    def __init__(
        self,
        *,
        plugin_dirs: Sequence[Path] = (),
        prompt_dirs: Sequence[Path] = (),
        builtins: Sequence[AraPlugin] = (),
        load_entry_points: bool = True,
    ) -> None:
        self._plugin_dirs = [p.expanduser() for p in plugin_dirs]
        self._prompt_dirs = [p.expanduser() for p in prompt_dirs]
        self._builtins = list(builtins)
        self._load_entry_points = load_entry_points
        self._plugins: list[AraPlugin] = []
        self._prompts: dict[str, PromptTemplate] = {}
        self._errors: list[PluginLoadError] = []
        self._reload_counter = 0

    @classmethod
    def for_workspace(
        cls,
        workspace_dir: Path,
        *,
        builtins: Sequence[AraPlugin] = (),
        load_entry_points: bool = True,
    ) -> PluginRegistry:
        root = workspace_dir.resolve()
        home = Path.home()
        return cls(
            plugin_dirs=[root / ".ara" / "plugins", home / ".ara" / "plugins"],
            prompt_dirs=[root / ".ara" / "prompts", home / ".ara" / "prompts"],
            builtins=builtins,
            load_entry_points=load_entry_points,
        )

    @property
    def plugins(self) -> tuple[AraPlugin, ...]:
        return tuple(self._plugins)

    @property
    def prompts(self) -> dict[str, PromptTemplate]:
        return dict(self._prompts)

    @property
    def errors(self) -> tuple[PluginLoadError, ...]:
        return tuple(self._errors)

    def reload(self) -> ReloadResult:
        """Hot-reload plugin files, entry points, and markdown prompt templates in place."""
        self._reload_counter += 1
        loaded: list[AraPlugin] = list(self._builtins)
        prompts: dict[str, PromptTemplate] = {}
        errors: list[PluginLoadError] = []
        seen_names: set[str] = {p.name for p in loaded}

        for directory in self._plugin_dirs:
            if not directory.is_dir():
                continue
            for path in sorted(directory.glob("*.py")):
                if path.name.startswith("_"):
                    continue
                try:
                    found = _load_plugins_from_file(path, generation=self._reload_counter)
                except Exception as exc:
                    errors.append(
                        PluginLoadError(source=str(path), error=f"{type(exc).__name__}: {exc}")
                    )
                    continue
                for plugin in found:
                    if plugin.name not in seen_names:
                        loaded.append(plugin)
                        seen_names.add(plugin.name)

        if self._load_entry_points:
            for ep in importlib.metadata.entry_points(group="ara.plugins"):
                try:
                    obj = ep.load()
                    found = _coerce_plugins(obj, fallback_name=ep.name)
                except Exception as exc:
                    errors.append(
                        PluginLoadError(
                            source=f"entrypoint:{ep.name}",
                            error=f"{type(exc).__name__}: {exc}",
                        )
                    )
                    continue
                for plugin in found:
                    if plugin.name not in seen_names:
                        loaded.append(plugin)
                        seen_names.add(plugin.name)

        for directory in self._prompt_dirs:
            if not directory.is_dir():
                continue
            for path in sorted(directory.glob("*.md")):
                if path.name.startswith("_"):
                    continue
                try:
                    tpl = _load_prompt_template(path)
                except Exception as exc:
                    errors.append(
                        PluginLoadError(source=str(path), error=f"{type(exc).__name__}: {exc}")
                    )
                    continue
                prompts.setdefault(tpl.name.lower(), tpl)

        self._plugins = loaded
        self._prompts = prompts
        self._errors = errors
        return ReloadResult(
            loaded=[p.name for p in loaded],
            prompts=sorted(prompts.keys()),
            errors=errors,
        )

    def capabilities(self) -> list[AbstractCapability[Any]]:
        caps: list[AbstractCapability[Any]] = []
        for plugin in self._plugins:
            caps.extend(plugin.capabilities())
        return caps

    def commands(self) -> dict[str, SlashCommand]:
        cmds: dict[str, SlashCommand] = {}
        for tpl in self._prompts.values():
            cmd_name = f"/{tpl.name}"

            async def _run_prompt(ctx: PluginContext, arg: str, _tpl: PromptTemplate = tpl) -> None:
                await ctx.send_prompt(_tpl.render(arg))

            cmds[cmd_name.lower()] = SlashCommand(
                name=cmd_name,
                description=tpl.description or f"Prompt template: {tpl.name}",
                handler=_run_prompt,
            )

        for plugin in self._plugins:
            for cmd in plugin.commands():
                cmds[cmd.normalized_name().lower()] = cmd
        return cmds

    def command_specs(self) -> list[CommandSpec]:
        specs: list[CommandSpec] = []
        seen: set[str] = set()
        for plugin in self._plugins:
            for cmd in plugin.commands():
                norm = cmd.normalized_name().lower()
                seen.add(norm)
                specs.append(CommandSpec(name=norm, description=cmd.description, source=plugin.name))
        for tpl in self._prompts.values():
            norm = f"/{tpl.name}".lower()
            if norm not in seen:
                specs.append(
                    CommandSpec(
                        name=norm,
                        description=tpl.description or f"Prompt template: {tpl.name}",
                        source="prompt",
                    )
                )
        return specs

    def status_chips(self) -> list[StatusChip]:
        chips: list[StatusChip] = []
        for plugin in self._plugins:
            chips.extend(plugin.status_chips())
        return chips

    def summaries(self) -> list[PluginSummary]:
        return [
            PluginSummary(
                name=p.name,
                description=p.description,
                commands=[c.normalized_name() for c in p.commands()],
                capability_count=len(p.capabilities()),
                has_status_chips=bool(p.status_chips()),
            )
            for p in self._plugins
        ]


def _load_plugins_from_file(path: Path, *, generation: int) -> list[AraPlugin]:
    module_name = f"_ara_plugin_{path.stem}_{generation}"
    module = types.ModuleType(module_name)
    module.__file__ = str(path)
    source = path.read_text(encoding="utf-8")
    exec(compile(source, str(path), "exec"), module.__dict__)

    if hasattr(module, "PLUGINS"):
        return _coerce_plugins(getattr(module, "PLUGINS"), fallback_name=path.stem)
    if hasattr(module, "PLUGIN"):
        return _coerce_plugins(getattr(module, "PLUGIN"), fallback_name=path.stem)
    if hasattr(module, "create_plugin") and callable(module.create_plugin):
        return _coerce_plugins(module.create_plugin(), fallback_name=path.stem)

    discovered: list[AraPlugin] = []
    for _, obj in inspect.getmembers(module, inspect.isclass):
        if (
            issubclass(obj, AraPlugin)
            and obj is not AraPlugin
            and obj.__module__ == module_name
        ):
            inst = obj()
            if inst.name == "unnamed":
                inst.name = path.stem
            discovered.append(inst)
    return discovered


def _coerce_plugins(obj: Any, *, fallback_name: str) -> list[AraPlugin]:
    if isinstance(obj, AraPlugin):
        if obj.name == "unnamed":
            obj.name = fallback_name
        return [obj]
    if isinstance(obj, type) and issubclass(obj, AraPlugin):
        inst = obj()
        if inst.name == "unnamed":
            inst.name = fallback_name
        return [inst]
    if callable(obj):
        return _coerce_plugins(obj(), fallback_name=fallback_name)
    if isinstance(obj, Sequence) and not isinstance(obj, (str, bytes)):
        out: list[AraPlugin] = []
        for item in obj:
            out.extend(_coerce_plugins(item, fallback_name=fallback_name))
        return out
    raise TypeError(f"Expected AraPlugin (or factory/sequence), got {type(obj).__name__}")


def _load_prompt_template(path: Path) -> PromptTemplate:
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
    return PromptTemplate(name=path.stem, description=description, body=body)
