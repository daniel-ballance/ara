"""Minimal-scope Slack App Manifest generator for Ara personal and specialist bots."""

from __future__ import annotations

from typing import Any

from ara.core.bots.models import BotProfile

_COLOR_HEX: dict[str, str] = {
    "emerald": "#0f766e",
    "amber": "#b45309",
    "violet": "#5b21b6",
    "blue": "#1d4ed8",
    "rose": "#be123c",
    "cyan": "#0e7490",
    "orange": "#c2410c",
    "indigo": "#3730a3",
}


def generate_slack_manifest(bot: BotProfile) -> dict[str, Any]:
    """Generate a ready-to-paste Slack Socket Mode App Manifest JSON tailored to `bot.kind`."""
    is_personal = bot.kind == "personal" and not bot.slack.allow_channels
    scopes = [
        "chat:write",
        "files:read",
        "files:write",
        "im:history",
        "im:read",
        "im:write",
        "users:read",
    ]
    bot_events = ["message.im", "app_home_opened"]
    if not is_personal:
        scopes.extend(
            [
                "app_mentions:read",
                "channels:history",
                "channels:read",
                "groups:history",
                "groups:read",
                "reactions:write",
            ]
        )
        bot_events.extend(["app_mention", "message.channels", "message.groups"])

    return {
        "_metadata": {"major_version": 1, "minor_version": 1},
        "display_information": {
            "name": bot.display_name[:35],
            "description": (bot.description or f"Ara {bot.kind} bot")[:140],
            "background_color": _COLOR_HEX.get(bot.color, "#1a1a2e"),
        },
        "features": {
            "app_home": {
                "home_tab_enabled": True,
                "messages_tab_enabled": True,
                "messages_tab_read_only_enabled": False,
            },
            "bot_user": {
                "display_name": bot.display_name[:35],
                "always_online": True,
            },
        },
        "oauth_config": {"scopes": {"bot": sorted(set(scopes))}},
        "settings": {
            "event_subscriptions": {"bot_events": sorted(set(bot_events))},
            "interactivity": {"is_enabled": True},
            "org_deploy_enabled": False,
            "socket_mode_enabled": True,
            "token_rotation_enabled": False,
        },
    }
