"""Versioned, content-free browser performance samples."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

Count = Annotated[StrictInt, Field(ge=0, le=1_000_000)]
Milliseconds = Annotated[StrictInt, Field(ge=0, le=86_400_000)]
Microseconds = Annotated[StrictInt, Field(ge=0, le=86_400_000_000)]


def canonical_run_id(value: str) -> str:
    normalized = str(UUID(value))
    if normalized != value.lower():
        raise ValueError("Expected a canonical UUID")
    return normalized


class RenderGroup(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    count: Count
    total_us: Microseconds
    max_us: Microseconds

    @model_validator(mode="after")
    def check_total(self) -> Self:
        if self.max_us > self.total_us:
            raise ValueError("Maximum exceeds total")
        return self


class ClientPerfSample(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    thread_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:-]{1,128}$")]
    run_id: str
    trace_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
    browser_span_id: Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")]
    # Allow historical samples and plausible future clocks without risking ns overflow.
    request_epoch_ms: Annotated[StrictInt, Field(ge=946_684_800_000, le=4_102_444_800_000)]
    duration_ms: Milliseconds
    event_count: Count
    sse_first_event_ms: Milliseconds | None = None
    first_token_paint_ms: Milliseconds | None = None
    jank_count: Count | None = None
    jank_max_ms: Milliseconds | None = None
    markdown: RenderGroup | None = None
    highlight: RenderGroup | None = None
    timeline: RenderGroup | None = None

    @field_validator("run_id")
    @classmethod
    def check_run_id(cls, value: str) -> str:
        if canonical_run_id(value) != value:
            raise ValueError("Expected a lowercase UUID")
        return value

    @field_validator("trace_id", "browser_span_id")
    @classmethod
    def check_trace_ids(cls, value: str) -> str:
        if not int(value, 16):
            raise ValueError("Expected a nonzero identifier")
        return value

    @model_validator(mode="after")
    def check_milestones(self) -> Self:
        if any(
            value is not None and value > self.duration_ms + 250
            for value in (self.sse_first_event_ms, self.first_token_paint_ms)
        ):
            raise ValueError("Milestone exceeds turn duration and grace period")
        return self

    def numeric_fields(self) -> dict[str, int]:
        fields = {"duration_ms": self.duration_ms, "event_count": self.event_count}
        for name in ("sse_first_event_ms", "first_token_paint_ms", "jank_count", "jank_max_ms"):
            if (value := getattr(self, name)) is not None:
                fields[name] = value
        for name in ("markdown", "highlight", "timeline"):
            if (group := getattr(self, name)) is not None:
                fields.update({f"{name}_{key}": value for key, value in group.model_dump().items()})
        return fields


class ClientPerfBatch(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    schema_version: Literal[1]
    samples: Annotated[list[ClientPerfSample], Field(min_length=1, max_length=8)]

    @field_validator("schema_version", mode="before")
    @classmethod
    def check_version(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("Expected an integer version")
        return value
