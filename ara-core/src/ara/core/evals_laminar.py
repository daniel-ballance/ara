"""Publish Ara and Pydantic Evals reports through the Laminar HTTP API."""

from __future__ import annotations

from collections.abc import Sequence
from math import isfinite
from typing import TYPE_CHECKING, Any
from urllib.parse import quote
from uuid import UUID, uuid4

from httpx2 import HTTPError
from pydantic_core import to_jsonable_python

from ara.providers._http import managed_async_http_client
from ara.telemetry import sanitize_text
from ara.telemetry_urls import http_base_url

if TYPE_CHECKING:
    from ara.core.evals import EvalCase, EvalCaseResult, EvalRunReport

_CASE_PERF_FIELDS = {
    "ttft_ms", "first_event_ms", "active_duration_ms", "loop_lag_max_ms", "tool_calls_count",
    "input_tokens", "output_tokens", "total_tokens", "reasoning_tokens", "duration_ms", "tokens_per_sec",
}


class _PublishError(RuntimeError):
    pass


def index_eval_cases(cases: Sequence[EvalCase]) -> dict[str, EvalCase]:
    """Index cases without silently dropping duplicate IDs."""
    indexed: dict[str, EvalCase] = {}
    for case in cases:
        if case.id in indexed:
            raise ValueError(f"Duplicate eval case ID {case.id!r}.")
        indexed[case.id] = case
    return indexed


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
    cases_by_id = index_eval_cases(cases)
    report.laminar_url = None
    report.laminar_eval_id = None
    report.laminar_error = None
    for summary in report.summaries:
        summary.laminar_eval_id = None
    try:
        report.laminar_url = base = http_base_url(base_url.strip())
        points = [_ara_point(cases_by_id[result.case_id], result) for result in report.results]
        metadata = {
            "created_at": report.created_at.isoformat(),
            "targets": [summary.model_dump(mode="json", exclude={"laminar_eval_id"}) for summary in report.summaries],
        }
        async with managed_async_http_client(client) as http:
            eval_id = await _create_eval(http, base, api_key, report.dataset_name, group_name, metadata)
            report.laminar_eval_id = eval_id
            await _upload_points(http, base, api_key, eval_id, group_name, points)
    except Exception as exc:
        error = str(exc)
        report.laminar_error = sanitize_text(error.replace(api_key, "[REDACTED]") if api_key else error)
    else:
        for summary in report.summaries:
            if summary.cases_total:
                summary.laminar_eval_id = eval_id
    return report


def _sanitize_json(value: Any) -> Any:
    if isinstance(value, str):
        return sanitize_text(value, max_chars=None)
    if isinstance(value, list):
        return [_sanitize_json(item) for item in value]
    if isinstance(value, dict):
        return {
            _sanitize_json(key): "[REDACTED]" if sanitize_text(f"{key}=value") != f"{key}=value" else _sanitize_json(item)
            for key, item in value.items()
        }
    return value


def _pydantic_point(case: Any, *, failed: bool = False) -> dict[str, Any]:
    scores: dict[str, float] = {}
    for results in (() if failed else (case.assertions, case.scores)):
        for name, result in results.items():
            value = getattr(result, "value", result)
            if isinstance(value, (float, int)) and isfinite(value):
                scores[name] = float(value)
    if scores:
        scores.setdefault("overall", sum(scores.values()) / len(scores))

    metadata = _sanitize_json(to_jsonable_python(getattr(case, "metadata", None), fallback=str))
    if metadata is None:
        metadata = {}
    elif not isinstance(metadata, dict):
        metadata = {"case_metadata": metadata}
    if failed:
        metadata["error"] = sanitize_text(case.error_message)
        scores["overall"] = 0.0
    point = {
        "id": str(uuid4()),
        "taskId": getattr(case, "source_case_name", None) or case.name,
        "data": _sanitize_json(to_jsonable_python(case.inputs, fallback=str)),
        "target": _sanitize_json(to_jsonable_python(case.expected_output, fallback=str)),
        "metadata": metadata,
        "executorOutput": _sanitize_json(to_jsonable_python(None if failed else case.output, fallback=str)),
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
    """Publish completed and failed Pydantic Evals cases and return the evaluation ID."""
    base = http_base_url(base_url.strip())
    points = [_pydantic_point(case) for case in report.cases]
    points.extend(_pydantic_point(case, failed=True) for case in getattr(report, "failures", ()))
    metadata = _sanitize_json(to_jsonable_python(getattr(report, "experiment_metadata", None), fallback=str)) or {}
    async with managed_async_http_client(client) as http:
        eval_id = await _create_eval(http, base, api_key, name, group_name, metadata)
        await _upload_points(http, base, api_key, eval_id, group_name, points)
    return eval_id
