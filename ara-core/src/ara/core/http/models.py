"""Pydantic request bodies accepted by Ara's AG-UI HTTP server (`ara serve`)."""

from __future__ import annotations

from typing import Any, Literal

from ag_ui.core import InputContent, ResumeEntry
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from ara.client_perf import canonical_run_id


class CommandRequest(BaseModel):
    command: str
    thread_id: str | None = Field(default=None, alias="threadId")

    model_config = {"populate_by_name": True}


class A2UIActionRequest(BaseModel):
    """Canonical A2UI v1.0 renderer-to-agent `action` envelope for direct plugin dispatch."""

    version: Literal["1.0"] = "1.0"
    action: dict[str, Any]
    thread_id: str | None = Field(default=None, alias="threadId")

    model_config = {"populate_by_name": True}


class ModelSwitchRequest(BaseModel):
    model: str


class ReasoningEffortRequest(BaseModel):
    effort: str | None = None


class PermissionModeRequest(BaseModel):
    mode: Literal["auto", "full", "read-only"]


class AskUserAnswerRequest(BaseModel):
    answers: dict[str, list[str]] = Field(default_factory=dict)
    custom_answers: dict[str, str] = Field(default_factory=dict)
    cancelled: bool = False


class CreateSessionRequest(BaseModel):
    agent: str | None = None
    session_id: str | None = Field(default=None, alias="sessionId")
    title: str | None = None

    model_config = {"populate_by_name": True}


class ForkSessionRequest(BaseModel):
    session_id: str | None = None
    title: str | None = None
    turn_index: int | None = None


class SessionMetaPatchRequest(BaseModel):
    title: str | None = None
    pinned: bool | None = None
    archived: bool | None = None
    # Thread lifecycle. `snoozed_until: null` (sent explicitly) wakes a snoozed thread.
    settled: bool | None = None
    snoozed_until: AwareDatetime | None = None
    visited: bool = False
    unread: bool = False


class StartThreadRunRequest(BaseModel):
    agent: str | None = None
    run_id: str | None = Field(default=None, alias="runId")
    prompt: str | None = None
    content: list[InputContent] | None = None
    message_id: str | None = Field(default=None, alias="messageId")
    model: str | None = None
    reasoning_effort: str | None = Field(default=None, alias="reasoningEffort")
    permission_mode: Literal["auto", "full", "read-only"] | None = Field(
        default=None, alias="permissionMode"
    )
    queue_mode: Literal["steer", "followUp"] | None = Field(default=None, alias="queueMode")
    resume: list[ResumeEntry] | None = None
    a2ui_action: dict[str, Any] | None = Field(default=None, alias="a2uiAction")
    client_id: str | None = Field(default=None, alias="clientId", max_length=80)

    model_config = {"populate_by_name": True}

    @field_validator("run_id")
    @classmethod
    def validate_run_id(cls, value: str | None) -> str | None:
        return canonical_run_id(value) if value is not None else None


class QueueCreateRequest(BaseModel):
    text: str = ""
    kind: Literal["steer", "followUp"] = "followUp"
    attachments: list[str] = Field(default_factory=list)
    content: list[InputContent] | None = None


class QueuePatchRequest(BaseModel):
    text: str | None = None
    kind: Literal["steer", "followUp"] | None = None


class CompactThreadRequest(BaseModel):
    focus: str | None = None


class CreateWorktreeRequest(BaseModel):
    branch: str | None = None


class AddProjectRequest(BaseModel):
    path: str | None = None
    name: str | None = None
    mode: Literal["code", "chat"] = "code"
    agent: str = "ara"
    create_dir: bool = False
    git_init: bool = False


class PatchProjectRequest(BaseModel):
    model_config = {"extra": "forbid"}
    name: str | None = None
    agent: str | None = None
    color: str | None = None


class TogglePluginRequest(BaseModel):
    enabled: bool
    scope: Literal["user", "workspace"] = "user"


class ToggleMcpServerRequest(BaseModel):
    enabled: bool
    scope: Literal["user", "workspace"] | None = None


class TrustWorkspaceRequest(BaseModel):
    scope: Literal["workspace", "mcp"] = "workspace"


class SurfacePromoteRequest(BaseModel):
    expected_layout_rev: int | None = Field(default=None, alias="expectedLayoutRev")
    size: Literal["compact", "normal", "wide"] | None = None
    page_id: str | None = Field(default=None, alias="pageId")
    page_title: str | None = Field(default=None, alias="pageTitle")

    model_config = {"populate_by_name": True}


class SurfaceArrangeRequest(BaseModel):
    expected_layout_rev: int | None = Field(default=None, alias="expectedLayoutRev")
    order: list[str] | None = None
    sizes: dict[str, Literal["compact", "normal", "wide"]] | None = None
    page_id: str | None = Field(default=None, alias="pageId")
    move_tiles: dict[str, str] | None = Field(default=None, alias="moveTiles")

    model_config = {"populate_by_name": True}


class SurfaceRestoreRequest(BaseModel):
    undo_token: str = Field(alias="undoToken")

    model_config = {"populate_by_name": True}


class CreateCanvasPageRequest(BaseModel):
    title: str
    page_id: str | None = Field(default=None, alias="pageId")
    after_page_id: str | None = Field(default=None, alias="afterPageId")

    model_config = {"populate_by_name": True}


class RenameCanvasPageRequest(BaseModel):
    title: str

    model_config = {"populate_by_name": True}


class ReorderCanvasPagesRequest(BaseModel):
    page_order: list[str] = Field(alias="pageOrder")
    expected_layout_rev: int | None = Field(default=None, alias="expectedLayoutRev")

    model_config = {"populate_by_name": True}


class MoveTileToPageRequest(BaseModel):
    target_page_id: str = Field(alias="targetPageId")
    target_page_title: str | None = Field(default=None, alias="targetPageTitle")

    model_config = {"populate_by_name": True}


class ApplyCanvasTemplateRequest(BaseModel):
    name: str
    data: dict[str, Any] | None = None
    recipe_params: dict[str, Any] | None = Field(default=None, alias="recipeParams")
    mode: Literal["replace", "append", "new_page"] | None = None
    tile_ids: list[str] | None = Field(default=None, alias="tileIds")
    page_id: str | None = Field(default=None, alias="pageId")
    page_title: str | None = Field(default=None, alias="pageTitle")
    only_if_pristine: bool = Field(default=False, alias="onlyIfPristine")
    wait_for_hydration: bool = Field(default=False, alias="waitForHydration")

    model_config = {"populate_by_name": True}


class SaveCanvasTemplateRequest(BaseModel):
    name: str
    title: str | None = None
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    scope: Literal["workspace", "user"] = "workspace"
    tile_ids: list[str] | None = Field(default=None, alias="tileIds")
    page_id: str | None = Field(default=None, alias="pageId")
    include_data: bool = Field(default=True, alias="includeData")
    live_module: bool = Field(default=False, alias="liveModule")
    snapshot: bool = Field(default=False)
    default_mode: Literal["replace", "append", "new_page"] = Field(default="replace", alias="defaultMode")
    prompt_hint: str | None = Field(default=None, alias="promptHint")
    inputs_schema: dict[str, Any] | None = Field(default=None, alias="inputsSchema")
    overwrite: bool = False
    operator_reviewed: bool = Field(default=False, alias="operatorReviewed", strict=True)

    model_config = {"populate_by_name": True}

    @model_validator(mode="after")
    def check_export_kind(self) -> SaveCanvasTemplateRequest:
        if self.live_module and self.snapshot:
            raise ValueError("A live module cannot also be a frozen snapshot.")
        return self


class RunRecipeRequest(BaseModel):
    params: dict[str, Any] | None = None

    model_config = {"populate_by_name": True}


class SurfaceActionRequest(BaseModel):
    instance_id: str | None = Field(default=None, alias="instanceId")
    surface_id: str | None = Field(default=None, alias="surfaceId")
    action_id: str | None = Field(default=None, alias="actionId")
    source_component_id: str | None = Field(default=None, alias="sourceComponentId")
    label: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)
    data_model: dict[str, Any] | None = Field(default=None, alias="dataModel")
    action: dict[str, Any] | None = None
    confirmed: bool = False
    confirmation_token: str | None = Field(default=None, alias="confirmationToken")
    view_id: str = Field(default="", alias="viewId")
    plan_digest: str | None = Field(default=None, alias="planDigest")
    start_run: bool = Field(default=True, alias="startRun")
    model: str | None = None
    reasoning_effort: str | None = Field(default=None, alias="reasoningEffort")
    permission_mode: Literal["auto", "full", "read-only"] | None = Field(default=None, alias="permissionMode")

    model_config = {"populate_by_name": True}


class CanvasPresenceRequest(BaseModel):
    """Fire-and-forget viewport presence update sent by Web/TUI clients."""

    model_config = ConfigDict(populate_by_name=True)

    active_page_id: str | None = Field(default=None, alias="activePageId")
    focused_instance_id: str | None = Field(default=None, alias="focusedInstanceId")
    client_id: str | None = Field(default=None, alias="clientId")
    client_kind: Literal["web", "app", "tui", "other"] = Field(default="web", alias="clientKind")
    leaving: bool = False


class SurfaceDataPatchRequest(BaseModel):
    """Path-level JSON-pointer leaf patch `{ "/path": value }` + explicit deletes for user draft edits."""

    model_config = ConfigDict(populate_by_name=True)

    patch: dict[str, Any] = Field(default_factory=dict)
    deletes: list[str] = Field(default_factory=list)
    client_mutation_id: str | None = Field(default=None, alias="clientMutationId")


class MountModuleRequest(BaseModel):
    """Mount a saved Live Module or template into a persistent `owner_kind="module"` scope."""

    model_config = ConfigDict(populate_by_name=True)

    template_name: str = Field(alias="templateName")
    data: dict[str, Any] | None = None
    recipe_params: dict[str, Any] | None = Field(default=None, alias="recipeParams")
    wait_for_hydration: bool = Field(default=False, alias="waitForHydration")


class PageStatePatchRequest(BaseModel):
    """Per-window `PageState` patch keyed by `(scope_id, view_id)`."""

    model_config = ConfigDict(populate_by_name=True)

    patch: dict[str, Any] = Field(default_factory=dict)
    deletes: list[str] = Field(default_factory=list)
    writer: Literal["user", "model"] = "user"


class AutonomyModeRequest(BaseModel):
    """Update runtime MCP autonomy mode (`observe` or `assist`)."""

    model_config = ConfigDict(populate_by_name=True)

    mode: Literal["observe", "assist"]
