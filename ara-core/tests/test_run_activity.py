"""Exercise streamed lifecycle events using real Pydantic AI runs."""

import asyncio

import pytest
from ag_ui.core import CustomEvent, RunFinishedEvent
from pydantic_ai import Agent, RunContext
from pydantic_ai.capabilities import AbstractCapability, CompactionThreshold
from pydantic_ai.models.test import TestModel
from pydantic_ai_harness import SlidingWindowCompaction

from ara.core.protocol import NOTICE_EVENT_NAME
from ara.core.session import AraRuntime


def notices(events):
    return [e.value for e in events if isinstance(e, CustomEvent) and e.name == NOTICE_EVENT_NAME]


@pytest.mark.anyio
async def test_automatic_compaction_notices_hide_history(tmp_path):
    agent = Agent(TestModel(call_tools=[], custom_output_text="Done"), capabilities=[
        CompactionThreshold(tokens=500), SlidingWindowCompaction(keep_messages=1, preserve_first_user_message=False),
    ])
    rt = AraRuntime(agent, workspace_dir=tmp_path, enable_permissions=False)
    try:
        for prompt in ("intro", "private-history " * 1000, "next"):
            events = [e async for e in rt.stream_run(prompt)]
            assert isinstance(events[-1], RunFinishedEvent)
        start, end = notices(events)
        assert start["code"] == "compaction_requested"
        assert end["code"] == "compaction_completed"
        assert end["messagesAfter"] < end["messagesBefore"]
        assert end["handler"] == "sliding_window"
        assert "private-history" not in str([start, end])
    finally:
        await rt.aclose()


@pytest.mark.anyio
async def test_native_work_drains_before_finish_and_reports_usage(tmp_path):
    gate = asyncio.Event()

    class ReportUsage(AbstractCapability):
        async def after_model_request(self, ctx, *, request_context, response):
            response.usage.output_reasoning_tokens = 1
            return response

    agent = Agent(TestModel(call_tools=["start_work"]), capabilities=[ReportUsage()])

    @agent.tool
    async def start_work(ctx: RunContext[None]) -> str:
        ctx.in_flight.start(gate.wait, kind="test", id="1", name="private-tool-name")
        return "started"

    rt = AraRuntime(agent, workspace_dir=tmp_path, enable_permissions=False)
    unsubscribe = rt.perf.subscribe(lambda _: None)
    try:
        events = []
        async with asyncio.timeout(5):
            async for event in rt.stream_run("Go"):
                events.append(event)
                if (
                    isinstance(event, CustomEvent)
                    and event.name == NOTICE_EVENT_NAME
                    and event.value.get("code") == "work_started"
                ):
                    gate.set()
        assert notices(events)[0]["live"] == 1
        assert gate.is_set()
        assert "private-tool-name" not in str(notices(events))
        assert isinstance(events[-1], RunFinishedEvent)
        sample = rt.perf.recent(1)[0]
        assert sample.in_flight_peak == 1
        assert sample.reasoning_tokens == 2
    finally:
        gate.set()
        unsubscribe()
        await rt.aclose()
