"""Phase 4 unit, property, and HTTP tests for AuditLedger, LogStreamRing, Flow C triage, and ara.apps."""

from __future__ import annotations

import stat
from pathlib import Path

import httpx2
import pytest
import yaml
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel

from ara.apps import discover_apps
from ara.core.modules.audit import AuditLedger
from ara.core.modules.log_stream import LogStreamRegistry, LogStreamRing
from ara.core.modules.triage import DurableTriageCoordinator, TriageRule
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime


def test_audit_ledger_outside_workspace_0600_and_intent_before_exec(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    with pytest.raises(ValueError, match="outside the workspace"):
        AuditLedger(workspace, ledger_path=workspace / "audit.jsonl")

    outside = tmp_path / "state" / "audit.jsonl"
    ledger = AuditLedger(workspace, ledger_path=outside)
    intent = ledger.record(
        call_id="c-1",
        phase="intent",
        scope_id="mod:fleet-ops",
        view_id="win-1",
        server="kestra",
        tool="kestra:trigger_flow_execution",
        destructive=True,
        confirmed=True,
        plan_digest="sha256:abc123",
        args={"device_ids": [1, 2]},
    )
    done = ledger.record(
        call_id="c-1",
        phase="completed",
        scope_id="mod:fleet-ops",
        view_id="win-1",
        server="kestra",
        tool="kestra:trigger_flow_execution",
        destructive=True,
        confirmed=True,
        plan_digest="sha256:abc123",
        args={"device_ids": [1, 2]},
        summary="execution created",
        duration_ms=42.5,
    )
    assert intent.seq == 1 and done.seq == 2
    assert intent.args_digest == done.args_digest
    assert outside.is_file()
    mode = stat.S_IMODE(outside.stat().st_mode)
    assert mode == 0o600

    # Reloaded ledger preserves monotonic sequence and history.
    reloaded = AuditLedger(workspace, ledger_path=outside)
    recent = reloaded.recent(limit=10)
    assert [e.phase for e in recent] == ["intent", "completed"]
    third = reloaded.record(
        call_id="c-2",
        phase="blocked",
        scope_id="mod:fleet-ops",
        tool="netbox:apply_device_status_change",
        autonomy_mode="observe",
        args={},
        error="Observe mode blocks mutations",
    )
    assert third.seq == 3


@settings(max_examples=80, derandomize=True)
@given(
    messages=st.lists(st.text(min_size=0, max_size=80), min_size=1, max_size=40),
    max_lines=st.integers(min_value=2, max_value=12),
    max_bytes=st.integers(min_value=32, max_value=256),
    cursor=st.integers(min_value=0, max_value=45),
)
def test_log_stream_ring_bounds_and_exact_gap_property(
    messages: list[str], max_lines: int, max_bytes: int, cursor: int,
) -> None:
    ring = LogStreamRing("exec-prop", max_lines=max_lines, max_bytes=max_bytes)
    for idx, msg in enumerate(messages, start=1):
        line = ring.append(msg, level="INFO")
        assert line.seq == idx
        assert ring.line_count <= max_lines
        assert ring.buffered_bytes <= max_bytes

    batch = ring.read(after_seq=cursor, limit=max_lines)
    assert batch.latest_seq == len(messages)
    assert batch.buffered_bytes == ring.buffered_bytes <= max_bytes
    assert all(line.seq > cursor for line in batch.lines)
    assert [line.seq for line in batch.lines] == sorted(line.seq for line in batch.lines)
    if ring.oldest_seq > cursor + 1:
        assert batch.gap is not None
        assert batch.gap.skipped_from == cursor + 1
        assert batch.gap.skipped_to == ring.oldest_seq - 1
        assert batch.gap.missed_count == ring.oldest_seq - (cursor + 1)
    else:
        assert batch.gap is None


def test_log_stream_registry_lru_eviction() -> None:
    reg = LogStreamRegistry(max_streams=2, max_lines=10, max_bytes=1024)
    reg.append_batch("s1", [{"message": "one"}])
    reg.append_batch("s2", [{"message": "two"}])
    reg.append_batch("s3", [{"message": "three"}])
    ids = [s["streamId"] for s in reg.list_streams()]
    assert ids == ["s2", "s3"]
    assert reg.read("s1").lines == []


def test_durable_triage_dedupe_rate_limit_and_causality_loop_guard() -> None:
    now = [1000.0]
    spawned: list[str] = []
    coord = DurableTriageCoordinator(
        clock=lambda: now[0],
        on_case_spawned=lambda c: spawned.append(c.case_key),
    )
    coord.register_rule(
        TriageRule(
            name="site-drift",
            server="netbox",
            event="netbox.record.changed",
            match={"object_type": "dcim.device", "site_slug": "nyc-*"},
            caseKeyTemplate="drift:{server}:{site_slug}:{object_id}",
            moduleId="fleet-ops",
            cooldownSeconds=120.0,
            maxPerMinute=2,
        )
    )

    # Non-matching event ignored cleanly.
    assert coord.ingest_event(
        server="netbox", event="netbox.record.changed",
        payload={"object_type": "dcim.device", "site_slug": "fra-edge", "object_id": 1},
    ) == []

    # First match spawns case.
    d1 = coord.ingest_event(
        server="netbox", event="netbox.record.changed",
        payload={"object_type": "dcim.device", "site_slug": "nyc-core", "object_id": 10},
    )
    assert len(d1) == 1 and d1[0].action == "spawned"
    assert d1[0].case_key == "drift:netbox:nyc-core:10"

    # Duplicate within cooldown deduplicates rather than spawning a storm.
    now[0] += 30.0
    d2 = coord.ingest_event(
        server="netbox", event="netbox.record.changed",
        payload={"object_type": "dcim.device", "site_slug": "nyc-core", "object_id": 10},
    )
    assert d2[0].action == "deduplicated"
    assert d2[0].case_id == d1[0].case_id
    assert coord.list_cases()[0].occurrences == 2

    # Causality loop guard blocks triage-originated events immediately.
    loop_res = coord.ingest_event(
        server="netbox", event="netbox.record.changed",
        payload={"object_type": "dcim.device", "site_slug": "nyc-core", "object_id": 99},
        origin_case_id=d1[0].case_id,
    )
    assert loop_res[0].action == "loop_blocked"

    # Rate limit caps new spawns per minute (maxPerMinute=2 -> 2nd distinct key spawns, 3rd rate-limited).
    d3 = coord.ingest_event(
        server="netbox", event="netbox.record.changed",
        payload={"object_type": "dcim.device", "site_slug": "nyc-core", "object_id": 11},
    )
    d4 = coord.ingest_event(
        server="netbox", event="netbox.record.changed",
        payload={"object_type": "dcim.device", "site_slug": "nyc-core", "object_id": 12},
    )
    assert d3[0].action == "spawned"
    assert d4[0].action == "rate_limited"
    assert spawned == ["drift:netbox:nyc-core:10", "drift:netbox:nyc-core:11"]


def test_discover_apps_manifests(tmp_path: Path) -> None:
    apps_dir = tmp_path / ".ara" / "apps"
    apps_dir.mkdir(parents=True)
    (apps_dir / "infra-ops.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "name": "infra-ops",
                "title": "Infra Ops Desk",
                "defaultModule": "fleet-ops",
                "defaultLayout": "master-detail",
                "autonomyCeiling": "assist",
                "modules": ["fleet-ops", "site-ops-brief", "fleet-osquery"],
                "mcpServers": [{"name": "fleet", "command": "ara-mcp-fleet"}],
                "environments": [
                    {"name": "lab", "label": "Local Lab", "serverUrl": "http://127.0.0.1:8000"},
                    {"name": "prod", "label": "Production", "autonomyCeiling": "observe"},
                ],
            }
        ),
        encoding="utf-8",
    )
    (apps_dir / "broken.yaml").write_text("name: 'BAD NAME!'\n", encoding="utf-8")

    manifests, errors = discover_apps(tmp_path, include_user=False, include_entry_points=False)
    assert [m.name for m in manifests] == ["infra-ops"]
    assert manifests[0].modules == ["fleet-ops", "site-ops-brief", "fleet-osquery"]
    assert len(manifests[0].environments) == 2
    assert len(errors) == 1


@pytest.mark.anyio
async def test_phase4_ops_http_endpoints(tmp_path: Path) -> None:
    apps_dir = tmp_path / ".ara" / "apps"
    apps_dir.mkdir(parents=True)
    (apps_dir / "ops.yaml").write_text(
        yaml.safe_dump({"version": 1, "name": "ops-desk", "title": "Ops Desk"}),
        encoding="utf-8",
    )
    runtime = AraRuntime(Agent(TestModel()), workspace_dir=tmp_path, allow_extensions=False)
    await runtime.start()
    try:
        app = create_agui_app(runtime, serve_web=False)
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://test",
        ) as client:
            # Push & read log stream
            push = await client.post(
                "/streams/logs/exec-99",
                json={"lines": [{"level": "INFO", "message": "pre-flight ok"}, {"level": "WARN", "message": "paused"}]},
            )
            assert push.status_code == 200
            read = await client.get("/streams/logs/exec-99?after_seq=0")
            assert read.status_code == 200 and len(read.json()["lines"]) == 2

            # Audit endpoint
            audit = await client.get("/runtime/audit")
            assert audit.status_code == 200 and audit.json()["ok"] is True

            # Triage rule + ingest + ack
            r_rule = await client.post(
                "/runtime/triage/rules",
                json={
                    "name": "kestra-fail",
                    "server": "kestra",
                    "event": "kestra.execution.failed",
                    "match": {"namespace": "ops"},
                    "caseKeyTemplate": "fail:{namespace}:{flow_id}",
                },
            )
            assert r_rule.status_code == 200
            r_ing = await client.post(
                "/runtime/triage/ingest",
                json={"server": "kestra", "event": "kestra.execution.failed", "payload": {"namespace": "ops", "flow_id": "audit"}},
            )
            assert r_ing.status_code == 200
            case_id = r_ing.json()["decisions"][0]["caseId"]
            r_ack = await client.post(f"/runtime/triage/cases/{case_id}/ack")
            assert r_ack.status_code == 200 and r_ack.json()["case"]["status"] == "acknowledged"

            # Apps discovery endpoint
            r_apps = await client.get("/runtime/apps")
            assert r_apps.status_code == 200
            assert any(a["name"] == "ops-desk" for a in r_apps.json()["apps"])
    finally:
        await runtime.aclose()
