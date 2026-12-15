"""Live-gate concurrency and Hypothesis property tests for Bots, Peers, Routines, and Slack Bridge."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ara.core.bots import (
    BotRegistry,
    BotSlackConfig,
    BotWakePolicy,
    CronSchedule,
    HubPeerBus,
    RoutineScheduler,
    RoutineStore,
    UserRegistry,
)
from ara.core.slack import (
    SlackBotBridge,
    SlackTurnBackend,
    encode_a2ui_action_id,
    encode_interrupt_action_id,
)
from ara.core.slack.client import SlackWebClient


@pytest.mark.anyio
async def test_hub_peer_bus_rewakes_when_message_arrives_after_take_inbox(tmp_path: Path) -> None:
    """Live-gate replay of the lost-wakeup race: M2 arriving after take_inbox() triggers a follow-up wake."""
    bots = BotRegistry(registry_path=tmp_path / "bots.json", bots_root=tmp_path / "bots")
    bots.create(
        handle="alice",
        template="personal",
        owner_user_id="alice",
        wake_policy=BotWakePolicy(mode="auto", max_hops=3, max_wakes_per_window=4, window_seconds=60),
    )
    meals = bots.create(
        handle="meals",
        template="meals",
        member_user_ids=["alice"],
        wake_policy=BotWakePolicy(mode="auto", max_hops=3, max_wakes_per_window=4, window_seconds=60),
    )

    first_took_inbox = asyncio.Event()
    release_first_turn = asyncio.Event()
    seen_batches: list[list[str]] = []

    bus: HubPeerBus

    async def wake_runner(bot, _msg, _hop):
        taken = await bus.take_inbox(bot.id, run_id=f"run-{len(seen_batches) + 1}")
        seen_batches.append([m.text for m in taken])
        for item in taken:
            await bus.acknowledge_inbox(bot.id, message_id=item.id)
        if len(seen_batches) == 1:
            first_took_inbox.set()
            await release_first_turn.wait()
        await bus.release_inbox(bot.id, run_id=f"run-{len(seen_batches)}")

    bus = HubPeerBus(bots, wake_runner=wake_runner)
    try:
        await bus.send(sender_handle_or_id="alice", recipient_handle_or_id="meals", text="M1", key="k-m1")
        await asyncio.wait_for(first_took_inbox.wait(), timeout=5.0)

        # M2 arrives AFTER turn 1 has already drained the inbox while still in _waking_bots.
        await bus.send(sender_handle_or_id="alice", recipient_handle_or_id="meals", text="M2", key="k-m2")
        assert bus.recent_activity()[-1].wake_decision == "already_running"

        release_first_turn.set()
        await asyncio.wait_for(bus.wait_for_wakes(), timeout=5.0)

        assert seen_batches == [["M1"], ["M2"]]
        assert await bus.inbox_for(meals).pending() == []
    finally:
        await bus.close()


@pytest.mark.anyio
async def test_routine_scheduler_run_now_never_overlaps_in_flight_tick(tmp_path: Path) -> None:
    """Live-gate check proving `run_now` rejects concurrent overlap while a scheduled tick is in flight."""
    bots = BotRegistry(registry_path=tmp_path / "bots.json", bots_root=tmp_path / "bots")
    family = bots.create(handle="family", template="family")
    store = RoutineStore(bots)
    routine = store.add(family, name="Briefing", prompt="Check calendar", interval_seconds=60)

    started = asyncio.Event()
    release = asyncio.Event()
    active = 0
    max_active = 0

    async def executor(_bot, _routine):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        started.set()
        try:
            await release.wait()
            return "done"
        finally:
            active -= 1

    scheduler = RoutineScheduler(registry=bots, store=store, executor=executor)
    try:
        triggered = await scheduler.tick_once(now=(routine.next_run_at or 0) + 1)
        assert triggered == [routine.id]
        await asyncio.wait_for(started.wait(), timeout=5.0)

        with pytest.raises(RuntimeError, match="already running"):
            await scheduler.run_now(family, routine.id)
        assert max_active == 1

        release.set()
        await asyncio.sleep(0.05)
        result = await scheduler.run_now(family, routine.id)
        assert result == "done"
        assert max_active == 1
    finally:
        await scheduler.stop()


class _RecordingSlackWeb(SlackWebClient):
    def __init__(self) -> None:
        super().__init__("xoxb-test")
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def api_call(self, method: str, payload: dict[str, Any] | None = None, *, token: str | None = None):
        del token
        self.calls.append((method, dict(payload or {})))
        return {"ok": True, "ts": f"1700000000.{len(self.calls):06d}"}


class _GatedSlackBackend(SlackTurnBackend):
    def __init__(self) -> None:
        self.active = 0
        self.max_active = 0
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.turns: list[dict[str, Any]] = []
        self.actions: list[dict[str, Any]] = []

    async def stream_turn(
        self, bot, *, thread_id: str, prompt: str, resume: list[dict[str, Any]] | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        self.turns.append({"bot": bot.handle, "thread_id": thread_id, "prompt": prompt, "resume": resume})
        self.entered.set()
        try:
            await self.release.wait()
            yield {"type": "TEXT_MESSAGE_CONTENT", "delta": "ok"}
            yield {"type": "RUN_FINISHED", "outcome": "success"}
        finally:
            self.active -= 1

    async def get_surfaces(self, bot, *, thread_id: str | None = None, board_id: str | None = None) -> dict[str, Any]:
        del bot, thread_id, board_id
        return {}

    async def dispatch_surface_action(
        self, bot, *, scope_id: str, surface_id: str, component_id: str, action_name: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        self.actions.append({"bot": bot.handle, "scope_id": scope_id, "action": action_name, "payload": payload})
        return {"ok": True}


@pytest.mark.anyio
async def test_slack_interactive_enforces_acl_dedup_and_thread_lock(tmp_path: Path) -> None:
    """Interactive clicks must obey user ACLs, deduplicate retries, and serialize with thread turns."""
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

    web = _RecordingSlackWeb()
    backend = _GatedSlackBackend()
    backend.release.set()
    bridge = SlackBotBridge(
        bot=personal, bot_token="xoxb-test", app_token="xapp-test",
        users=users, backend=backend, web_client=web,
    )

    int_action = encode_interrupt_action_id(
        bot_id=personal.id, thread_id="home", interrupt_id="int-1", decision="approve"
    )
    a2ui_action = encode_a2ui_action_id(
        bot_id=personal.id, scope_id="today", surface_id="s1", component_id="b1", action_name="refresh"
    )

    # 1. Unauthorized user (Bob) cannot approve Alice's personal bot interrupt or click A2UI actions.
    await bridge.handle_envelope({
        "type": "interactive",
        "envelope_id": "env-unauth-1",
        "payload": {
            "type": "block_actions",
            "user": {"id": "U_BOB"},
            "channel": {"id": "D_ALICE"},
            "message": {"ts": "1700000001.000100"},
            "actions": [{"action_id": int_action}, {"action_id": a2ui_action}],
        },
    })
    assert backend.turns == []
    assert backend.actions == []

    # 2. Duplicate envelope_id for authorized user (Alice) executes once.
    alice_click = {
        "type": "interactive",
        "envelope_id": "env-auth-dup",
        "payload": {
            "type": "block_actions",
            "user": {"id": "U_ALICE"},
            "channel": {"id": "D_ALICE"},
            "message": {"ts": "1700000001.000100"},
            "actions": [{"action_id": a2ui_action, "value": "{}"}],
        },
    }
    await bridge.handle_envelope(alice_click)
    await bridge.handle_envelope(alice_click)
    assert len(backend.actions) == 1

    # 3. Concurrent DM turn + interactive interrupt resume on `home` serialize (max_active == 1).
    backend.release.clear()
    backend.entered.clear()
    t_msg = asyncio.create_task(bridge.handle_envelope({
        "type": "events_api",
        "payload": {
            "event_id": "Ev-msg-1",
            "event": {
                "type": "message", "channel": "D_ALICE", "channel_type": "im",
                "user": "U_ALICE", "ts": "1700000002.000100", "text": "hello",
            },
        },
    }))
    await asyncio.wait_for(backend.entered.wait(), timeout=5.0)
    t_int = asyncio.create_task(bridge.handle_envelope({
        "type": "interactive",
        "envelope_id": "env-int-1",
        "payload": {
            "type": "block_actions",
            "user": {"id": "U_ALICE"},
            "channel": {"id": "D_ALICE"},
            "message": {"ts": "1700000002.000200"},
            "actions": [{"action_id": int_action}],
        },
    }))
    await asyncio.sleep(0.05)
    assert backend.active == 1
    backend.release.set()
    await asyncio.gather(t_msg, t_int)
    assert backend.max_active == 1
    assert len(backend.turns) == 2


def test_cron_schedule_posix_sunday_range_and_dst_transitions() -> None:
    """Verify POSIX `5-7` (Fri-Sun), spring-forward nonexistent skip, and fall-back single fire."""
    weekend = CronSchedule("0 9 * * 5-7")
    assert weekend.dow == {0, 5, 6}

    # Spring-forward in America/New_York: 2026-03-08 skips 02:00..02:59 local.
    ny = ZoneInfo("America/New_York")
    before_spring = datetime(2026, 3, 8, 1, 30, tzinfo=ny).astimezone(UTC).timestamp()
    spring_sched = CronSchedule("30 2 * * *")
    nxt_ts = spring_sched.next_after(before_spring, timezone_name="America/New_York")
    nxt_local = datetime.fromtimestamp(nxt_ts, tz=ny)
    # 2026-03-08 02:30 does not exist; next real match is 2026-03-09 02:30 EDT.
    assert (nxt_local.year, nxt_local.month, nxt_local.day, nxt_local.hour, nxt_local.minute) == (2026, 3, 9, 2, 30)

    # Fall-back in America/New_York: 2026-11-01 repeats 01:00..01:59 (fold=0 EDT, fold=1 EST).
    before_fall = datetime(2026, 11, 1, 0, 30, tzinfo=ny).astimezone(UTC).timestamp()
    fall_sched = CronSchedule("30 1 * * *")
    first_ts = fall_sched.next_after(before_fall, timezone_name="America/New_York")
    first_local = datetime.fromtimestamp(first_ts, tz=ny)
    assert (first_local.day, first_local.hour, first_local.minute, first_local.fold) == (1, 1, 30, 0)

    # Calling next_after right after fold=0 must NOT fire a second time at fold=1 on Nov 1!
    second_ts = fall_sched.next_after(first_ts, timezone_name="America/New_York")
    second_local = datetime.fromtimestamp(second_ts, tz=ny)
    assert (second_local.day, second_local.hour, second_local.minute) == (2, 1, 30)


@settings(max_examples=40, deadline=None)
@given(
    minute=st.integers(min_value=0, max_value=59),
    hour=st.integers(min_value=0, max_value=23),
    dow_start=st.integers(min_value=0, max_value=6),
    dow_span=st.integers(min_value=0, max_value=7),
    tz_name=st.sampled_from(["UTC", "America/New_York", "Europe/London", "Asia/Kolkata", "Australia/Lord_Howe"]),
    anchor_offset_hours=st.integers(min_value=0, max_value=24 * 365),
)
def test_cron_next_after_monotonic_real_instant_property(
    minute: int,
    hour: int,
    dow_start: int,
    dow_span: int,
    tz_name: str,
    anchor_offset_hours: int,
) -> None:
    dow_end = min(7, dow_start + dow_span)
    expr = f"{minute} {hour} * * {dow_start}-{dow_end}"
    sched = CronSchedule(expr)
    anchor_ts = datetime(2026, 1, 1, 0, 0, tzinfo=UTC).timestamp() + anchor_offset_hours * 3600
    nxt_ts = sched.next_after(anchor_ts, timezone_name=tz_name)
    assert nxt_ts > anchor_ts
    tz = ZoneInfo(tz_name)
    local_dt = datetime.fromtimestamp(nxt_ts, tz=tz)
    assert local_dt.fold == 0
    assert sched.matches(local_dt)
    # Round-trips cleanly (proves it is not a nonexistent DST gap time).
    assert local_dt.astimezone(UTC).timestamp() == nxt_ts
