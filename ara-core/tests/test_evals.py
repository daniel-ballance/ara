"""Evaluation performance fields and compatibility with saved reports."""

from __future__ import annotations

import pytest
from ag_ui.core import RunErrorEvent, RunFinishedEvent, TokenUsage
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel as LocalTestModel

from ara.core import evals
from ara.core.session import AraRuntime
from ara.perf import RuntimePerf


@pytest.mark.anyio
async def test_eval_sums_terminal_usage_and_reads_perf_after_stream_exhaustion(monkeypatch) -> None:
    calls = []

    class EvalRuntime(AraRuntime):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._perf = RuntimePerf(clock=lambda: 1.0)

        async def stream_run(self, prompt):
            assert self.perf.enabled
            turn = self.perf.start_turn("t", "r", "test", "m")
            try:
                yield RunErrorEvent(message="error", usage=[
                    TokenUsage(input_tokens=1, output_tokens=2, total_tokens=3),
                ])
                yield RunFinishedEvent(thread_id="t", run_id="r", usage=[
                    TokenUsage(input_tokens=4, total_tokens=4),
                    TokenUsage(input_tokens=0, output_tokens=6, total_tokens=6),
                ])
            finally:
                calls.append("stream finalized")
                self.perf.finish_turn(turn, "error")

        async def aclose(self):
            calls.append("closed")
            assert not self.perf._subscribers
            await super().aclose()

    monkeypatch.setattr(evals, "AraRuntime", EvalRuntime)
    result = await evals.run_single_eval_case(
        evals.EvalCase(id="sample", prompt="hi"), agent_name="test", model_label="m",
        agent_factory=lambda: Agent(LocalTestModel()),
    )
    assert calls == ["stream finalized", "closed"]
    assert result.error == "error"
    assert (result.input_tokens, result.output_tokens, result.total_tokens) == (5, 8, 13)
    assert result.active_duration_ms == 0 and result.tokens_per_sec is None
    assert result.ttft_ms is None and result.tool_calls_count == 0


def test_eval_old_json_and_percentile_compatibility() -> None:
    case = evals.EvalCaseResult.model_validate_json(
        '{"case_id":"old","agent":"a","model":"m","passed":true,"score":1,"duration_ms":4}'
    )
    assert case.input_tokens is None and case.ttft_ms is None and case.active_duration_ms is None
    old = evals.EvalTargetSummary.model_validate_json(
        '{"agent":"a","model":"m","cases_total":1,"cases_passed":1,"pass_rate":1,"avg_score":1,"latency_p50_ms":4}'
    )
    assert old.perf_cases == old.ttft_cases == old.rate_cases == 0
    assert old.latency_p95_ms is None
    other = case.model_copy(update={"duration_ms": 10, "ttft_ms": 0.0, "tokens_per_sec": 0.0, "active_duration_ms": 1.0})
    summary = evals._summarize_target("a", "m", [case, other])
    assert summary.latency_p50_ms == summary.latency_p95_ms == 10
    assert summary.ttft_p50_ms == summary.ttft_p95_ms == summary.avg_tokens_per_sec == 0
    assert summary.perf_cases == summary.ttft_cases == summary.rate_cases == 1
    empty = evals._summarize_target("a", "m", [])
    assert empty.latency_p50_ms == 0 and empty.latency_p95_ms is None
