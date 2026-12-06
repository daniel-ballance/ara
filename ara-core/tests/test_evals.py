"""`ara eval`: isolated case runs, perf fields, saved-report compatibility, and Phoenix publishing."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx2
import pytest
from ag_ui.core import RunErrorEvent, RunFinishedEvent, TokenUsage
from pydantic_ai import Agent, ModelMessage
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel
from pydantic_ai.models.test import TestModel as LocalTestModel
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from ara.core import evals
from ara.core.evals import EvalCase, run_eval_suite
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


def test_eval_suite_and_phoenix_publisher_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ara_config_dir: Path
) -> None:
    """Verify `run_eval_suite` runs isolated fixtures, scores checks, and publishes to Phoenix REST."""
    monkeypatch.setattr("ara.core.evals.current_trace_id", lambda: "ab" * 16)

    recorded_calls: list[tuple[str, str, dict[str, Any]]] = []

    async def _upload_dataset(request: Request) -> JSONResponse:
        assert request.query_params.get("sync") == "true"
        body = await request.json()
        recorded_calls.append(("POST", "/v1/datasets/upload", body))
        return JSONResponse({"data": {"dataset_id": "ds-1", "version_id": "ver-1"}})

    async def _list_examples(_request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "data": {
                    "examples": [
                        {"id": "ex-1", "input": {"case_id": "read_version"}},
                        {"id": "ex-2", "input": {"case_id": "fix_greet"}},
                    ]
                }
            }
        )

    async def _create_exp(request: Request) -> JSONResponse:
        body = await request.json()
        recorded_calls.append(("POST", "/v1/datasets/ds-1/experiments", body))
        return JSONResponse({"data": {"id": "exp-1"}})

    async def _create_run(request: Request) -> JSONResponse:
        body = await request.json()
        recorded_calls.append(("POST", "/v1/experiments/exp-1/runs", body))
        return JSONResponse({"data": {"id": f"run-{body['dataset_example_id']}"}})

    async def _create_eval(request: Request) -> JSONResponse:
        body = await request.json()
        recorded_calls.append(("POST", "/v1/experiment_evaluations", body))
        return JSONResponse({"data": {"id": "ev-1"}})

    async def _trace_annots(request: Request) -> JSONResponse:
        body = await request.json()
        recorded_calls.append(("POST", "/v1/trace_annotations", body))
        return JSONResponse({"data": []})

    async def _span_annots(request: Request) -> JSONResponse:
        body = await request.json()
        recorded_calls.append(("POST", "/v1/span_annotations", body))
        return JSONResponse({"data": []})

    phoenix_mock = Starlette(
        routes=[
            Route("/v1/datasets/upload", _upload_dataset, methods=["POST"]),
            Route("/v1/datasets/{dataset_id}/examples", _list_examples, methods=["GET"]),
            Route("/v1/datasets/{dataset_id}/experiments", _create_exp, methods=["POST"]),
            Route("/v1/experiments/{experiment_id}/runs", _create_run, methods=["POST"]),
            Route("/v1/experiment_evaluations", _create_eval, methods=["POST"]),
            Route("/v1/trace_annotations", _trace_annots, methods=["POST"]),
            Route("/v1/span_annotations", _span_annots, methods=["POST"]),
        ]
    )

    def _mock_agent_loader(agent_name: str, _model: str | None) -> Agent[Any, Any]:
        async def _stream(messages: list[ModelMessage], _info: AgentInfo):
            prompt_text = str(messages[0])
            if len(messages) == 1:
                if "pyproject.toml" in prompt_text:
                    yield DeltaToolCalls({0: DeltaToolCall(name="fake_read", json_args='{}')})
                    return
                if "greet.py" in prompt_text:
                    yield DeltaToolCalls({0: DeltaToolCall(name="fake_fix", json_args='{}')})
                    return
            if "pyproject.toml" in prompt_text:
                yield "Package is sample-pkg version 2.4.1. token=unit-test-secret"
            else:
                yield "Updated greet.py cleanly."

        ag = Agent(FunctionModel(stream_function=_stream), name=agent_name)

        @ag.tool_plain
        def fake_read() -> str:
            return "sample-pkg 2.4.1"

        @ag.tool_plain
        def fake_fix() -> str:
            return "fixed"

        return ag

    # Use custom cases JSON to also test `--cases` loader + `file_assertions` + `forbid_writes`
    cases_file = tmp_path / "cases.yaml"
    cases_file.write_text(
        json.dumps(
            [
                EvalCase(
                    id="read_version",
                    prompt="Read pyproject.toml and report name & version.",
                    files={"pyproject.toml": 'name = "sample-pkg"\nversion = "2.4.1"\n'},
                    expected_substrings=["sample-pkg", "2.4.1"],
                    require_tool_use=True,
                    forbid_writes=True,
                ).model_dump(mode="json")
            ]
        ),
        encoding="utf-8",
    )

    async def _run() -> None:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=phoenix_mock),
            base_url="http://phoenix.local",
        ) as http:
            report = await run_eval_suite(
                agents=["py", "review"],
                models=["test:mock"],
                cases_path=cases_file,
                dataset_name="unit-evals",
                publish_phoenix=True,
                phoenix_url="http://phoenix.local",
                agent_loader=_mock_agent_loader,
                phoenix_client=http,
                configure_otel=False,
            )
            assert report.phoenix_error is None
            assert report.phoenix_dataset_id == "ds-1"
            assert len(report.summaries) == 2
            assert all(s.cases_passed == 1 and s.pass_rate == 1.0 for s in report.summaries)
            paths = [p for _, p, _ in recorded_calls]
            assert "/v1/datasets/upload" in paths
            assert "/v1/datasets/ds-1/experiments" in paths
            assert "/v1/experiments/exp-1/runs" in paths
            assert "/v1/experiment_evaluations" in paths
            assert "/v1/trace_annotations" in paths
            for summary, result in zip(report.summaries, report.results, strict=True):
                assert result.tool_calls == ["fake_read"]
                assert result.tool_calls_count == 1
                assert result.input_tokens > 0 and result.output_tokens > 0
                assert result.total_tokens == result.input_tokens + result.output_tokens
                assert result.active_duration_ms > 0 and result.ttft_ms is not None
                assert result.tokens_per_sec == pytest.approx(1000 * result.output_tokens / result.active_duration_ms)
                assert "unit-test-secret" in result.output
                assert summary.latency_p50_ms == summary.latency_p95_ms == result.duration_ms
                assert summary.ttft_p50_ms == summary.ttft_p95_ms == result.ttft_ms
                assert summary.perf_cases == summary.ttft_cases == summary.rate_cases == 1
            experiments = [body for _, path, body in recorded_calls if path.endswith("/experiments")]
            assert all(body["metadata"]["perf"]["ttft_cases"] == 1 for body in experiments)
            run_payloads = [body for _, path, body in recorded_calls if path.endswith("/runs")]
            assert all(body["output"].startswith("Package is sample-pkg version 2.4.1.") for body in run_payloads)
            assert all("unit-test-secret" not in body["output"] for body in run_payloads)
            trace_payload, = [body for _, path, body in recorded_calls if path.endswith("/trace_annotations")]
            for annotation in trace_payload["data"]:
                assert annotation["name"] == "eval.overall"
                assert annotation["metadata"]["perf"]["tool_calls_count"] == 1
                assert annotation["metadata"]["perf"]["tokens_per_sec"] > 0

    asyncio.run(_run())


def test_python_check_requires_truthy_return_and_workspace_confinement(tmp_path: Path) -> None:
    """Subprocess `python_check` passes only on a truthy return and never escapes the workspace."""
    (tmp_path / "check_false.py").write_text("def verify():\n    return False\n", encoding="utf-8")
    (tmp_path / "check_true.py").write_text("def verify():\n    return True\n", encoding="utf-8")
    assert evals._run_python_check(tmp_path, "check_false.py:verify").passed is False
    assert evals._run_python_check(tmp_path, "check_true.py:verify").passed is True
    assert evals._run_python_check(tmp_path, "../escape.py:verify").passed is False
