"""Behavioral tests for Bot profiles, Tailscale identity, guarded auto-wake Peers, routines, and Hub HTTP routes."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest
from httpx2 import ASGITransport, AsyncClient
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel
from pydantic_ai_harness.peers import Peers

from ara.agent_spec import WorkspaceSpecBinding, bind_agent_spec, construct_agent_from_spec, load_agent_spec
from ara.core.bots import (
    BotPersonaCapability,
    BotRegistry,
    BotWakePolicy,
    CronSchedule,
    HubPeerBus,
    RoutineScheduler,
    RoutineStore,
    UserRegistry,
    list_bot_templates,
)
from ara.core.bots.hub_service import BotHubService
from ara.core.hub import ChildWorker, ProjectHub
from ara.core.projects import ProjectRegistry
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime
from ara.packages import BUILTIN_AGENTS_DIR


def test_bot_yaml_spec_loads_sandboxed_without_shell(tmp_path: Path) -> None:
    spec = load_agent_spec(BUILTIN_AGENTS_DIR / "bot.yaml")
    cap_names = {c.name for c in spec.capabilities}
    assert "Shell" not in cap_names
    assert "Memory" in cap_names
    assert "Planning" in cap_names
    assert "FileSystem" in cap_names
    fs_cap = next(c for c in spec.capabilities if c.name == "FileSystem")
    assert fs_cap.arguments["root_dir"] == "."

    binding = WorkspaceSpecBinding(mode="chat", workspace_dir=tmp_path, state_dir=tmp_path / "state")
    bound = bind_agent_spec(spec, binding=binding)
    agent = construct_agent_from_spec(bound, model=TestModel(), binding=binding)
    assert agent is not None


def test_user_registry_tailscale_identity_and_spoof_rejection(tmp_path: Path) -> None:
    users = UserRegistry(tmp_path / "users.json")
    users.upsert(
        user_id="alice",
        display_name="Alice",
        tailscale_login="alice@example.ts.net",
        slack_user_id="U_ALICE",
        ui_preset="workbench",
        role="admin",
    )
    users.upsert(
        user_id="bob",
        display_name="Bob",
        tailscale_login="bob@example.ts.net",
        slack_user_id="U_BOB",
        ui_preset="consumer",
        role="member",
    )

    # Loopback request from tailscale serve trusts Tailscale-User-Login.
    resolved_bob = users.resolve_request_identity(
        headers={"Tailscale-User-Login": "bob@example.ts.net"},
        client_host="127.0.0.1",
    )
    assert resolved_bob.user_id == "bob"
    assert resolved_bob.ui_preset == "consumer"
    assert not resolved_bob.is_admin
    assert resolved_bob.source == "tailscale"

    # Non-loopback client MUST NOT be allowed to spoof Tailscale-User-Login.
    spoofed = users.resolve_request_identity(
        headers={"Tailscale-User-Login": "bob@example.ts.net"},
        client_host="10.0.0.99",
    )
    assert spoofed.source == "default"
    assert spoofed.user_id == "alice"

    assert users.resolve_by_slack_user_id("U_BOB").id == "bob"


def test_bot_registry_acls_persona_reload_and_secret_isolation(tmp_path: Path) -> None:
    users = UserRegistry(tmp_path / "users.json")
    users.upsert(user_id="alice", display_name="Alice", tailscale_login="alice@ts", role="admin", ui_preset="workbench")
    users.upsert(user_id="bob", display_name="Bob", tailscale_login="bob@ts", role="member", ui_preset="consumer")

    bots = BotRegistry(registry_path=tmp_path / "bots.json", bots_root=tmp_path / "bots")
    assert {t.id for t in list_bot_templates()} >= {"personal", "meals", "family", "home-ops"}

    alice_bot = bots.create(handle="alice-bot", template="personal", owner_user_id="alice")
    bob_bot = bots.create(handle="bob-bot", template="personal", owner_user_id="bob")
    meals = bots.create(handle="meals", template="meals", member_user_ids=["alice", "bob"])

    # Secret isolation: Slack tokens stay out of bots.json while flags report presence.
    bots.write_slack_secrets(meals, bot_token="xoxb-secret-123", app_token="xapp-secret-456")
    raw_registry = (tmp_path / "bots.json").read_text(encoding="utf-8")
    assert "xoxb-secret-123" not in raw_registry
    assert "xapp-secret-456" not in raw_registry
    refetched = bots.get("meals")
    assert refetched is not None and refetched.slack.has_bot_token and refetched.slack.has_app_token

    # Personal bot privacy: Bob sees his personal bot + shared meals, NOT Alice's personal bot.
    bob_id = users.resolve_request_identity(
        headers={"Tailscale-User-Login": "bob@ts"}, client_host="127.0.0.1"
    )
    bob_visible = {b.handle for b in bots.visible_bots(bob_id)}
    assert bob_visible == {"bob-bot", "meals"}
    assert not bots.can_user_access(bob_id, alice_bot)

    # Peer ACLs: Bob's personal bot can peer with Alice's personal bot & shared meals.
    assert {p.handle for p in bots.allowed_peers(bob_bot)} == {"alice-bot", "meals"}
    assert {p.handle for p in bots.allowed_peers(meals)} == {"alice-bot", "bob-bot"}

    # BotPersonaCapability dynamically reloads SOUL.md + USER.md + MEMORY.md.
    cap = BotPersonaCapability(workspace_dir=Path(meals.path), bot_handle=meals.handle)
    assert "Meals & Groceries" in (cap.get_instructions() or "")
    (Path(meals.path) / "MEMORY.md").write_text("No peanuts.", encoding="utf-8")
    updated_inst = cap.get_instructions() or ""
    assert "No peanuts." in updated_inst


@pytest.mark.anyio
async def test_hub_peer_bus_auto_wake_hop_limit_and_rate_limit(tmp_path: Path) -> None:
    bots = BotRegistry(registry_path=tmp_path / "bots.json", bots_root=tmp_path / "bots")
    alice = bots.create(
        handle="alice",
        template="personal",
        owner_user_id="alice",
        wake_policy=BotWakePolicy(mode="auto", max_hops=2, max_wakes_per_window=2, window_seconds=60),
    )
    meals = bots.create(
        handle="meals",
        template="meals",
        member_user_ids=["alice"],
        wake_policy=BotWakePolicy(mode="auto", max_hops=2, max_wakes_per_window=2, window_seconds=60),
    )

    woken: list[tuple[str, str, int]] = []
    now = [100.0]

    async def wake_runner(bot, msg, hop):
        woken.append((bot.handle, msg.text, hop))

    bus = HubPeerBus(bots, wake_runner=wake_runner, clock=lambda: now[0])

    # Hop 0 -> auto-wakes meals.
    d0 = await bus.send(sender_handle_or_id="alice", recipient_handle_or_id="meals", text="Dinner?", key="k0")
    await bus.wait_for_wakes()
    assert d0.status == "queued"
    assert woken == [("meals", "Dinner?", 0)]

    # Hop 1 reply -> auto-wakes alice.
    d1 = await bus.send(
        sender_handle_or_id="meals", recipient_handle_or_id="alice", text="Tacos!", key="k1", reply_to=d0.message_id
    )
    await bus.wait_for_wakes()
    assert woken[-1] == ("alice", "Tacos!", 1)

    # Hop 2 reply -> hits max_hops=2; still queued in inbox but does NOT auto-wake.
    d2 = await bus.send(
        sender_handle_or_id="alice", recipient_handle_or_id="meals", text="Sounds good", key="k2", reply_to=d1.message_id
    )
    await bus.wait_for_wakes()
    assert d2.status == "queued"
    assert len(woken) == 2
    assert bus.recent_activity()[-1].wake_decision == "hop_limit"

    # Rate limit: 2nd wake in same window succeeds; 3rd queues without waking.
    await bus.send(sender_handle_or_id="alice", recipient_handle_or_id="meals", text="Ping 2", key="k3")
    await bus.wait_for_wakes()
    assert len(woken) == 3

    await bus.send(sender_handle_or_id="alice", recipient_handle_or_id="meals", text="Ping 3", key="k4")
    await bus.wait_for_wakes()
    assert len(woken) == 3
    assert bus.recent_activity()[-1].wake_decision == "rate_limited"

    # End-to-end with pydantic_ai_harness.Peers capability: reading & acknowledging inbox.
    meals_inbox = bus.inbox_for(meals)
    taken = await meals_inbox.take("run-1")
    assert len(taken) >= 3
    await meals_inbox.acknowledge(taken[0].id)
    await meals_inbox.release("run-1")

    # Verify Peers capability integrates cleanly with bus.connection_for (host connection owns handle).
    peers_cap = Peers(bus.connection_for("alice"), inbox=bus.inbox_for(alice))
    agent = Agent(TestModel(), capabilities=[peers_cap])
    assert agent is not None
    assert alice.handle == "alice"
    await bus.close()


@pytest.mark.anyio
async def test_cron_schedule_and_routine_scheduler(tmp_path: Path) -> None:
    sched = CronSchedule("30 7 * * 1-5")
    # 2026-12-06 is a Sunday; next weekday 07:30 UTC is Monday 2026-12-07 07:30 UTC.
    sunday = datetime(2026, 12, 6, 12, 0, tzinfo=UTC).timestamp()
    nxt = datetime.fromtimestamp(sched.next_after(sunday, timezone_name="UTC"), tz=UTC)
    assert (nxt.year, nxt.month, nxt.day, nxt.hour, nxt.minute) == (2026, 12, 7, 7, 30)

    bots = BotRegistry(registry_path=tmp_path / "bots.json", bots_root=tmp_path / "bots")
    family = bots.create(handle="family", template="family")
    store = RoutineStore(bots)
    r = store.add(family, name="Morning check", prompt="Summarize today", interval_seconds=60)

    ran: list[str] = []

    async def executor(bot, routine):
        ran.append(f"{bot.handle}:{routine.name}")
        return "All clear"

    scheduler = RoutineScheduler(registry=bots, store=store, executor=executor)
    triggered = await scheduler.tick_once(now=(r.next_run_at or 0) + 1)
    assert triggered == [r.id]
    await asyncio.sleep(0.05)
    assert ran == ["family:Morning check"]
    updated = store.list(family)[0]
    assert updated.last_outcome == "ok"
    await scheduler.stop()


@pytest.mark.anyio
async def test_bot_http_routes_and_proxy_access_control(tmp_path: Path) -> None:
    users = UserRegistry(tmp_path / "users.json")
    users.upsert(user_id="alice", display_name="Alice", tailscale_login="alice@ts", role="admin", ui_preset="workbench")
    users.upsert(user_id="bob", display_name="Bob", tailscale_login="bob@ts", role="member", ui_preset="consumer")
    bots = BotRegistry(registry_path=tmp_path / "bots.json", bots_root=tmp_path / "bots")

    primary_rt = AraRuntime(Agent(TestModel()), workspace_dir=tmp_path, enable_persistence=False)
    service = BotHubService(users=users, bots=bots, enable_background_services=False)

    async def fake_child(proj):
        child_rt = AraRuntime(Agent(TestModel()), workspace_dir=Path(proj.path), enable_persistence=False)
        child_app = create_agui_app(child_rt, serve_web=False)
        return ChildWorker(project_id=proj.id, base_url="http://child.test", asgi_app=child_app)

    hub = ProjectHub(
        primary_workspace=tmp_path,
        registry=ProjectRegistry(tmp_path / "projects.json", scratch_dir=tmp_path / "scratch"),
        child_factory=fake_child,
        extra_project_lookup=service.lookup_hub_project,
        worker_spawn_hook=service.worker_spawn_overrides,
    )
    service.bind_hub(hub)
    app = create_agui_app(primary_rt, serve_web=False, hub=hub, bot_service=service)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Admin creates Alice's personal bot + shared meals bot.
        r1 = await client.post(
            "/bots",
            headers={"Tailscale-User-Login": "alice@ts"},
            json={"handle": "alice-bot", "template": "personal", "ownerUserId": "alice"},
        )
        assert r1.status_code == 201
        r2 = await client.post(
            "/bots",
            headers={"Tailscale-User-Login": "alice@ts"},
            json={"handle": "meals", "template": "meals", "memberUserIds": ["alice", "bob"]},
        )
        assert r2.status_code == 201

        # Bob calls /me and /bots -> sees consumer preset & only meals (not alice-bot).
        me = await client.get("/me", headers={"Tailscale-User-Login": "bob@ts"})
        assert me.status_code == 200
        assert me.json()["identity"]["uiPreset"] == "consumer"

        bob_bots = await client.get("/bots", headers={"Tailscale-User-Login": "bob@ts"})
        assert [b["handle"] for b in bob_bots.json()["bots"]] == ["meals"]

        # Bob gets 403 trying to proxy directly to Alice's personal bot worker.
        denied = await client.get("/p/bot-alice-bot/health", headers={"Tailscale-User-Login": "bob@ts"})
        assert denied.status_code == 403

        # Bob CAN access shared meals bot worker over /p/bot-meals/health.
        allowed = await client.get("/p/bot-meals/health", headers={"Tailscale-User-Login": "bob@ts"})
        assert allowed.status_code == 200

        # Internal peer endpoint requires valid X-Ara-Hub-Peer-Token.
        unauth = await client.get("/_internal/peers/list?sender=meals")
        assert unauth.status_code == 401
        ok_peers = await client.get(
            "/_internal/peers/list?sender=meals",
            headers={"X-Ara-Hub-Peer-Token": service.internal_peer_token},
        )
        assert ok_peers.status_code == 200
        assert [p["handle"] for p in ok_peers.json()["peers"]] == ["alice-bot"]

    await service.close()
    await hub.aclose()
    await primary_rt.aclose()
