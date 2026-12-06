"""Typed Kestra OSS read-only HTTP client, models, and flow input schema normalization.

Pure standalone module using `httpx2` + `pydantic` (zero `ara-core` imports).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import httpx2
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

MAX_PAGE_SIZE = 200
_SENSITIVE_KEY_TOKENS = ("token", "secret", "password", "apikey", "api_key", "credential")


class KestraClientError(RuntimeError):
    """Actionable upstream Kestra HTTP/API error."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class KestraSettings(BaseSettings):
    """Configuration for the Ara Kestra MCP server (`ARA_MCP_KESTRA_*`)."""

    model_config = SettingsConfigDict(
        env_prefix="ARA_MCP_KESTRA_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    url: str = "http://127.0.0.1:8081"
    """Base URL of the Kestra instance (e.g. `http://127.0.0.1:8081`)."""

    username: str = ""
    """Optional Kestra Basic Auth username (email format)."""

    password: str = ""
    """Optional Kestra Basic Auth password."""

    api_token: str = ""
    """Optional Bearer API token (used instead of Basic Auth when provided)."""

    tenant: str = "main"
    """Kestra tenant segment (`main` for Kestra 1.x OSS; empty string falls back to `/api/v1`)."""

    timeout_seconds: float = Field(default=15.0, ge=1.0, le=120.0)
    default_page_size: int = Field(default=50, ge=1, le=MAX_PAGE_SIZE)
    mask_error_details: bool = True


# ---------------------------------------------------------------------------
# Typed return models (published as MCP `outputSchema`)
# ---------------------------------------------------------------------------


class FlowSummary(BaseModel):
    namespace: str
    flow_id: str
    revision: int
    description: str = ""
    disabled: bool = False
    input_count: int = 0
    trigger_count: int = 0
    labels: dict[str, str] = Field(default_factory=dict)


class FlowList(BaseModel):
    items: list[FlowSummary]
    total: int
    limit: int
    offset: int
    next_offset: int | None = None


class FlowRevisionSchema(BaseModel):
    namespace: str
    flow_id: str
    revision: int
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=dict)
    raw_input_count: int = 0


class ExecutionSummary(BaseModel):
    execution_id: str
    namespace: str
    flow_id: str
    flow_revision: int | None = None
    state: str
    site_id: int | None = None
    site_slug: str | None = None
    labels: dict[str, str] = Field(default_factory=dict)
    start_date: str = ""
    end_date: str | None = None
    duration_ms: int | None = None


class ExecutionList(BaseModel):
    items: list[ExecutionSummary]
    total: int
    limit: int
    offset: int
    next_offset: int | None = None


class TaskRunSummary(BaseModel):
    task_run_id: str
    task_id: str
    state: str
    attempts: int = 1
    start_date: str = ""
    end_date: str | None = None


class ExecutionDetail(BaseModel):
    execution_id: str
    namespace: str
    flow_id: str
    flow_revision: int | None = None
    state: str
    site_id: int | None = None
    site_slug: str | None = None
    labels: dict[str, str] = Field(default_factory=dict)
    inputs: dict[str, Any] = Field(default_factory=dict)
    task_runs: list[TaskRunSummary] = Field(default_factory=list)
    start_date: str = ""
    end_date: str | None = None


class ExecutionLogEntry(BaseModel):
    seq: int
    timestamp: str = ""
    level: str = "INFO"
    task_id: str | None = None
    message: str = ""


class ExecutionLogPage(BaseModel):
    execution_id: str
    items: list[ExecutionLogEntry]
    total: int
    next_cursor: int | None = None
    truncated: bool = False


class KestraSummaryResource(BaseModel):
    url: str
    api_prefix: str
    flow_count: int
    execution_count: int


# ---------------------------------------------------------------------------
# Pure normalization helpers
# ---------------------------------------------------------------------------


def _parse_labels(raw: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict) and item.get("key") is not None:
                out[str(item["key"])] = str(item.get("value", ""))
    elif isinstance(raw, Mapping):
        for k, v in raw.items():
            out[str(k)] = str(v)
    return out


def _coerce_int(raw: Any) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        cleaned = raw.strip()
        if cleaned.isdigit():
            return int(cleaned)
    return None


def extract_execution_site_meta(raw: Mapping[str, Any]) -> tuple[int | None, str | None]:
    """Extract immutable integer `site_id` and `site_slug` from Kestra labels or inputs."""
    labels = _parse_labels(raw.get("labels"))
    inputs = raw.get("inputs") if isinstance(raw.get("inputs"), Mapping) else {}
    site_id = _coerce_int(labels.get("site_id"))
    if site_id is None:
        site_id = _coerce_int(inputs.get("site_id"))
    site_slug = labels.get("site_slug") or (
        str(inputs["site_slug"]) if inputs.get("site_slug") is not None else None
    )
    return site_id, site_slug


def _redact_inputs(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, Any] = {}
    for k, v in raw.items():
        key_str = str(k)
        lowered = key_str.lower()
        if any(tok in lowered for tok in _SENSITIVE_KEY_TOKENS):
            out[key_str] = "<redacted>" if v else ""
        else:
            out[key_str] = v
    return out


def _parse_iso_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    cleaned = value.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(cleaned)
    except ValueError:
        return None


def _duration_ms(raw_state: Mapping[str, Any]) -> int | None:
    start = _parse_iso_timestamp(str(raw_state.get("startDate") or ""))
    end = _parse_iso_timestamp(str(raw_state.get("endDate") or ""))
    if start is not None and end is not None:
        return max(0, int((end - start).total_seconds() * 1000))
    return None


_KESTRA_TYPE_MAP: dict[str, dict[str, Any]] = {
    "STRING": {"type": "string"},
    "INT": {"type": "integer"},
    "FLOAT": {"type": "number"},
    "BOOL": {"type": "boolean"},
    "BOOLEAN": {"type": "boolean"},
    "DATETIME": {"type": "string", "format": "date-time"},
    "DATE": {"type": "string", "format": "date"},
    "TIME": {"type": "string", "format": "time"},
    "DURATION": {"type": "string"},
    "JSON": {"type": "object"},
    "ARRAY": {"type": "array"},
    "URI": {"type": "string", "format": "uri"},
    "SECRET": {"type": "string", "writeOnly": True},
    "ENUM": {"type": "string"},
    "MULTISELECT": {"type": "array", "items": {"type": "string"}},
}


def _coerce_typed_default(raw_default: Any, json_type: str | None) -> Any:
    if not isinstance(raw_default, str):
        return raw_default
    stripped = raw_default.strip()
    if json_type == "boolean":
        lowered = stripped.lower()
        if lowered == "true":
            return True
        if lowered == "false":
            return False
    elif json_type == "integer":
        try:
            return int(stripped)
        except ValueError:
            return raw_default
    elif json_type == "number":
        try:
            return float(stripped)
        except ValueError:
            return raw_default
    return raw_default


def build_flow_input_json_schema(raw_inputs: Any) -> dict[str, Any]:
    """Convert Kestra flow `inputs` declarations into a normalized JSON Schema object."""
    properties: dict[str, Any] = {}
    required: list[str] = []
    if not isinstance(raw_inputs, list):
        return {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
    for item in raw_inputs:
        if not isinstance(item, Mapping):
            continue
        field_id = str(item.get("id") or "").strip()
        if not field_id:
            continue
        k_type = str(item.get("type") or "STRING").upper()
        prop: dict[str, Any] = dict(_KESTRA_TYPE_MAP.get(k_type, {"type": "string"}))
        if item.get("displayName"):
            prop["title"] = str(item["displayName"])
        if item.get("description"):
            prop["description"] = str(item["description"])
        if "defaults" in item and item["defaults"] is not None:
            prop["default"] = _coerce_typed_default(item["defaults"], prop.get("type"))
        if isinstance(item.get("values"), list) and item["values"]:
            if prop.get("type") == "array":
                prop["items"] = {"type": "string", "enum": list(item["values"])}
            else:
                prop["enum"] = list(item["values"])
        properties[field_id] = prop
        is_required = item.get("required", True) is not False and "defaults" not in item
        if is_required:
            required.append(field_id)
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def _execution_to_summary(ex: Mapping[str, Any]) -> ExecutionSummary:
    state_obj = ex.get("state") if isinstance(ex.get("state"), Mapping) else {}
    site_id, site_slug = extract_execution_site_meta(ex)
    return ExecutionSummary(
        execution_id=str(ex.get("id") or ""),
        namespace=str(ex.get("namespace") or ""),
        flow_id=str(ex.get("flowId") or ""),
        flow_revision=ex.get("flowRevision") if isinstance(ex.get("flowRevision"), int) else None,
        state=str(state_obj.get("current") or ""),
        site_id=site_id,
        site_slug=site_slug,
        labels=_parse_labels(ex.get("labels")),
        start_date=str(state_obj.get("startDate") or ""),
        end_date=str(state_obj["endDate"]) if state_obj.get("endDate") else None,
        duration_ms=_duration_ms(state_obj),
    )


# ---------------------------------------------------------------------------
# Async Kestra OSS HTTP client (`httpx2`)
# ---------------------------------------------------------------------------


class KestraClient:
    """Read-only async Kestra REST API client."""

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

    def _client_kwargs(self) -> dict[str, Any]:
        headers = {"Accept": "application/json"}
        auth: tuple[str, str] | None = None
        token = self.settings.api_token.strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        elif self.settings.username:
            auth = (self.settings.username, self.settings.password)
        return {
            "base_url": self._base_url,
            "headers": headers,
            "auth": auth,
            "timeout": self.settings.timeout_seconds,
            "transport": self._transport,
        }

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
            [f"/api/v1/{self.settings.tenant.strip('/')}", "/api/v1"]
            if self.settings.tenant.strip("/")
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
                labels=_parse_labels(f.get("labels")),
            )
            for f in raw_items
        ]
        next_offset = offset + len(items) if offset + len(items) < total else None
        return FlowList(items=items, total=total, limit=limit, offset=offset, next_offset=next_offset)

    async def get_flow_revision_schema(
        self,
        namespace: str,
        flow_id: str,
        *,
        revision: int | None = None,
    ) -> FlowRevisionSchema:
        flow_obj: Mapping[str, Any] | None = None
        if revision is not None:
            revs = await self._get(f"flows/{namespace}/{flow_id}/revisions")
            if isinstance(revs, list):
                for rev_item in revs:
                    if isinstance(rev_item, Mapping) and rev_item.get("revision") == revision:
                        flow_obj = rev_item
                        break
            if flow_obj is None:
                raise KestraClientError(
                    f"Flow {namespace}/{flow_id} revision {revision} not found.",
                    status_code=404,
                )
        else:
            flow_obj = await self._get(f"flows/{namespace}/{flow_id}")
        raw_inputs = flow_obj.get("inputs") or []
        return FlowRevisionSchema(
            namespace=str(flow_obj.get("namespace") or namespace),
            flow_id=str(flow_obj.get("id") or flow_id),
            revision=int(flow_obj.get("revision") or revision or 1),
            description=str(flow_obj.get("description") or ""),
            input_schema=build_flow_input_json_schema(raw_inputs),
            raw_input_count=len(raw_inputs) if isinstance(raw_inputs, list) else 0,
        )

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
        since_dt = _parse_iso_timestamp(since)
        if since_dt is not None:
            params["startDate"] = since_dt.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        elif since:
            params["startDate"] = since
        data = await self._get("executions/search", params)
        raw_items = data.get("results") or []

        matched: list[ExecutionSummary] = []
        for ex in raw_items:
            summary = _execution_to_summary(ex)
            if site_id is not None and summary.site_id != site_id:
                continue
            if state and summary.state.upper() != state.upper():
                continue
            if since_dt is not None:
                ex_dt = _parse_iso_timestamp(summary.start_date)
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
            labels=_parse_labels(ex.get("labels")),
            inputs=_redact_inputs(ex.get("inputs")),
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
