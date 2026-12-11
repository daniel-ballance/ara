"""Run the scripted web demo against two real renderer catalogs without a browser."""

import json
from pathlib import Path

import pytest

from ara.core.protocol import ARA_CATALOG_ID, BASIC_CATALOG_ID, CANVAS_COMMIT_EVENT_NAME
from ara.core.server import create_agui_app
from ara.ui_catalog import TERMINAL_VISUALS, VISUALS


@pytest.mark.anyio
@pytest.mark.parametrize("visuals", [VISUALS, TERMINAL_VISUALS], ids=["web", "terminal"])
async def test_demo_discovery_and_workbench(tmp_path, monkeypatch, ara_config_dir, asgi_client, visuals):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    from examples.demo import demo_runtime

    runtime = demo_runtime(tmp_path / "Workbench")
    await runtime.start()
    try:
        async with asgi_client(create_agui_app(runtime, serve_web=False)) as client:
            registration = await client.put("/ui/capabilities", json={
                "clientId": "demo",
                "a2uiRendererCapabilities": {"1.0": {
                    "supportedCatalogIds": [BASIC_CATALOG_ID, ARA_CATALOG_ID],
                    "inlineCatalogs": [visuals],
                }},
            })
            registration.raise_for_status()
            thread = runtime.thread_id

            async def ask(prompt: str):
                response = await client.post("/ag-ui", headers={"Accept": "text/event-stream"}, json={
                    "threadId": thread, "runId": prompt, "state": {}, "tools": [], "context": [],
                    "messages": [{"id": prompt, "role": "user", "content": prompt}],
                    "forwardedProps": {"ara": {"clientId": "demo"}},
                })
                response.raise_for_status()
                events = [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]
                assert not [e for e in events if e["type"] == "RUN_ERROR"]
                assert any(e["type"] == "RUN_FINISHED" for e in events)
                return events

            listing = await ask("List components")
            assert "Chart" in "".join(e.get("delta", "") for e in listing if e["type"] == "TEXT_MESSAGE_CONTENT")
            events = await ask("Show donut")
            commits = [e["value"] for e in events if e.get("name") == CANVAS_COMMIT_EVENT_NAME]
            if visuals is VISUALS:
                chart = commits[0]["surface"]["payload"]["components"][0]
                assert chart["@catalogId"] == visuals["catalogId"]
                assert chart["chartType"] == "donut"
            else:
                assert not commits
                assert any("No matching component" in e.get("delta", "") for e in events)

            await ask("Open Workbench")
            for surface in ("notes_table", "jobs_table"):
                tile = runtime.get_surface_state(thread).get_active(surface)
                assert tile is not None
                owners = {c["component"]: c.get("@catalogId") for c in tile.payload.components}
                assert owners["Metric"] == owners["Table"] == visuals["catalogId"]
                assert owners["Column"] is None
    finally:
        await runtime.aclose()
