"""`ara eval`: isolated case runs, perf fields, saved-report compatibility, and Laminar publishing."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx2
import pytest
from ag_ui.core import RunErrorEvent, RunFinishedEvent, TokenUsage
from pydantic_ai import Agent, ModelMessage
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel
from pydantic_ai.models.test import TestModel as LocalTestModel

from ara.core import evals
from ara.core.evals import EvalCase, publish_pydantic_eval_report_to_laminar, run_eval_suite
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
                    TokenUsage(input_tokens=1, output_tokens=2, reasoning_tokens=1, total_tokens=3),
                ])
                yield RunFinishedEvent(thread_id="t", run_id="r", usage=[
                    TokenUsage(input_tokens=4, total_tokens=4),
                    TokenUsage(input_tokens=0, output_tokens=6, reasoning_tokens=4, total_tokens=6),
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
    assert result.reasoning_tokens == 5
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


@pytest.mark.anyio
async def test_eval_suite_publishes_scored_cases_to_laminar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ara_config_dir: Path,
) -> None:
    monkeypatch.setattr("ara.core.evals.current_trace_id", lambda: "ab" * 16)
    monkeypatch.setenv("LMNR_PROJECT_API_KEY", "laminar-test-key")
    monkeypatch.setenv("LMNR_BASE_URL", "http://laminar.local")
    recorded_calls = []

    def laminar(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "POST"
        assert request.url.host == "laminar.local"
        assert request.headers["Authorization"] == "Bearer laminar-test-key"
        assert request.headers["Content-Type"] == "application/json"
        recorded_calls.append((request.url.path, json.loads(request.content)))
        return httpx2.Response(200, json={"id": "eval-1"})

    def agent_loader(agent_name: str, _model: str | None) -> Agent[Any, Any]:
        async def stream(messages: list[ModelMessage], _info: AgentInfo):
            if len(messages) == 1:
                yield DeltaToolCalls({0: DeltaToolCall(name="fake_read", json_args="{}")})
            else:
                yield "Package is sample-pkg version 2.4.1. token=unit-test-secret"

        agent = Agent(FunctionModel(stream_function=stream), name=agent_name)

        @agent.tool_plain
        def fake_read() -> str:
            return "sample-pkg 2.4.1"

        return agent

    case = EvalCase(
        id="read_version",
        prompt="Read pyproject.toml and report name & version.",
        files={"pyproject.toml": 'name = "sample-pkg"\nversion = "2.4.1"\n'},
        expected_substrings=["sample-pkg", "2.4.1"],
        require_tool_use=True,
        forbid_writes=True,
    )
    cases_file = tmp_path / "cases.json"
    cases_file.write_text(json.dumps([case.model_dump(mode="json")]), encoding="utf-8")
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(laminar)) as client:
        report = await run_eval_suite(
            agents=["py", "review"],
            models=["test:mock"],
            cases_path=cases_file,
            dataset_name="unit-evals",
            publish_laminar=True,
            group_name="coding",
            agent_loader=agent_loader,
            laminar_client=client,
            configure_otel=False,
        )
        assert not client.is_closed

    assert report.laminar_error is None
    assert report.laminar_eval_id == "eval-1"
    assert report.laminar_url == "http://laminar.local"
    (create_path, create), (points_path, upload) = recorded_calls
    assert (create_path, points_path) == ("/v1/evals", "/v1/evals/eval-1/datapoints")
    assert create["name"] == "unit-evals"
    assert create["groupName"] == upload["groupName"] == "coding"
    assert len({UUID(point["id"]) for point in upload["points"]}) == 2
    for summary, result, target, point in zip(
        report.summaries, report.results, create["metadata"]["targets"], upload["points"], strict=True,
    ):
        assert summary.laminar_eval_id == report.laminar_eval_id
        assert summary.cases_passed == 1 and summary.pass_rate == 1.0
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
        assert target["ttft_cases"] == 1
        assert point["taskId"] == f"{summary.agent}/test:mock/read_version"
        assert point["traceId"] == "abababab-abab-abab-abab-abababababab"
        assert point["data"]["prompt"] == case.prompt
        assert point["target"]["expected_substrings"] == case.expected_substrings
        assert point["executorOutput"].startswith("Package is sample-pkg version 2.4.1.")
        assert "unit-test-secret" not in point["executorOutput"]
        assert point["metadata"]["perf"]["tool_calls_count"] == 1
        assert point["metadata"]["perf"]["tokens_per_sec"] > 0
        assert point["scores"] == {"overall": 1.0, **{check.name: 1.0 for check in result.checks}}
        assert all(isinstance(score, float) for score in point["scores"].values())


@pytest.mark.anyio
async def test_pydantic_eval_adapter_preserves_structured_values_and_scores() -> None:
    case = SimpleNamespace(
        name="paris", inputs={"country": "France"}, expected_output="Paris", output="Paris",
        scores={"accuracy": SimpleNamespace(value=0.75)}, assertions={"nonempty": SimpleNamespace(value=True)},
        trace_id="cd" * 16, metadata={"fixture": "capitals"},
    )
    calls = []

    def laminar(request: httpx2.Request) -> httpx2.Response:
        calls.append((request.url.path, json.loads(request.content)))
        return httpx2.Response(201, json={"evalId": "eval-2"})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(laminar)) as client:
        evaluation = await publish_pydantic_eval_report_to_laminar(
            SimpleNamespace(cases=[case]), name="capitals", base_url="http://laminar.local/",
            api_key="test", client=client,
        )
    assert evaluation == "eval-2"
    assert calls[0] == ("/v1/evals", {"name": "capitals", "groupName": "default", "metadata": {}})
    assert calls[1][0] == "/v1/evals/eval-2/datapoints"
    point, = calls[1][1]["points"]
    assert point["data"] == {"country": "France"}
    assert point["target"] == point["executorOutput"] == "Paris"
    assert point["metadata"] == {"fixture": "capitals"}
    assert point["scores"] == {"accuracy": 0.75, "nonempty": 1.0, "overall": 0.875}
    assert point["traceId"] == "cdcdcdcd-cdcd-cdcd-cdcd-cdcdcdcdcdcd"


@pytest.mark.anyio
async def test_eval_retains_id_when_datapoint_upload_fails() -> None:
    def laminar(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/v1/evals":
            return httpx2.Response(200, json={"id": "eval-3"})
        return httpx2.Response(503, text="upstream echoed key laminar-test-key")

    result = evals.EvalCaseResult(case_id="c", agent="a", model="m", passed=True, score=1, duration_ms=0)
    report = evals.EvalRunReport(dataset_name="test", results=[result])
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(laminar)) as client:
        await evals.publish_eval_to_laminar(
            report, [EvalCase(id="c", prompt="hi")], base_url="http://laminar.local", api_key="laminar-test-key",
            client=client,
        )
    assert report.laminar_eval_id == "eval-3"
    assert report.laminar_error == "Laminar datapoint upload failed (HTTP 503)."


def test_eval_rejects_duplicate_case_ids_before_filtering(tmp_path: Path) -> None:
    path = tmp_path / "cases.yaml"
    path.write_text("cases:\n  - {id: same, prompt: first}\n  - {id: same, prompt: second}\n")
    with pytest.raises(ValueError, match="Duplicate eval case ID 'same'"):
        evals.load_eval_cases(path, case_ids=["other"], read_only_only=True)


@pytest.mark.anyio
async def test_laminar_eval_publish_rejects_duplicate_case_ids() -> None:
    def request(_request: httpx2.Request) -> httpx2.Response:
        pytest.fail("Duplicate case IDs reached Laminar")

    report = evals.EvalRunReport(dataset_name="test")
    duplicate = [EvalCase(id="same", prompt=prompt) for prompt in ("first", "second")]
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(request)) as client:
        with pytest.raises(ValueError, match="Duplicate eval case ID 'same'"):
            await evals.publish_eval_to_laminar(
                report, duplicate, base_url="https://laminar.example", api_key="test", client=client,
            )


@pytest.mark.anyio
async def test_eval_retains_report_after_unexpected_publish_failure() -> None:
    def request(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/v1/evals":
            return httpx2.Response(201, json={"id": "partial"})
        raise TypeError("serialization failed with opaque-credential and password=private")

    case = EvalCase(id="case", prompt="test")
    result = evals.EvalCaseResult(case_id=case.id, agent="a", model="m", passed=True, score=1, duration_ms=0)
    report = evals.EvalRunReport(dataset_name="test", results=[result])
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(request)) as client:
        returned = await evals.publish_eval_to_laminar(
            report, [case], base_url="https://laminar.example", api_key="opaque-credential", client=client,
        )
    assert returned is report and returned.results == [result]
    assert report.laminar_eval_id == "partial"
    assert report.laminar_error == "serialization failed with [REDACTED] and password=[REDACTED]"


@pytest.mark.anyio
async def test_eval_publish_override_does_not_reuse_configured_key(monkeypatch) -> None:
    monkeypatch.setenv("LMNR_PROJECT_API_KEY", "host-key")
    monkeypatch.setenv("LMNR_BASE_URL", "https://laminar.example")
    with pytest.raises(ValueError, match="project key for this origin"):
        await run_eval_suite(
            agents=["py"], models=[None], publish_laminar=True, laminar_url="https://other.example",
            configure_otel=False,
        )


@pytest.mark.anyio
async def test_pydantic_eval_adapter_redacts_payload_and_includes_failures() -> None:
    class CustomInput:
        def __str__(self):
            return "Bearer secret-from-object"

    case = SimpleNamespace(
        name="success", inputs={"items": [CustomInput()], "api_key": "secret-in-dict"},
        expected_output="expected token=sensitive-target", output={"reply": "Bearer sensitive-output"},
        assertions={}, scores={},
    )
    failure = SimpleNamespace(
        name="failure", inputs={"text": "token=sensitive-input"}, expected_output=None,
        error_message="upstream password=sensitive-error", trace_id="ff" * 16,
    )
    calls = []

    def request(request: httpx2.Request) -> httpx2.Response:
        calls.append(json.loads(request.content))
        return httpx2.Response(201, json={"id": "report"})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(request)) as client:
        assert await publish_pydantic_eval_report_to_laminar(
            SimpleNamespace(cases=[case], failures=[failure]), name="report", base_url="https://laminar.example",
            api_key="test", client=client,
        ) == "report"
    completed, failed = calls[1]["points"]
    assert completed["data"] == {"items": ["Bearer [REDACTED]"], "api_key": "[REDACTED]"}
    assert completed["target"] == "expected token=[REDACTED]"
    assert completed["executorOutput"] == {"reply": "Bearer [REDACTED]"}
    assert failed["taskId"] == "failure"
    assert failed["data"] == {"text": "token=[REDACTED]"}
    assert failed["metadata"] == {"error": "upstream password=[REDACTED]"}
    assert failed["scores"] == {"overall": 0.0}
    assert failed["executorOutput"] is None
    assert failed["traceId"] == "ffffffff-ffff-ffff-ffff-ffffffffffff"


def test_python_check_requires_truthy_return_and_workspace_confinement(tmp_path: Path) -> None:
    """Subprocess `python_check` passes only on a truthy return and never escapes the workspace."""
    (tmp_path / "check_false.py").write_text("def verify():\n    return False\n", encoding="utf-8")
    (tmp_path / "check_true.py").write_text("def verify():\n    return True\n", encoding="utf-8")
    assert evals._run_python_check(tmp_path, "check_false.py:verify").passed is False
    assert evals._run_python_check(tmp_path, "check_true.py:verify").passed is True
    assert evals._run_python_check(tmp_path, "../escape.py:verify").passed is False
