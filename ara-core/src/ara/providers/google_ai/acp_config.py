"""Shared Antigravity ACP subprocess arguments and session configuration parsing."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ara.providers.google_ai.provider import GoogleAIProvider


def acp_command_args(provider: GoogleAIProvider) -> list[str]:
    args = ["acp", "--stdio", "--include-default-customizations=false"]
    if provider.disable_telemetry:
        args.append("--disable-telemetry")
    return args


def extract_model_options(config_options: Sequence[Any] | None) -> tuple[str | None, list[str]]:
    """Inspect `NewSessionResponse.config_options` for the model selector ID and model slugs."""
    for opt in config_options or ():
        opt_id = getattr(opt, "id", None) or getattr(opt, "config_id", None)
        if opt_id != "model" and getattr(opt, "category", None) != "model":
            continue
        values: list[str] = []
        pretty_map: dict[str, str] = {}
        for group_or_option in getattr(opt, "options", None) or ():
            options = getattr(group_or_option, "options", None)
            for item in (group_or_option,) if options is None else options:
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
