"""Opt-in durable background event triage coordinator (Flow C).

Enforces declarative `match` filtering (no arbitrary Monty `when` scripts), mandatory `case_key`
deduplication, per-rule sliding-window rate limits, and causality loop guards (`origin_depth`).
"""

from __future__ import annotations

import fnmatch
import re
import time
from collections import deque
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

TriageAction = Literal["spawned", "deduplicated", "rate_limited", "loop_blocked", "ignored"]
TriageCaseStatus = Literal["open", "acknowledged", "resolved"]

_TEMPLATE_VAR_RE = re.compile(r"\{([A-Za-z0-9_.-]+)\}")


class TriageRule(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str = Field(min_length=1, max_length=64)
    server: str = Field(min_length=1, max_length=64)
    event: str = Field(min_length=1, max_length=128)
    match: dict[str, Any] = Field(default_factory=dict)
    case_key_template: str = Field(min_length=1, max_length=160, alias="caseKeyTemplate")
    module_id: str | None = Field(default=None, alias="moduleId")
    cooldown_seconds: float = Field(default=300.0, ge=0.0, le=86400.0, alias="cooldownSeconds")
    max_per_minute: int = Field(default=10, ge=1, le=120, alias="maxPerMinute")
    enabled: bool = True

    @field_validator("case_key_template")
    @classmethod
    def _non_blank_key(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("caseKeyTemplate is mandatory and cannot be blank.")
        return cleaned


class TriageCase(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    case_id: str = Field(alias="caseId")
    case_key: str = Field(alias="caseKey")
    rule_name: str = Field(alias="ruleName")
    server: str
    event: str
    module_id: str | None = Field(default=None, alias="moduleId")
    status: TriageCaseStatus = "open"
    occurrences: int = Field(default=1, ge=1)
    first_seen_at: str = Field(alias="firstSeenAt")
    last_seen_at: str = Field(alias="lastSeenAt")
    last_payload: dict[str, Any] = Field(default_factory=dict, alias="lastPayload")

    def to_wire(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True)


class TriageDecision(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    action: TriageAction
    rule_name: str | None = Field(default=None, alias="ruleName")
    case_key: str | None = Field(default=None, alias="caseKey")
    case_id: str | None = Field(default=None, alias="caseId")
    reason: str = ""

    def to_wire(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True)


def _lookup_dotted(data: Mapping[str, Any], path: str) -> Any:
    cur: Any = data
    for seg in path.split("."):
        if isinstance(cur, Mapping) and seg in cur:
            cur = cur[seg]
        else:
            return None
    return cur


def _declarative_match(match_spec: Mapping[str, Any], payload: Mapping[str, Any]) -> bool:
    for key, expected in match_spec.items():
        actual = _lookup_dotted(payload, key)
        if isinstance(expected, str) and any(ch in expected for ch in "*?["):
            if actual is None or not fnmatch.fnmatchcase(str(actual), expected):
                return False
        elif isinstance(expected, list):
            if actual not in expected:
                return False
        elif actual != expected:
            return False
    return True


def _render_case_key(template: str, server: str, event: str, payload: Mapping[str, Any]) -> str:
    context: dict[str, Any] = {"server": server, "event": event, **payload}

    def _replace(match: re.Match[str]) -> str:
        val = _lookup_dotted(context, match.group(1))
        return "" if val is None else str(val)

    rendered = _TEMPLATE_VAR_RE.sub(_replace, template).strip()
    return rendered[:160]


class DurableTriageCoordinator:
    """Bounded, loop-guarded background triage coordinator (Flow C)."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] | None = None,
        on_case_spawned: Callable[[TriageCase], None] | None = None,
        max_cases: int = 250,
    ) -> None:
        self._clock = clock or time.monotonic
        self._on_case_spawned = on_case_spawned
        self._max_cases = max(1, max_cases)
        self._rules: dict[str, TriageRule] = {}
        self._cases_by_key: dict[str, TriageCase] = {}
        self._last_spawn_mono: dict[str, float] = {}
        self._rule_window: dict[str, deque[float]] = {}

    def register_rule(self, rule: TriageRule) -> None:
        self._rules[rule.name] = rule

    def remove_rule(self, name: str) -> bool:
        return self._rules.pop(name, None) is not None

    def list_rules(self) -> list[TriageRule]:
        return list(self._rules.values())

    def list_cases(self) -> list[TriageCase]:
        return list(self._cases_by_key.values())

    def acknowledge_case(self, case_id: str) -> TriageCase | None:
        for case in self._cases_by_key.values():
            if case.case_id == case_id:
                case.status = "acknowledged"
                return case
        return None

    def ingest_event(
        self,
        *,
        server: str,
        event: str,
        payload: Mapping[str, Any],
        origin_case_id: str | None = None,
        origin_depth: int = 0,
    ) -> list[TriageDecision]:
        """Evaluate one event against declarative rules with loop, dedupe, and rate guards."""
        if origin_case_id or origin_depth >= 1:
            return [
                TriageDecision(
                    action="loop_blocked",
                    reason="Causality loop guard blocked event originating from an active triage case.",
                )
            ]

        now_mono = self._clock()
        now_iso = datetime.now(UTC).isoformat()
        decisions: list[TriageDecision] = []

        for rule in self._rules.values():
            if not rule.enabled or rule.server != server or rule.event != event:
                continue
            if not _declarative_match(rule.match, payload):
                continue

            case_key = _render_case_key(rule.case_key_template, server, event, payload)
            if not case_key:
                decisions.append(
                    TriageDecision(
                        action="ignored",
                        rule_name=rule.name,
                        reason="Rendered caseKey was empty.",
                    )
                )
                continue

            existing = self._cases_by_key.get(case_key)
            last_mono = self._last_spawn_mono.get(case_key)
            if (
                existing is not None
                and existing.status != "resolved"
                and last_mono is not None
                and (now_mono - last_mono) <= rule.cooldown_seconds
            ):
                existing.occurrences += 1
                existing.last_seen_at = now_iso
                existing.last_payload = dict(payload)
                decisions.append(
                    TriageDecision(
                        action="deduplicated",
                        rule_name=rule.name,
                        case_key=case_key,
                        case_id=existing.case_id,
                        reason=f"Deduplicated within cooldown ({existing.occurrences} occurrences).",
                    )
                )
                continue

            bucket = self._rule_window.setdefault(rule.name, deque())
            cutoff = now_mono - 60.0
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= rule.max_per_minute:
                decisions.append(
                    TriageDecision(
                        action="rate_limited",
                        rule_name=rule.name,
                        case_key=case_key,
                        reason=f"Rule {rule.name!r} reached maxPerMinute={rule.max_per_minute}.",
                    )
                )
                continue

            bucket.append(now_mono)
            case = TriageCase(
                case_id=f"case_{uuid4().hex[:10]}",
                case_key=case_key,
                rule_name=rule.name,
                server=server,
                event=event,
                module_id=rule.module_id,
                status="open",
                occurrences=1,
                first_seen_at=now_iso,
                last_seen_at=now_iso,
                last_payload=dict(payload),
            )
            if len(self._cases_by_key) >= self._max_cases:
                oldest_key = next(iter(self._cases_by_key))
                self._cases_by_key.pop(oldest_key, None)
                self._last_spawn_mono.pop(oldest_key, None)
            self._cases_by_key[case_key] = case
            self._last_spawn_mono[case_key] = now_mono
            if self._on_case_spawned is not None:
                self._on_case_spawned(case)
            decisions.append(
                TriageDecision(
                    action="spawned",
                    rule_name=rule.name,
                    case_key=case_key,
                    case_id=case.case_id,
                    reason="Spawned new triage case.",
                )
            )

        return decisions

    def clear(self) -> None:
        self._cases_by_key.clear()
        self._last_spawn_mono.clear()
        self._rule_window.clear()
