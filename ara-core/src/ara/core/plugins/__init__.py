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
    ACTIVE_HOSTS_VAR,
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
    bind_active_hosts,
    reset_active_hosts,
    safe_capability_id,
)
from ara.core.plugins.generation import (
    LoadedExtension,
    PluginGeneration,
    extract_static_tool_names,
    toolset_static_names,
)
from ara.core.plugins.lifespan import LifespanHandle
from ara.core.plugins.loader import (
    coerce_extension,
    config_fingerprint,
    load_extension_from_file,
    load_prompt_template,
    load_source_module,
    validate_capability_instance,
    validate_extension_config,
)
from ara.core.plugins.registry import PluginRegistry

__all__ = [
    "ACTIVE_HOSTS_VAR",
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
    "bind_active_hosts",
    "coerce_extension",
    "config_fingerprint",
    "extract_static_tool_names",
    "load_extension_from_file",
    "load_prompt_template",
    "load_source_module",
    "reset_active_hosts",
    "safe_capability_id",
    "toolset_static_names",
    "validate_capability_instance",
    "validate_extension_config",
]
