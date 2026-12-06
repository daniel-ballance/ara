"""Typed Kestra OSS return models, input schema normalization, and plan-digest helpers.

Pure standalone module using `pydantic` (zero `ara-core` imports).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

MAX_PAGE_SIZE = 200
_SENSITIVE_KEY_TOKENS = ("token", "secret", "password", "apikey", "api_key", "credential")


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


class ExecutionPlan(BaseModel):
    """Read-only dry-run preview pinned to a Kestra flow revision and canonical inputs."""

    plan_digest: str
    namespace: str
    flow_id: str
    revision: int
    inputs: dict[str, Any] = Field(default_factory=dict)
    will_pause: bool = False
    summary: str


class ExecutionTriggerResult(BaseModel):
    ok: bool = True
    execution_id: str
    namespace: str
    flow_id: str
    revision: int
    state: str
    plan_digest: str
    deduplicated: bool = False
    summary: str


class ExecutionResumeResult(BaseModel):
    ok: bool = True
    execution_id: str
    previous_state: str
    state: str
    resumed: bool = True
    deduplicated: bool = False
    summary: str


def parse_labels(raw: Any) -> dict[str, str]:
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
    labels = parse_labels(raw.get("labels"))
    inputs = raw.get("inputs") if isinstance(raw.get("inputs"), Mapping) else {}
    site_id = _coerce_int(labels.get("site_id"))
    if site_id is None:
        site_id = _coerce_int(inputs.get("site_id"))
    site_slug = labels.get("site_slug") or (
        str(inputs["site_slug"]) if inputs.get("site_slug") is not None else None
    )
    return site_id, site_slug


def redact_inputs(raw: Any) -> dict[str, Any]:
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


def parse_iso_timestamp(value: str | None) -> datetime | None:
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
    start = parse_iso_timestamp(str(raw_state.get("startDate") or ""))
    end = parse_iso_timestamp(str(raw_state.get("endDate") or ""))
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


def execution_to_summary(ex: Mapping[str, Any]) -> ExecutionSummary:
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
        labels=parse_labels(ex.get("labels")),
        start_date=str(state_obj.get("startDate") or ""),
        end_date=str(state_obj["endDate"]) if state_obj.get("endDate") else None,
        duration_ms=_duration_ms(state_obj),
    )


def flow_has_pause_task(tasks: Any) -> bool:
    if not isinstance(tasks, list):
        return False
    for task in tasks:
        if not isinstance(task, Mapping):
            continue
        t_type = str(task.get("type") or "")
        if t_type.endswith(".Pause"):
            return True
        for nested_key in ("tasks", "then", "else", "errors"):
            if flow_has_pause_task(task.get(nested_key)):
                return True
    return False


def compute_execution_plan_digest(
    *,
    namespace: str,
    flow_id: str,
    revision: int,
    inputs: Mapping[str, Any],
) -> str:
    """Compute a deterministic SHA-256 digest over pinned flow revision and canonical inputs."""
    filtered = {
        str(k): v
        for k, v in inputs.items()
        if str(k) not in {"plan_digest", "idempotency_key"}
    }
    canonical = {
        "namespace": namespace,
        "flow_id": flow_id,
        "revision": int(revision),
        "inputs": filtered,
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"
