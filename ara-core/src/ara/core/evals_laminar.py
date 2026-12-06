"""Publish Ara and Pydantic Evals reports through the Laminar HTTP API."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from math import isfinite
from typing import TYPE_CHECKING, Any
from urllib.parse import quote
from uuid import UUID, uuid4

from httpx2 import HTTPError
from pydantic_core import to_jsonable_python

from ara.perf_summary import http_base_url
from ara.providers._http import managed_async_http_client
from ara.telemetry import sanitize_text

if TYPE_CHECKING:
    from ara.core.evals import EvalCase, EvalCaseResult, EvalRunReport

_CASE_PERF_FIELDS = {
    "ttft_ms", "first_event_ms", "active_duration_ms", "loop_lag_max_ms", "tool_calls_count",
    "input_tokens", "output_tokens", "total_tokens", "duration_ms", "tokens_per_sec",
}


class _PublishError(RuntimeError):
    pass


async def _post(client: Any, url: str, payload: dict[str, Any], api_key: str, action: str) -> Any:
    try:
        response = await client.post(
            url, json=payload, headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            follow_redirects=False,
        )
    except HTTPError:
        raise _PublishError(f"Laminar {action} request failed.") from None
    if not 200 <= response.status_code < 300:
        raise _PublishError(f"Laminar {action} failed (HTTP {response.status_code}).")
    return response


async def _create_eval(client: Any, base: str, api_key: str, name: str, group_name: str, metadata: Any) -> str:
    response = await _post(
        client, f"{base}/v1/evals", {"name": name, "groupName": group_name, "metadata": metadata},
        api_key, "evaluation creation",
    )
    try:
        payload = response.json()
    except ValueError:
        payload = None
    eval_id = (payload.get("id") or payload.get("evalId")) if isinstance(payload, dict) else None
    if not isinstance(eval_id, str) or not eval_id.strip() or eval_id in {".", ".."}:
        raise _PublishError("Laminar evaluation creation returned no evaluation ID.")
    return eval_id


async def _upload_points(
    client: Any, base: str, api_key: str, eval_id: str, group_name: str, points: list[dict[str, Any]],
) -> None:
    if points:
        await _post(
            client, f"{base}/v1/evals/{quote(eval_id, safe='')}/datapoints",
            {"groupName": group_name, "points": points}, api_key, "datapoint upload",
        )


def _add_trace_id(point: dict[str, Any], trace_id: str | None) -> None:
    if trace_id:
        try:
            trace = UUID(trace_id)
        except ValueError:
            return
        if trace.int:
            point["traceId"] = str(trace)


def _ara_point(case: EvalCase, result: EvalCaseResult) -> dict[str, Any]:
    point = {
        "id": str(uuid4()),
        "taskId": f"{result.agent}/{result.model}/{case.id}",
        "data": {"case_id": case.id, "prompt": sanitize_text(case.prompt, max_chars=None)},
        "target": {
            "expected_substrings": [sanitize_text(value, max_chars=None) for value in case.expected_substrings],
            "expected_any_substrings": [sanitize_text(value, max_chars=None) for value in case.expected_any_substrings],
            "forbid_writes": case.forbid_writes,
        },
        "metadata": {
            "agent": result.agent, "model": result.model, "passed": result.passed, "tags": case.tags,
            "description": sanitize_text(case.description),
            "error": sanitize_text(result.error, max_chars=None) if result.error else None,
            "perf": result.model_dump(include=_CASE_PERF_FIELDS, exclude_none=True),
        },
        "executorOutput": sanitize_text(result.output, max_chars=None),
        "scores": {**{check.name: float(check.score) for check in result.checks}, "overall": float(result.score)},
    }
    _add_trace_id(point, result.trace_id)
    return point


async def publish_eval_to_laminar(
    report: EvalRunReport,
    cases: Sequence[EvalCase],
    *,
    base_url: str,
    api_key: str,
    group_name: str = "default",
    client: Any | None = None,
) -> EvalRunReport:
    """Publish an Ara run and record its Laminar ID, including on a partial upload."""
    base = http_base_url(base_url.strip())
    cases_by_id = {case.id: case for case in cases}
    points = [_ara_point(cases_by_id[result.case_id], result) for result in report.results]
    report.laminar_url = base
    report.laminar_eval_id = None
    report.laminar_error = None
    for summary in report.summaries:
        summary.laminar_eval_id = None
    metadata = {
        "created_at": report.created_at.isoformat(),
        "targets": [summary.model_dump(mode="json", exclude={"laminar_eval_id"}) for summary in report.summaries],
    }
    try:
        async with managed_async_http_client(client) as http:
            eval_id = await _create_eval(http, base, api_key, report.dataset_name, group_name, metadata)
            report.laminar_eval_id = eval_id
            await _upload_points(http, base, api_key, eval_id, group_name, points)
    except _PublishError as exc:
        report.laminar_error = str(exc)
    else:
        for summary in report.summaries:
            if summary.cases_total:
                summary.laminar_eval_id = eval_id
    return report


def _pydantic_point(case: Any) -> dict[str, Any]:
    scores: dict[str, float] = {}
    for results in (case.assertions, case.scores):
        for name, result in results.items():
            value = getattr(result, "value", result)
            if isinstance(value, (float, int)) and isfinite(value):
                scores[name] = float(value)
    if scores:
        scores.setdefault("overall", sum(scores.values()) / len(scores))

    metadata = to_jsonable_python(getattr(case, "metadata", None))
    if metadata is None:
        metadata = {}
    point = {
        "id": str(uuid4()),
        "taskId": getattr(case, "source_case_name", None) or case.name,
        "data": to_jsonable_python(case.inputs),
        "target": to_jsonable_python(case.expected_output),
        "metadata": metadata if isinstance(metadata, Mapping) else {"case_metadata": metadata},
        "executorOutput": to_jsonable_python(case.output),
        "scores": scores,
    }
    _add_trace_id(point, getattr(case, "trace_id", None))
    return point


async def publish_pydantic_eval_report_to_laminar(
    report: Any,
    *,
    name: str,
    base_url: str,
    api_key: str,
    group_name: str = "default",
    client: Any | None = None,
) -> str:
    """Publish completed Pydantic Evals cases and return the Laminar evaluation ID."""
    base = http_base_url(base_url.strip())
    points = [_pydantic_point(case) for case in report.cases]
    metadata = to_jsonable_python(getattr(report, "experiment_metadata", None)) or {}
    async with managed_async_http_client(client) as http:
        eval_id = await _create_eval(http, base, api_key, name, group_name, metadata)
        await _upload_points(http, base, api_key, eval_id, group_name, points)
    return eval_id
