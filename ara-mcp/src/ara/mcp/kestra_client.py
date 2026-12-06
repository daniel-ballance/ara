"""Typed Kestra OSS async HTTP client (`httpx2`) with guarded preview/trigger/resume.

Pure standalone module using `httpx2` + `pydantic` (zero `ara-core` imports).
"""

from __future__ import annotations

import json
from collections import OrderedDict
from collections.abc import Mapping
from datetime import UTC
from typing import Any

import httpx2
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from ara.mcp.kestra_models import (
    MAX_PAGE_SIZE,
    ExecutionDetail,
    ExecutionList,
    ExecutionLogEntry,
    ExecutionLogPage,
    ExecutionPlan,
    ExecutionResumeResult,
    ExecutionSummary,
    ExecutionTriggerResult,
    FlowList,
    FlowRevisionSchema,
    FlowSummary,
    KestraSummaryResource,
    TaskRunSummary,
    build_flow_input_json_schema,
    compute_execution_plan_digest,
    execution_to_summary,
    extract_execution_site_meta,
    flow_has_pause_task,
    parse_iso_timestamp,
    parse_labels,
    redact_inputs,
)

__all__ = [
    "MAX_PAGE_SIZE",
    "ExecutionDetail",
    "ExecutionList",
    "ExecutionLogEntry",
    "ExecutionLogPage",
    "ExecutionPlan",
    "ExecutionResumeResult",
    "ExecutionSummary",
    "ExecutionTriggerResult",
    "FlowList",
    "FlowRevisionSchema",
    "FlowSummary",
    "KestraClient",
    "KestraClientError",
    "KestraSettings",
    "KestraSummaryResource",
    "TaskRunSummary",
    "build_flow_input_json_schema",
    "compute_execution_plan_digest",
    "extract_execution_site_meta",
]


class KestraClientError(RuntimeError):
    """Actionable upstream Kestra HTTP/API error."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class KestraSettings(BaseSettings):
    """Configuration for the Ara Kestra MCP server (`ARA_MCP_KESTRA_*`)."""

    model_config = SettingsConfigDict(env_prefix="ARA_MCP_KESTRA_", extra="ignore")

    url: str = "http://127.0.0.1:8081"
    username: str = ""
    password: str = ""
    api_token: str = ""
    tenant: str = "main"
    timeout_seconds: float = Field(default=15.0, ge=1.0, le=120.0)
    default_page_size: int = Field(default=50, ge=1, le=MAX_PAGE_SIZE)
    mask_error_details: bool = True


def _serialize_form_inputs(inputs: Mapping[str, Any]) -> dict[str, tuple[None, str]]:
    files: dict[str, tuple[None, str]] = {}
    for key, val in inputs.items():
        if val is None:
            continue
        if isinstance(val, bool):
            files[str(key)] = (None, "true" if val else "false")
        elif isinstance(val, (dict, list)):
            files[str(key)] = (None, json.dumps(val, separators=(",", ":")))
        else:
            files[str(key)] = (None, str(val))
    return files


class KestraClient:
    """Async Kestra REST API client supporting read-only queries and guarded pause/resume writes."""

    def __init__(
        self,
        settings: KestraSettings,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self._base_url = settings.url.rstrip("/")
        self._transport = transport
        self._http: httpx2.AsyncClient | None = None
        self._api_prefix: str | None = None
        self._trigger_receipts: OrderedDict[str, ExecutionTriggerResult] = OrderedDict()
        self._resume_receipts: OrderedDict[str, ExecutionResumeResult] = OrderedDict()

    def _client_kwargs(self) -> dict[str, Any]:
        headers = {"Accept": "application/json"}
        auth: tuple[str, str] | None = None
        token = self.settings.api_token.strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        elif self.settings.username:
            auth = (self.settings.username, self.settings.password)
        kwargs: dict[str, Any] = {
            "base_url": self._base_url,
            "headers": headers,
            "timeout": self.settings.timeout_seconds,
        }
        if auth is not None:
            kwargs["auth"] = auth
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return kwargs

    async def open(self) -> None:
        if self._http is None:
            self._http = httpx2.AsyncClient(**self._client_kwargs())

    async def close(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    async def _resolve_prefix(self) -> str:
        if self._api_prefix is not None:
            return self._api_prefix
        if self._http is None:
            await self.open()
        assert self._http is not None
        candidates = (
            [f"/api/v1/{self.settings.tenant}", "/api/v1"]
            if self.settings.tenant
            else ["/api/v1", "/api/v1/main"]
        )
        for prefix in candidates:
            try:
                resp = await self._http.get(f"{prefix}/flows/search", params={"size": 1})
            except Exception as exc:
                raise KestraClientError(f"Kestra connection failed at {self._base_url}: {exc}") from exc
            if resp.status_code == 200:
                self._api_prefix = prefix
                return prefix
            if resp.status_code in (401, 403):
                raise KestraClientError(
                    f"Kestra authentication failed ({resp.status_code}). Check ARA_MCP_KESTRA_USERNAME/PASSWORD or API_TOKEN.",
                    status_code=resp.status_code,
                )
        raise KestraClientError(f"Could not resolve Kestra API prefix at {self._base_url}.")

    async def _get(self, subpath: str, params: dict[str, Any] | None = None) -> Any:
        if self._http is None:
            await self.open()
        assert self._http is not None
        prefix = await self._resolve_prefix()
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        url = f"{prefix}/{subpath.lstrip('/')}"
        try:
            resp = await self._http.get(url, params=clean_params)
        except Exception as exc:
            raise KestraClientError(f"Kestra request failed for {url}: {exc}") from exc
        if resp.status_code == 404:
            raise KestraClientError(f"Kestra resource not found: {subpath}", status_code=404)
        if resp.status_code >= 400:
            raise KestraClientError(
                f"Kestra API error ({resp.status_code}) on {url}: {resp.text[:240]}",
                status_code=resp.status_code,
            )
        return resp.json()

    async def _post(
        self,
        subpath: str,
        *,
        params: dict[str, Any] | None = None,
        files: dict[str, tuple[None, str]] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        if self._http is None:
            await self.open()
        assert self._http is not None
        prefix = await self._resolve_prefix()
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        url = f"{prefix}/{subpath.lstrip('/')}"
        req_kwargs: dict[str, Any] = {"params": clean_params}
        if files is not None:
            req_kwargs["files"] = files
        elif json_body is not None:
            req_kwargs["json"] = json_body
        try:
            resp = await self._http.post(url, **req_kwargs)
        except Exception as exc:
            raise KestraClientError(f"Kestra POST failed for {url}: {exc}") from exc
        if resp.status_code == 404:
            raise KestraClientError(f"Kestra resource not found: {subpath}", status_code=404)
        if resp.status_code >= 400:
            raise KestraClientError(
                f"Kestra API error ({resp.status_code}) on POST {url}: {resp.text[:240]}",
                status_code=resp.status_code,
            )
        if not resp.content:
            return {}
        try:
            return resp.json()
        except Exception:
            return {}

    async def list_flows(
        self,
        *,
        namespace: str | None = None,
        query: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> FlowList:
        page_num = (offset // limit) + 1
        data = await self._get(
            "flows/search",
            {"namespace": namespace, "q": query, "size": limit, "page": page_num},
        )
        raw_items = data.get("results") or []
        total = int(data.get("total") or len(raw_items))
        items = [
            FlowSummary(
                namespace=str(f.get("namespace") or ""),
                flow_id=str(f.get("id") or ""),
                revision=int(f.get("revision") or 1),
                description=str(f.get("description") or ""),
                disabled=bool(f.get("disabled", False)),
                input_count=len(f.get("inputs") or []),
                trigger_count=len(f.get("triggers") or []),
                labels=parse_labels(f.get("labels")),
            )
            for f in raw_items
        ]
        next_offset = offset + len(items) if offset + len(items) < total else None
        return FlowList(items=items, total=total, limit=limit, offset=offset, next_offset=next_offset)

    async def _fetch_flow_obj(
        self,
        namespace: str,
        flow_id: str,
        *,
        revision: int | None = None,
    ) -> Mapping[str, Any]:
        if revision is not None:
            revs = await self._get(f"flows/{namespace}/{flow_id}/revisions")
            if isinstance(revs, list):
                for rev_item in revs:
                    if isinstance(rev_item, Mapping) and rev_item.get("revision") == revision:
                        return rev_item
            raise KestraClientError(
                f"Flow {namespace}/{flow_id} revision {revision} not found.",
                status_code=404,
            )
        raw = await self._get(f"flows/{namespace}/{flow_id}")
        if not isinstance(raw, Mapping):
            raise KestraClientError(f"Unexpected response for flow {namespace}/{flow_id}.")
        return raw

    async def get_flow_revision_schema(
        self,
        namespace: str,
        flow_id: str,
        *,
        revision: int | None = None,
    ) -> FlowRevisionSchema:
        flow_obj = await self._fetch_flow_obj(namespace, flow_id, revision=revision)
        raw_inputs = flow_obj.get("inputs") or []
        return FlowRevisionSchema(
            namespace=str(flow_obj.get("namespace") or namespace),
            flow_id=str(flow_obj.get("id") or flow_id),
            revision=int(flow_obj.get("revision") or revision or 1),
            description=str(flow_obj.get("description") or ""),
            input_schema=build_flow_input_json_schema(raw_inputs),
            raw_input_count=len(raw_inputs) if isinstance(raw_inputs, list) else 0,
        )

    async def preview_flow_execution(
        self,
        namespace: str,
        flow_id: str,
        *,
        inputs: Mapping[str, Any] | None = None,
        revision: int | None = None,
    ) -> ExecutionPlan:
        """Read-only preview validating inputs against a pinned flow revision and computing `plan_digest`."""
        flow_obj = await self._fetch_flow_obj(namespace, flow_id, revision=revision)
        resolved_rev = int(flow_obj.get("revision") or revision or 1)
        schema = build_flow_input_json_schema(flow_obj.get("inputs") or [])
        declared = set((schema.get("properties") or {}).keys())
        clean_inputs = dict(inputs or {})
        unknown = sorted(k for k in clean_inputs if k not in declared and k not in {"plan_digest", "idempotency_key"})
        if declared and unknown:
            raise KestraClientError(
                f"Unknown input(s) {unknown} for {namespace}/{flow_id}@rev{resolved_rev}.",
                status_code=400,
            )
        missing_req = [
            req for req in (schema.get("required") or [])
            if req not in clean_inputs or clean_inputs[req] is None
        ]
        if missing_req:
            raise KestraClientError(
                f"Missing required input(s) {missing_req} for {namespace}/{flow_id}@rev{resolved_rev}.",
                status_code=400,
            )
        digest = compute_execution_plan_digest(
            namespace=namespace,
            flow_id=flow_id,
            revision=resolved_rev,
            inputs=clean_inputs,
        )
        will_pause = flow_has_pause_task(flow_obj.get("tasks"))
        device_ids = clean_inputs.get("device_ids")
        target_note = f" on {len(device_ids)} device(s)" if isinstance(device_ids, list) else ""
        pause_note = " (will pause for approval)" if will_pause else ""
        return ExecutionPlan(
            plan_digest=digest,
            namespace=namespace,
            flow_id=flow_id,
            revision=resolved_rev,
            inputs=redact_inputs(clean_inputs),
            will_pause=will_pause,
            summary=f"Run {namespace}/{flow_id}@rev{resolved_rev}{target_note}{pause_note}",
        )

    async def trigger_flow_execution(
        self,
        namespace: str,
        flow_id: str,
        *,
        inputs: Mapping[str, Any] | None = None,
        plan_digest: str,
        revision: int | None = None,
        idempotency_key: str | None = None,
    ) -> ExecutionTriggerResult:
        """Guarded write: recompute live revision `plan_digest`, fail closed on drift, deduplicate by key."""
        clean_key = idempotency_key.strip() if isinstance(idempotency_key, str) and idempotency_key.strip() else None
        if clean_key is not None and clean_key in self._trigger_receipts:
            return self._trigger_receipts[clean_key].model_copy(update={"deduplicated": True})

        live_plan = await self.preview_flow_execution(
            namespace, flow_id, inputs=inputs, revision=revision,
        )
        if live_plan.plan_digest != plan_digest.strip():
            raise KestraClientError(
                "plan_digest_mismatch: flow revision or inputs drifted since preview. "
                f"Expected {plan_digest!r}, live state is {live_plan.plan_digest!r}. Re-preview before triggering.",
                status_code=409,
            )

        submit_inputs = dict(inputs or {})
        flow_obj = await self._fetch_flow_obj(namespace, flow_id, revision=live_plan.revision)
        declared_inputs = {
            str(item.get("id")) for item in (flow_obj.get("inputs") or []) if isinstance(item, Mapping)
        }
        if "plan_digest" in declared_inputs:
            submit_inputs["plan_digest"] = live_plan.plan_digest
        if clean_key is not None and "idempotency_key" in declared_inputs:
            submit_inputs["idempotency_key"] = clean_key

        form_files = _serialize_form_inputs(submit_inputs)
        created = await self._post(
            f"executions/{namespace}/{flow_id}",
            files=form_files if form_files else None,
        )
        exec_id = str(created.get("id") or "")
        state_cur = str((created.get("state") or {}).get("current") or "CREATED")
        res_rev = int(created.get("flowRevision") or live_plan.revision)
        result = ExecutionTriggerResult(
            ok=True,
            execution_id=exec_id,
            namespace=namespace,
            flow_id=flow_id,
            revision=res_rev,
            state=state_cur,
            plan_digest=live_plan.plan_digest,
            deduplicated=False,
            summary=f"Triggered {namespace}/{flow_id}@rev{res_rev} -> execution {exec_id} ({state_cur})",
        )
        if clean_key is not None:
            self._trigger_receipts[clean_key] = result
            while len(self._trigger_receipts) > 128:
                self._trigger_receipts.popitem(last=False)
        return result

    async def resume_paused_execution(
        self,
        execution_id: str,
        *,
        on_resume: Mapping[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> ExecutionResumeResult:
        """Approve and resume a `PAUSED` Kestra execution (idempotent on `idempotency_key`)."""
        clean_key = idempotency_key.strip() if isinstance(idempotency_key, str) and idempotency_key.strip() else None
        if clean_key is not None and clean_key in self._resume_receipts:
            return self._resume_receipts[clean_key].model_copy(update={"deduplicated": True})

        detail = await self.get_execution_detail(execution_id)
        if detail.state.upper() != "PAUSED":
            raise KestraClientError(
                f"Execution {execution_id!r} is in state {detail.state!r}, not PAUSED.",
                status_code=409,
            )
        form_files = _serialize_form_inputs(on_resume or {})
        await self._post(
            f"executions/{execution_id}/resume",
            files=form_files if form_files else None,
        )
        after = await self.get_execution_detail(execution_id)
        result = ExecutionResumeResult(
            ok=True,
            execution_id=execution_id,
            previous_state=detail.state,
            state=after.state,
            resumed=True,
            deduplicated=False,
            summary=f"Resumed execution {execution_id} ({detail.state} -> {after.state})",
        )
        if clean_key is not None:
            self._resume_receipts[clean_key] = result
            while len(self._resume_receipts) > 128:
                self._resume_receipts.popitem(last=False)
        return result

    async def list_executions(
        self,
        *,
        namespace: str | None = None,
        flow_id: str | None = None,
        site_id: int | None = None,
        state: str | None = None,
        since: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> ExecutionList:
        params: dict[str, Any] = {
            "namespace": namespace,
            "flowId": flow_id,
            "size": MAX_PAGE_SIZE,
            "page": 1,
            "sort": "state.startDate:desc",
        }
        if state:
            params["state"] = state.upper()
        since_dt = parse_iso_timestamp(since)
        if since_dt is not None:
            params["startDate"] = since_dt.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        elif since:
            params["startDate"] = since
        data = await self._get("executions/search", params)
        raw_items = data.get("results") or []

        matched: list[ExecutionSummary] = []
        for ex in raw_items:
            summary = execution_to_summary(ex)
            if site_id is not None and summary.site_id != site_id:
                continue
            if state and summary.state.upper() != state.upper():
                continue
            if since_dt is not None:
                ex_dt = parse_iso_timestamp(summary.start_date)
                if ex_dt is not None and ex_dt < since_dt:
                    continue
            matched.append(summary)

        total = len(matched)
        page = matched[offset : offset + limit]
        next_offset = offset + len(page) if offset + len(page) < total else None
        return ExecutionList(items=page, total=total, limit=limit, offset=offset, next_offset=next_offset)

    async def get_execution_detail(self, execution_id: str) -> ExecutionDetail:
        ex = await self._get(f"executions/{execution_id}")
        state_obj = ex.get("state") if isinstance(ex.get("state"), Mapping) else {}
        site_id, site_slug = extract_execution_site_meta(ex)
        task_runs = [
            TaskRunSummary(
                task_run_id=str(tr.get("id") or ""),
                task_id=str(tr.get("taskId") or ""),
                state=str((tr.get("state") or {}).get("current") or ""),
                attempts=len(tr.get("attempts") or []) or 1,
                start_date=str((tr.get("state") or {}).get("startDate") or ""),
                end_date=str((tr.get("state") or {}).get("endDate")) if (tr.get("state") or {}).get("endDate") else None,
            )
            for tr in (ex.get("taskRunList") or [])
            if isinstance(tr, Mapping)
        ]
        return ExecutionDetail(
            execution_id=str(ex.get("id") or execution_id),
            namespace=str(ex.get("namespace") or ""),
            flow_id=str(ex.get("flowId") or ""),
            flow_revision=ex.get("flowRevision") if isinstance(ex.get("flowRevision"), int) else None,
            state=str(state_obj.get("current") or ""),
            site_id=site_id,
            site_slug=site_slug,
            labels=parse_labels(ex.get("labels")),
            inputs=redact_inputs(ex.get("inputs")),
            task_runs=task_runs,
            start_date=str(state_obj.get("startDate") or ""),
            end_date=str(state_obj["endDate"]) if state_obj.get("endDate") else None,
        )

    async def get_execution_logs(
        self,
        execution_id: str,
        *,
        task_id: str | None = None,
        level: str | None = None,
        cursor: int = 0,
        limit: int = 100,
    ) -> ExecutionLogPage:
        params: dict[str, Any] = {}
        if level:
            params["minLevel"] = level.upper()
        raw = await self._get(f"logs/{execution_id}", params)
        rows = raw if isinstance(raw, list) else (raw.get("results") or [] if isinstance(raw, Mapping) else [])
        entries: list[ExecutionLogEntry] = []
        for idx, row in enumerate(rows):
            if not isinstance(row, Mapping):
                continue
            row_task_id = str(row["taskId"]) if row.get("taskId") is not None else None
            if task_id and row_task_id != task_id:
                continue
            entries.append(
                ExecutionLogEntry(
                    seq=idx,
                    timestamp=str(row.get("timestamp") or ""),
                    level=str(row.get("level") or "INFO"),
                    task_id=row_task_id,
                    message=str(row.get("message") or "")[:512],
                )
            )
        total = len(entries)
        page = entries[cursor : cursor + limit]
        next_cursor = cursor + len(page) if cursor + len(page) < total else None
        return ExecutionLogPage(
            execution_id=execution_id,
            items=page,
            total=total,
            next_cursor=next_cursor,
            truncated=next_cursor is not None,
        )

    async def summary(self) -> KestraSummaryResource:
        prefix = await self._resolve_prefix()
        flows = await self._get("flows/search", {"size": 1})
        execs = await self._get("executions/search", {"size": 1})
        return KestraSummaryResource(
            url=self._base_url,
            api_prefix=prefix,
            flow_count=int(flows.get("total") or 0),
            execution_count=int(execs.get("total") or 0),
        )
