"""Shared Antigravity ACP subprocess arguments and session configuration parsing."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ara.providers.google_ai.provider import GoogleAIProvider

_THINKING_OPTION_IDS: frozenset[str] = frozenset(
    {"thinking", "thought_level", "reasoning_effort", "effort"}
)
_EFFORT_ORDER: tuple[str, ...] = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
_OFF_ALIASES: frozenset[str] = frozenset({"none", "off", "disabled", "false"})


@dataclass(frozen=True)
class ACPThinkingOption:
    """Advertised ACP session config option for thinking / reasoning effort."""

    config_id: str
    is_boolean: bool = False
    allowed_values: tuple[str, ...] = ()


def acp_command_args(provider: GoogleAIProvider) -> list[str]:
    args = ["acp", "--stdio", "--include-default-customizations=false"]
    if provider.disable_telemetry:
        args.append("--disable-telemetry")
    return args


def _iter_select_option_items(opt: Any) -> list[Any]:
    items: list[Any] = []
    for group_or_option in getattr(opt, "options", None) or ():
        nested = getattr(group_or_option, "options", None)
        items.extend((group_or_option,) if nested is None else nested)
    return items


def extract_model_options(config_options: Sequence[Any] | None) -> tuple[str | None, list[str]]:
    """Inspect `NewSessionResponse.config_options` for the model selector ID and model slugs."""
    for opt in config_options or ():
        opt_id = getattr(opt, "id", None) or getattr(opt, "config_id", None)
        if opt_id != "model" and getattr(opt, "category", None) != "model":
            continue
        values: list[str] = []
        pretty_map: dict[str, str] = {}
        for item in _iter_select_option_items(opt):
            value = getattr(item, "value", None)
            if not isinstance(value, str) or not value:
                continue
            values.append(value)
            label = getattr(item, "name", None)
            if isinstance(label, str) and label.strip():
                pretty_map[value] = label.strip()
        if pretty_map:
            from ara.providers import register_model_display_names

            register_model_display_names("google-ai", pretty_map)
        return str(opt_id), list(dict.fromkeys(values))
    return None, []


def extract_thinking_option(config_options: Sequence[Any] | None) -> ACPThinkingOption | None:
    """Inspect `NewSessionResponse.config_options` for the thinking/effort config option.

    SHIM(agy-acp): 1.5.20 advertises `thought_level`. Accept other effort IDs
    for manually installed ACP builds.
    Remove when: all supported agy builds advertise the same effort option.
    """
    for opt in config_options or ():
        opt_id = getattr(opt, "id", None) or getattr(opt, "config_id", None)
        if opt_id not in _THINKING_OPTION_IDS:
            continue
        opt_type = str(getattr(opt, "type", "") or "").lower()
        values = tuple(
            dict.fromkeys(
                str(value)
                for item in _iter_select_option_items(opt)
                if isinstance((value := getattr(item, "value", None)), str) and value
            )
        )
        return ACPThinkingOption(
            config_id=str(opt_id),
            is_boolean=(opt_type == "boolean"),
            allowed_values=values,
        )
    return None


def resolve_acp_thinking_value(
    thinking: object, option: ACPThinkingOption
) -> str | bool | None:
    """Map Pydantic AI unified `thinking` onto an advertised ACP config option value."""
    if option.is_boolean:
        return bool(thinking)
    if not option.allowed_values:
        return thinking if isinstance(thinking, (str, bool)) else bool(thinking)

    by_lower = {value.lower(): value for value in option.allowed_values}
    if thinking is False:
        for candidate in ("none", "off", "disabled", "false"):
            if candidate in by_lower:
                return by_lower[candidate]
        for level in _EFFORT_ORDER:
            if level in by_lower:
                return by_lower[level]
        return option.allowed_values[0]

    requested = "medium" if thinking is True else str(thinking).strip().lower()
    if requested in by_lower:
        return by_lower[requested]

    active_levels = [
        (idx, by_lower[level])
        for idx, level in enumerate(_EFFORT_ORDER)
        if level in by_lower and level not in _OFF_ALIASES
    ]
    if not active_levels:
        return option.allowed_values[0]
    req_idx = _EFFORT_ORDER.index(requested) if requested in _EFFORT_ORDER else _EFFORT_ORDER.index("medium")
    for idx, actual in active_levels:
        if idx >= req_idx:
            return actual
    return active_levels[-1][1]
