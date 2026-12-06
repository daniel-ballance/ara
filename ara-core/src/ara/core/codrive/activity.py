"""Ephemeral activity events for Canvas MCP calls."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

class CanvasActivityEvent(BaseModel):
    """Ephemeral live activity broadcast (`CUSTOM("ara.canvas.activity", ...)`) for co-driving."""

    model_config = ConfigDict(populate_by_name=True)

    call_id: str = Field(alias="callId")
    thread_id: str = Field(alias="threadId")
    instance_id: str = Field(alias="instanceId")
    surface_id: str = Field(alias="surfaceId")
    page_id: str = Field(alias="pageId")
    action_id: str = Field(alias="actionId")
    component_id: str | None = Field(default=None, alias="componentId")
    actor: Literal["model", "user"] = "model"
    tool: str
    phase: Literal["running", "completed", "failed", "cancelled"]
    args_preview: dict[str, Any] = Field(default_factory=dict, alias="argsPreview")
    summary: str | None = None
    duration_ms: int | None = Field(default=None, alias="durationMs")

    def to_wire_value(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


