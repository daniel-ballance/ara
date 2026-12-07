"""Slack AG-UI streaming + A2UI Block Kit Socket Mode bridge for Ara Bots."""

from ara.core.slack.block_kit import (
    CompiledSlackBlocks,
    build_app_home_view,
    build_interrupt_blocks,
    compile_a2ui_to_blocks,
    encode_a2ui_action_id,
    encode_interrupt_action_id,
    live_board_url,
    parse_slack_action_id,
)
from ara.core.slack.bridge import SlackBotBridge, SlackBridgeManager, SlackTurnBackend
from ara.core.slack.client import SlackApiError, SlackSocketClient, SlackWebClient, SocketStatus
from ara.core.slack.manifest import generate_slack_manifest

__all__ = [
    "CompiledSlackBlocks",
    "SlackApiError",
    "SlackBotBridge",
    "SlackBridgeManager",
    "SlackSocketClient",
    "SlackTurnBackend",
    "SlackWebClient",
    "SocketStatus",
    "build_app_home_view",
    "build_interrupt_blocks",
    "compile_a2ui_to_blocks",
    "encode_a2ui_action_id",
    "encode_interrupt_action_id",
    "generate_slack_manifest",
    "live_board_url",
    "parse_slack_action_id",
]
