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

from ara.core.a2ui.custom_components import CustomUIComponentSpec
from ara.core.plugins.contract import (
    _ACTIVE_HOSTS_VAR,
    ActionHandler,
    CapabilityFactory,
    CommandHandler,
    CommandSpec,
    ConfigT,
    EmptyConfig,
    Extension,
    ExtensionSource,
    Host,
    LifespanFactory,
    PluginLoadError,
    PluginSummary,
    PromptTemplate,
    ReloadResult,
    SlashCommand,
    StatusHandler,
    _safe_capability_id,
    bind_active_hosts,
    reset_active_hosts,
)
from ara.core.plugins.generation import (
    LoadedExtension,
    PluginGeneration,
    _extract_static_tool_names,
    _toolset_static_names,
    extract_static_tool_names,
)
from ara.core.plugins.lifespan import LifespanHandle
from ara.core.plugins.loader import (
    _coerce_extension,
    _config_fingerprint,
    _load_extension_from_file,
    _load_prompt_template,
    _validate_capability_instance,
    _validate_extension_config,
    load_extension_from_file,
    load_source_module,
)
from ara.core.plugins.registry import PluginRegistry

__all__ = [
    "ActionHandler",
    "CapabilityFactory",
    "CommandHandler",
    "CommandSpec",
    "ConfigT",
    "CustomUIComponentSpec",
    "EmptyConfig",
    "Extension",
    "ExtensionSource",
    "Host",
    "LifespanFactory",
    "LifespanHandle",
    "LoadedExtension",
    "PluginGeneration",
    "PluginLoadError",
    "PluginRegistry",
    "PluginSummary",
    "PromptTemplate",
    "ReloadResult",
    "SlashCommand",
    "StatusHandler",
    "_ACTIVE_HOSTS_VAR",
    "_coerce_extension",
    "_config_fingerprint",
    "_extract_static_tool_names",
    "_load_extension_from_file",
    "_load_prompt_template",
    "_safe_capability_id",
    "_toolset_static_names",
    "_validate_capability_instance",
    "_validate_extension_config",
    "bind_active_hosts",
    "extract_static_tool_names",
    "load_extension_from_file",
    "load_source_module",
    "reset_active_hosts",
]
