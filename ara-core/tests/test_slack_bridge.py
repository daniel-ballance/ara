"""Behavioral tests for A2UI->Slack Block Kit compiler, Slack manifests, and Socket Mode bridge."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from ara.core.bots.models import BotSlackConfig
from ara.core.bots.registry import BotRegistry, UserRegistry
from ara.core.slack import (
    SlackApiError,
    SlackBotBridge,
    SlackTurnBackend,
    build_app_home_view,
    build_interrupt_blocks,
    compile_a2ui_to_blocks,
    encode_a2ui_action_id,
    encode_interrupt_action_id,
    generate_slack_manifest,
    parse_slack_action_id,
)
from ara.core.slack.client import SlackWebClient


class _FakeSlackWeb(SlackWebClient):
    """In-memory mock Slack Web API client capturing all outbound API calls."""

    def __init__(self, *, fail_streaming: bool = False) -> None:
        super().__init__("xoxb-test")
        self.fail_streaming = fail_streaming
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._ts_seq = 0

    async def api_call(self, method: str, payload: dict[str, Any] | None = None, *, token: str | None = None):
        del token
        body = dict(payload or {})
        self.calls.append((method, body))
        if self.fail_streaming and method.startswith("chat.") and "Stream" in method:
            raise SlackApiError(method, "method_not_supported")
        self._ts_seq += 1
        return {"ok": True, "ts": f"1700000000.{self._ts_seq:06d}"}


class _FakeBackend(SlackTurnBackend):
    def __init__(self, events: list[dict[str, Any]], surfaces: dict[str, Any] | None = None) -> None:
        self._events = events
        self._surfaces = surfaces or {}
        self.turns: list[dict[str, Any]] = []
        self.actions: list[dict[str, Any]] = []

    async def stream_turn(
        self, bot, *, thread_id: str, prompt: str, resume: list[dict[str, Any]] | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        self.turns.append({"bot": bot.handle, "thread_id": thread_id, "prompt": prompt, "resume": resume})
        for ev in self._events:
            yield ev

    async def get_surfaces(self, bot, *, thread_id: str | None = None, board_id: str | None = None) -> dict[str, Any]:
        del bot, thread_id, board_id
        return self._surfaces

    async def dispatch_surface_action(
        self, bot, *, scope_id: str, surface_id: str, component_id: str, action_name: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        self.actions.append(
            {
                "bot": bot.handle,
                "scope_id": scope_id,
                "surface_id": surface_id,
                "component_id": component_id,
                "action_name": action_name,
                "payload": payload,
            }
        )
        return {"ok": True}


def test_compile_a2ui_to_blocks_checklist_datagrid_and_deep_link() -> None:
    projection = {
        "surfaces": [
            {
                "surfaceId": "grocery-list",
                "rootId": "root",
                "dataModel": {
                    "title": "Weekly Groceries",
                    "items": {"milk": True, "cilantro": False},
                    "rows": [
                        {"day": "Mon", "meal": "Tacos", "prep": "25m"},
                        {"day": "Tue", "meal": "Pasta", "prep": "20m"},
                    ],
                },
                "components": [
                    {"id": "root", "component": "Column", "children": ["h1", "cb1", "cb2", "grid", "btn"]},
                    {"id": "h1", "component": "Text", "usageHint": "h1", "text": {"path": "/title"}},
                    {"id": "cb1", "component": "CheckBox", "label": "Milk", "value": {"path": "/items/milk"}},
                    {"id": "cb2", "component": "CheckBox", "label": "Cilantro", "value": {"path": "/items/cilantro"}},
                    {
                        "id": "grid",
                        "component": "DataGrid",
                        "title": "Meal Plan",
                        "columns": [{"key": "day"}, {"key": "meal"}],
                        "rows": {"path": "/rows"},
                    },
                    {"id": "btn", "component": "Button", "label": "Sync Cart", "primary": True, "action": {"name": "sync_cart"}},
                ],
            }
        ]
    }
    compiled = compile_a2ui_to_blocks(
        projection,
        bot_id="meals",
        scope_id="groceries",
        public_base_url="https://home.example.ts.net",
    )
    assert compiled.fallback_text == "Weekly Groceries"
    assert compiled.has_rich_board is True
    block_types = [b["type"] for b in compiled.blocks]
    assert "header" in block_types
    # Checkboxes coalesced into a single checkboxes actions element with Milk pre-checked.
    cb_blocks = [
        b for b in compiled.blocks
        if b["type"] == "actions" and b["elements"][0]["type"] == "checkboxes"
    ]
    assert len(cb_blocks) == 1
    assert len(cb_blocks[0]["elements"][0]["options"]) == 2
    assert len(cb_blocks[0]["elements"][0]["initial_options"]) == 1

    # Deep-link button points straight to the Live Board over Tailscale.
    open_btns = [
        el
        for b in compiled.blocks
        if b["type"] == "actions"
        for el in b["elements"]
        if el.get("url")
    ]
    assert open_btns[0]["url"] == "https://home.example.ts.net/?bot=meals&board=groceries"


def test_action_id_roundtrip_interrupts_home_and_manifests(tmp_path: Path) -> None:
    a2ui_id = encode_a2ui_action_id(
        bot_id="meals", scope_id="groceries", surface_id="s1", component_id="b1", action_name="sync"
    )
    assert parse_slack_action_id(a2ui_id) == {
        "kind": "a2ui",
        "bot_id": "meals",
        "scope_id": "groceries",
        "surface_id": "s1",
        "component_id": "b1",
        "action_name": "sync",
    }
    int_id = encode_interrupt_action_id(
        bot_id="home", thread_id="t1", interrupt_id="i1", decision="approve"
    )
    assert parse_slack_action_id(int_id) == {
        "kind": "interrupt",
        "bot_id": "home",
        "thread_id": "t1",
        "interrupt_id": "i1",
        "decision": "approve",
    }

    int_blocks = build_interrupt_blocks(
        bot_id="home", thread_id="t1", interrupt_id="i1", title="Approve change", summary="Turn on porch lights"
    )
    assert int_blocks[-1]["type"] == "actions"
    assert len(int_blocks[-1]["elements"]) == 2

    home_view = build_app_home_view(
        bot_id="meals",
        display_name="Meals",
        description="Household meal planner",
        board_id="groceries",
        routines=[{"name": "Weekly Plan", "cron": "0 15 * * 0", "enabled": True}],
        public_base_url="https://home.example.ts.net",
    )
    assert home_view["type"] == "home"
    assert any("Scheduled Routines" in str(b) for b in home_view["blocks"])

    bots = BotRegistry(registry_path=tmp_path / "bots.json", bots_root=tmp_path / "bots")
    personal = bots.create(
        handle="pbot",
        template="personal",
        owner_user_id="alice",
        slack=BotSlackConfig(allow_channels=False),
    )
    specialist = bots.create(handle="meals", template="meals")
    p_manifest = generate_slack_manifest(personal)
    s_manifest = generate_slack_manifest(specialist)
    assert "channels:history" not in p_manifest["oauth_config"]["scopes"]["bot"]
    assert "app_mention" in s_manifest["settings"]["event_subscriptions"]["bot_events"]


@pytest.mark.anyio
async def test_slack_bridge_allowlist_dedup_and_flat_dm(tmp_path: Path) -> None:
    users = UserRegistry(tmp_path / "users.json")
    users.upsert(user_id="alice", display_name="Alice", slack_user_id="U_ALICE", role="admin")
    users.upsert(user_id="bob", display_name="Bob", slack_user_id="U_BOB", role="member")
    bots = BotRegistry(registry_path=tmp_path / "bots.json", bots_root=tmp_path / "bots")

    personal = bots.create(
        handle="alice-bot",
        template="personal",
        owner_user_id="alice",
        slack=BotSlackConfig(enabled=True, flat_dm_timeline=True, allow_channels=False),
    )
    web = _FakeSlackWeb()
    backend = _FakeBackend(
        events=[
            {"type": "TEXT_MESSAGE_CONTENT", "delta": "Hello Alice!"},
            {"type": "RUN_FINISHED", "outcome": "success"},
        ]
    )
    bridge = SlackBotBridge(
        bot=personal, bot_token="xoxb-test", app_token="xapp-test",
        users=users, backend=backend, public_base_url="https://home.example.ts.net", web_client=web,
    )

    # Unauthorized DM from Bob to Alice's personal bot is silently ignored.
    await bridge.handle_envelope(
        {
            "type": "events_api",
            "payload": {
                "event_id": "Ev1",
                "event": {"type": "message", "channel": "D_BOB", "channel_type": "im", "user": "U_BOB", "text": "peek"},
            },
        }
    )
    assert backend.turns == []

    # Authorized DM from Alice uses flat DM timeline (thread_ts omitted) and deduplicates Ev2.
    dm_envelope = {
        "type": "events_api",
        "payload": {
            "event_id": "Ev2",
            "event": {
                "type": "message", "channel": "D_ALICE", "channel_type": "im",
                "user": "U_ALICE", "ts": "1700000001.000100", "text": "Plan my day",
            },
        },
    }
    await bridge.handle_envelope(dm_envelope)
    await bridge.handle_envelope(dm_envelope)
    assert len(backend.turns) == 1
    assert backend.turns[0]["thread_id"] == "home"
    post_calls = [p for m, p in web.calls if m == "chat.postMessage"]
    assert post_calls and "thread_ts" not in post_calls[0]

    # Non-Slack private file URL is rejected.
    with pytest.raises(ValueError):
        await web.download_private_file("https://evil.example.com/secret.png")


@pytest.mark.anyio
async def test_slack_bridge_streaming_fallback_and_interactivity(tmp_path: Path) -> None:
    users = UserRegistry(tmp_path / "users.json")
    users.upsert(user_id="bob", display_name="Bob", slack_user_id="U_BOB", role="member")
    bots = BotRegistry(registry_path=tmp_path / "bots.json", bots_root=tmp_path / "bots")
    meals = bots.create(handle="meals", template="meals", slack=BotSlackConfig(enabled=True))
    backend = _FakeBackend(
        events=[
            {"type": "TOOL_CALL_START", "toolCallId": "tc1", "toolCallName": "memory_search"},
            {"type": "TOOL_CALL_END", "toolCallId": "tc1"},
            {"type": "TEXT_MESSAGE_CONTENT", "delta": "Tacos Tuesday sounds great!"},
            {"type": "RUN_FINISHED", "outcome": "success"},
        ]
    )

    # Native streaming succeeds with task_update chunks.
    web_stream = _FakeSlackWeb(fail_streaming=False)
    bridge = SlackBotBridge(
        bot=meals, bot_token="xoxb-test", app_token="xapp-test",
        users=users, backend=backend, public_base_url="https://home.example.ts.net", web_client=web_stream,
    )
    mention_ev = {
        "type": "events_api",
        "payload": {
            "event_id": "Ev3",
            "event": {
                "type": "app_mention", "channel": "C_MEALS", "channel_type": "channel",
                "user": "U_BOB", "ts": "1700000002.000200", "text": "<@U_BOT> Tacos Tuesday?",
            },
        },
    }
    await bridge.handle_envelope(mention_ev)
    methods = [m for m, _ in web_stream.calls]
    assert "chat.startStream" in methods and "chat.stopStream" in methods
    assert backend.turns[-1]["prompt"] == "[Bob in Slack]: Tacos Tuesday?"

    # Graceful fallback to chat.postMessage/chat.update when chat.startStream fails.
    web_fb = _FakeSlackWeb(fail_streaming=True)
    fb_bridge = SlackBotBridge(
        bot=meals, bot_token="xoxb-test", app_token="xapp-test",
        users=users, backend=backend, public_base_url="https://home.example.ts.net", web_client=web_fb,
    )
    await fb_bridge.handle_envelope(
        {**mention_ev, "payload": {**mention_ev["payload"], "event_id": "Ev4"}}
    )
    fb_methods = [m for m, _ in web_fb.calls]
    assert "chat.postMessage" in fb_methods and "chat.update" in fb_methods

    # Interactive A2UI action dispatches to backend.
    action_id = encode_a2ui_action_id(
        bot_id="meals", scope_id="groceries", surface_id="s1", component_id="btn1", action_name="sync_cart"
    )
    await bridge.handle_envelope(
        {
            "type": "interactive",
            "payload": {
                "type": "block_actions",
                "user": {"id": "U_BOB"},
                "channel": {"id": "C_MEALS"},
                "message": {"ts": "1700000002.000201"},
                "actions": [{"action_id": action_id, "value": '{"item": "lime"}'}],
            },
        }
    )
    assert len(backend.actions) == 1
    assert backend.actions[0]["action_name"] == "sync_cart"
