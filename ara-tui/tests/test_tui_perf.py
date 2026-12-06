"""Textual turn metrics through the real run, Markdown, and refresh lifecycle."""

from __future__ import annotations

import asyncio

import pytest
from ag_ui.core import (
    Interrupt,
    RunFinishedCancelledOutcome,
    RunFinishedEvent,
    RunFinishedInterruptOutcome,
    RunFinishedSuccessOutcome,
    RunStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
)
from conftest import FakeAGUITransport, wait_for_ui
from textual.await_complete import AwaitComplete
from textual.screen import Screen

from ara.settings import TelemetrySettings
from ara.telemetry import configure_telemetry, read_recent_logs, shutdown_telemetry
from ara.tui.app import AraTuiApp
from ara.tui.widgets.blocks import _MeasuredMarkdown
from ara.tui.widgets.composer import PromptSubmitted

IDS = {"thread_id": "thread-test", "run_id": "stream-fixture"}
PRIVATE = "fixture message body"


def transcript(outcome=None):
    return [
        RunStartedEvent(**IDS),
        TextMessageStartEvent(message_id="message", role="assistant"),
        TextMessageContentEvent(message_id="message", delta=PRIVATE),
        TextMessageEndEvent(message_id="message"),
        RunFinishedEvent(**IDS, outcome=outcome or RunFinishedSuccessOutcome()),
    ]


def finished(log):
    return [row for row in read_recent_logs(log_file=log) if row.fields.get("event") == "tui.turn.finish"]


@pytest.fixture
def local_perf(tmp_path):
    log = tmp_path / "tui.jsonl"
    configure_telemetry(settings=TelemetrySettings(enabled=False, perf_local=True, log_file=log))
    try:
        yield log
    finally:
        shutdown_telemetry()


@pytest.mark.anyio
async def test_measured_markdown_visible_refresh_and_span(local_perf):
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    configure_telemetry(
        settings=TelemetrySettings(enabled=False, log_file=local_perf),
        span_processor=SimpleSpanProcessor(exporter),
    )
    app = AraTuiApp(FakeAGUITransport([transcript()]))
    async with app.run_test() as pilot:
        await app.on_prompt_submitted(PromptSubmitted(PRIVATE))
        await asyncio.wait_for(app._active_run_task, 3)
        await pilot.pause()
        markdown = app.query_one(_MeasuredMarkdown)
        assert markdown.is_on_screen and markdown.screen is app.screen
        updated = markdown.update("another update")
        assert isinstance(updated, AwaitComplete)
        await updated

    entry, = finished(local_perf)
    assert entry.thread_id == IDS["thread_id"]
    assert entry.fields["run_id"] == IDS["run_id"]
    assert entry.fields["event_count"] == 5
    assert entry.fields["queue_wait_ms"] == 0
    assert entry.fields["stream_elapsed_ms"] > 0
    assert entry.fields["events_per_s"] > 0
    assert entry.fields["first_visible_text_ms"] >= 0
    assert entry.fields["markdown_update_count"] >= 1
    assert entry.fields["markdown_update_total_ms"] >= entry.fields["markdown_update_max_ms"] > 0
    assert entry.fields["action_batch_max_ms"] > 0
    turn, = [span for span in exporter.get_finished_spans() if span.name == "ara.tui.turn"]
    assert turn.attributes["ara.tui.first_visible_text_ms"] == entry.fields["first_visible_text_ms"]
    assert turn.attributes["ara.run_id"] == IDS["run_id"]
    assert PRIVATE not in local_perf.read_text()


@pytest.mark.anyio
@pytest.mark.parametrize("covered", ["offscreen", "other-screen"])
async def test_coalesced_stall_probe_and_hidden_widget(local_perf, monkeypatch, covered):
    if covered == "offscreen":
        monkeypatch.setattr(_MeasuredMarkdown, "is_on_screen", property(lambda _: False))
    else:
        monkeypatch.setattr(_MeasuredMarkdown, "is_on_screen", property(lambda _: True))
    app = AraTuiApp(FakeAGUITransport([transcript()]))
    original = app.call_after_refresh
    callbacks = []

    def hold_refresh(callback, *args, **kwargs):
        if callback == app._record_turn_refresh:
            callbacks.append((callback, args))
            return True
        return original(callback, *args, **kwargs)

    async with app.run_test() as pilot:
        monkeypatch.setattr(app, "call_after_refresh", hold_refresh)
        await app.on_prompt_submitted(PromptSubmitted(PRIVATE))
        task = app._active_run_task
        async with asyncio.timeout(2):
            while not callbacks or callbacks[0][1][0].first_text_widget is None:
                await asyncio.sleep(0.001)
        assert len(callbacks) == 1
        callback, (perf,) = callbacks.pop()
        if covered == "other-screen":
            await app.push_screen(Screen())
            assert perf.first_text_widget.screen is not app.screen
        perf.refresh_since -= 0.060
        callback(perf)
        await asyncio.wait_for(task, 3)
        await pilot.pause()

    entry, = finished(local_perf)
    assert "first_visible_text_ms" not in entry.fields
    assert entry.fields["refresh_stall_count"] == 1
    assert entry.fields["refresh_wait_max_ms"] >= 60


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["error", "interrupt", "cancel", "unmount"])
async def test_turn_finish_emitted_once_on_early_exit(local_perf, mode):
    reached = asyncio.Event()
    cancelled = asyncio.Event()

    class EarlyExit(FakeAGUITransport):
        async def stream_run(self, prompt=None, *, resume=None, forwarded_props=None):
            yield RunStartedEvent(**IDS)
            reached.set()
            if mode == "error":
                raise RuntimeError("fixture failure")
            if mode == "interrupt":
                yield RunFinishedEvent(**IDS, outcome=RunFinishedInterruptOutcome(
                    interrupts=[Interrupt(id="approve", reason="permission", message="Proceed?")],
                ))
            else:
                await cancelled.wait()
                yield RunFinishedEvent(**IDS, outcome=RunFinishedCancelledOutcome())

        def cancel(self):
            cancelled.set()

    app = AraTuiApp(EarlyExit([]))
    async with app.run_test():
        await app.on_prompt_submitted(PromptSubmitted(PRIVATE))
        task = app._active_run_task
        await asyncio.wait_for(reached.wait(), 2)
        if mode == "cancel":
            await app._cancel_active_run()
        elif mode != "unmount":
            await asyncio.wait_for(task, 2)

    entry, = finished(local_perf)
    assert entry.fields["outcome"] == {
        "error": "error", "interrupt": "interrupted", "cancel": "cancelled", "unmount": "cancelled",
    }[mode]
    assert app._turn_render_perf is None
    assert "first_visible_text_ms" not in entry.fields
    assert PRIVATE not in local_perf.read_text()


@pytest.mark.anyio
async def test_locally_queued_prompt_retains_submission_time(local_perf):
    release = asyncio.Event()
    started = asyncio.Event()

    class Queued(FakeAGUITransport):
        async def stream_run(self, prompt=None, *, resume=None, forwarded_props=None):
            if prompt == "first":
                started.set()
                await release.wait()
            for event in transcript():
                yield event

    app = AraTuiApp(Queued([]))
    async with app.run_test() as pilot:
        await app.on_prompt_submitted(PromptSubmitted("first"))
        await asyncio.wait_for(started.wait(), 2)
        await app.on_prompt_submitted(PromptSubmitted("queued", mode="followUp"))
        await asyncio.sleep(0.025)
        release.set()
        await wait_for_ui(pilot, lambda: len(finished(local_perf)) >= 2)
    assert sorted(row.fields["queue_wait_ms"] for row in finished(local_perf))[1] >= 20
