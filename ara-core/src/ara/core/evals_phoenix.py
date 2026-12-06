"""Arize Phoenix dataset, experiment, run, evaluation, and annotation publisher for `ara eval`."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from ara.providers._http import managed_async_http_client
from ara.telemetry import flush_telemetry, sanitize_text

if TYPE_CHECKING:
    from ara.core.evals import EvalCase, EvalCaseResult, EvalRunReport

_CASE_PERF_FIELDS = {
    "ttft_ms",
    "first_event_ms",
    "active_duration_ms",
    "loop_lag_max_ms",
    "tool_calls_count",
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "duration_ms",
    "tokens_per_sec",
}
_TARGET_PERF_FIELDS = {
    "latency_p50_ms",
    "latency_p95_ms",
    "ttft_p50_ms",
    "ttft_p95_ms",
    "avg_tokens_per_sec",
    "perf_cases",
    "ttft_cases",
    "rate_cases",
}


def _extract_json_data(resp: Any) -> dict[str, Any] | None:
    try:
        payload = resp.json()
    except Exception:
        return None
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        return payload["data"]
    return None


async def _post_annotations_with_retry(
    http: Any,
    url: str,
    records: list[dict[str, Any]],
    headers: dict[str, str],
    *,
    attempts: int = 3,
    delay_seconds: float = 0.5,
) -> tuple[int, str | None]:
    last_err: str | None = None
    for attempt in range(attempts):
        resp = await http.post(url, json={"data": records}, headers=headers)
        if resp.status_code in (200, 201):
            try:
                body = resp.json()
                data = body.get("data") if isinstance(body, dict) else None
                if isinstance(data, list):
                    return len(data), None
            except Exception:
                pass
            return len(records), None
        last_err = f"HTTP {resp.status_code}: {resp.text[:160]}"
        # 404/422 can occur briefly while Phoenix finishes indexing newly flushed OTel spans.
        if resp.status_code in (404, 422, 500, 502, 503) and attempt + 1 < attempts:
            await asyncio.sleep(delay_seconds)
            continue
        break
    return 0, last_err


async def publish_eval_to_phoenix(
    report: EvalRunReport,
    cases: Sequence[EvalCase],
    *,
    phoenix_url: str,
    headers: dict[str, str] | None = None,
    client: Any | None = None,
) -> EvalRunReport:
    """Publish dataset, per-target experiments, evaluations, and trace annotations to Arize Phoenix."""
    from ara.core.evals import _summarize_target

    base = phoenix_url.strip().rstrip("/")
    req_headers = {"Content-Type": "application/json", **(headers or {})}
    report.phoenix_url = base
    errors: list[str] = []

    async def _publish(http: Any) -> None:
        flush_telemetry(timeout_ms=2000)

        # 1. Upload dataset synchronously (`sync=true` returns dataset_id + version_id immediately).
        ds_payload = {
            "action": "create",
            "name": f"{report.dataset_name}-{report.created_at.strftime('%Y%m%d-%H%M%S')}",
            "description": f"Ara coding-agent evaluation dataset ({len(cases)} cases)",
            "inputs": [{"case_id": c.id, "prompt": c.prompt} for c in cases],
            "outputs": [
                {
                    "expected_substrings": c.expected_substrings,
                    "expected_any_substrings": c.expected_any_substrings,
                    "forbid_writes": c.forbid_writes,
                }
                for c in cases
            ],
            "metadata": [{"tags": c.tags, "description": c.description} for c in cases],
        }
        ds_resp = await http.post(
            f"{base}/v1/datasets/upload?sync=true",
            json=ds_payload,
            headers=req_headers,
        )
        if ds_resp.status_code not in (200, 201):
            errors.append(f"Dataset upload failed (HTTP {ds_resp.status_code}): {ds_resp.text[:200]}")
            return
        ds_data = _extract_json_data(ds_resp)
        dataset_id = ds_data.get("dataset_id") if ds_data else None
        version_id = ds_data.get("version_id") if ds_data else None
        if not dataset_id:
            errors.append("Phoenix dataset upload returned no dataset_id (sync=true required)")
            return
        report.phoenix_dataset_id = str(dataset_id)

        # 2. Fetch example IDs pinned to the uploaded version.
        ex_query = f"?{urlencode({'version_id': str(version_id)})}" if version_id else ""
        ex_resp = await http.get(
            f"{base}/v1/datasets/{dataset_id}/examples{ex_query}",
            headers=req_headers,
        )
        example_id_by_case: dict[str, str] = {}
        if ex_resp.status_code == 200:
            ex_data = _extract_json_data(ex_resp) or {}
            for ex in ex_data.get("examples") or []:
                if not isinstance(ex, dict):
                    continue
                cid = (ex.get("input") or {}).get("case_id")
                ex_id = ex.get("id")
                if cid and ex_id:
                    example_id_by_case[str(cid)] = str(ex_id)
        else:
            errors.append(f"Dataset examples fetch failed (HTTP {ex_resp.status_code})")

        # 3. Create one Phoenix Experiment per `(agent, model)` target + upload runs & evaluations.
        by_target: dict[tuple[str, str], list[EvalCaseResult]] = {}
        for res in report.results:
            by_target.setdefault((res.agent, res.model), []).append(res)

        summary_by_target = {(s.agent, s.model): s for s in report.summaries}

        for (agent_name, model_name), target_results in by_target.items():
            target_summary = summary_by_target.get((agent_name, model_name))
            if target_summary is None:
                target_summary = _summarize_target(agent_name, model_name, target_results)
            exp_body: dict[str, Any] = {
                "name": f"{agent_name} @ {model_name}",
                "description": f"Ara eval run for agent={agent_name}, model={model_name}",
                "metadata": {
                    "agent": agent_name,
                    "model": model_name,
                    "perf": target_summary.model_dump(include=_TARGET_PERF_FIELDS, exclude_none=True),
                },
            }
            if version_id:
                exp_body["version_id"] = str(version_id)
            exp_resp = await http.post(
                f"{base}/v1/datasets/{dataset_id}/experiments",
                json=exp_body,
                headers=req_headers,
            )
            if exp_resp.status_code not in (200, 201):
                errors.append(
                    f"Experiment create failed for {agent_name}@{model_name} (HTTP {exp_resp.status_code})"
                )
                continue
            exp_data = _extract_json_data(exp_resp)
            exp_id = exp_data.get("id") if exp_data else None
            if not exp_id:
                errors.append(f"Experiment create returned no id for {agent_name}@{model_name}")
                continue
            if (agent_name, model_name) in summary_by_target:
                summary_by_target[(agent_name, model_name)].phoenix_experiment_id = str(exp_id)

            for r in target_results:
                ex_id = example_id_by_case.get(r.case_id)
                if not ex_id:
                    errors.append(f"Missing Phoenix dataset example id for case {r.case_id}")
                    continue
                run_resp = await http.post(
                    f"{base}/v1/experiments/{exp_id}/runs",
                    json={
                        "dataset_example_id": ex_id,
                        "output": sanitize_text(r.output, max_chars=None),
                        "repetition_number": 1,
                        "start_time": r.started_at.isoformat(),
                        "end_time": r.ended_at.isoformat(),
                        "trace_id": r.trace_id,
                        "error": sanitize_text(r.error, max_chars=None) if r.error is not None else None,
                    },
                    headers=req_headers,
                )
                if run_resp.status_code not in (200, 201):
                    errors.append(
                        f"Experiment run upload failed for {r.case_id} (HTTP {run_resp.status_code})"
                    )
                    continue
                run_data = _extract_json_data(run_resp)
                run_id = run_data.get("id") if run_data else None
                if not run_id:
                    errors.append(f"Experiment run returned no id for {r.case_id}")
                    continue

                eval_entries = [
                    (
                        "overall",
                        "pass" if r.passed else "fail",
                        r.score,
                        f"{sum(c.passed for c in r.checks)}/{len(r.checks)} checks passed",
                    ),
                    *[
                        (c.name, "pass" if c.passed else "fail", c.score, c.explanation)
                        for c in r.checks
                    ],
                ]
                for eval_name, label, score, explanation in eval_entries:
                    ev_resp = await http.post(
                        f"{base}/v1/experiment_evaluations",
                        json={
                            "experiment_run_id": str(run_id),
                            "name": eval_name,
                            "annotator_kind": "CODE",
                            "start_time": r.ended_at.isoformat(),
                            "end_time": r.ended_at.isoformat(),
                            "result": {
                                "label": label,
                                "score": score,
                                "explanation": sanitize_text(explanation, max_chars=None),
                            },
                        },
                        headers=req_headers,
                    )
                    if ev_resp.status_code not in (200, 201):
                        errors.append(
                            f"Experiment eval upload failed ({r.case_id}/{eval_name}: HTTP {ev_resp.status_code})"
                        )

        # 4. Attach synchronous trace & span annotations so Phoenix's Traces chart lights up.
        trace_annots: list[dict[str, Any]] = []
        span_annots: list[dict[str, Any]] = []
        for r in report.results:
            if r.trace_id:
                trace_annots.append(
                    {
                        "trace_id": r.trace_id,
                        "name": "eval.overall",
                        "annotator_kind": "CODE",
                        "identifier": r.case_id,
                        "result": {
                            "label": "pass" if r.passed else "fail",
                            "score": r.score,
                            "explanation": sanitize_text(
                                f"{r.case_id}: {sum(c.passed for c in r.checks)}/{len(r.checks)} checks passed"
                            ),
                        },
                        "metadata": {
                            "case_id": r.case_id,
                            "agent": r.agent,
                            "model": r.model,
                            "perf": r.model_dump(include=_CASE_PERF_FIELDS, exclude_none=True),
                        },
                    }
                )
            if r.span_id:
                for c in r.checks:
                    span_annots.append(
                        {
                            "span_id": r.span_id,
                            "name": f"eval.{c.name}",
                            "annotator_kind": "CODE",
                            "identifier": r.case_id,
                            "result": {
                                "label": "pass" if c.passed else "fail",
                                "score": c.score,
                                "explanation": sanitize_text(c.explanation, max_chars=None),
                            },
                        }
                    )

        sent = 0
        if trace_annots:
            n_ok, err = await _post_annotations_with_retry(
                http, f"{base}/v1/trace_annotations?sync=true", trace_annots, req_headers
            )
            sent += n_ok
            if err:
                errors.append(f"Trace annotations failed: {err}")
        if span_annots:
            n_ok, err = await _post_annotations_with_retry(
                http, f"{base}/v1/span_annotations?sync=true", span_annots, req_headers
            )
            sent += n_ok
            if err:
                errors.append(f"Span annotations failed: {err}")
        report.phoenix_annotations_sent = sent

    try:
        if client is not None:
            await _publish(client)
        else:
            async with managed_async_http_client(timeout=15.0) as http:
                await _publish(http)
    except Exception as exc:
        errors.append(f"{type(exc).__name__}: {exc}")

    if errors:
        report.phoenix_errors = errors
        report.phoenix_error = "; ".join(errors[:3])
    return report
