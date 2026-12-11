"""HTTP endpoints for Canvas projections, actions, drafts, and viewport leases."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import quote


def utc_iso_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class CanvasHttpRoutes:
    """The Canvas portion of the HTTP transport."""

    if TYPE_CHECKING:
        _thread_id: str
        _remote_surfaces: dict[str, Any] | None

        async def _get_json(self, path: str, *, raise_for_status: bool = False) -> Any: ...
        async def _request_json(
            self, method: str, path: str, *, payload: dict[str, Any] | None = None,
            error_label: str = "Remote request", ok_statuses: tuple[int, ...] = (200,),
            trace: bool = True,
        ) -> Any: ...

    async def get_surfaces(self) -> dict[str, Any] | None:
        if self._remote_surfaces is not None:
            cached, self._remote_surfaces = self._remote_surfaces, None
            return cached
        data = await self._get_json(f"threads/{quote(self._thread_id, safe='')}/surfaces")
        return data if isinstance(data, dict) else None

    async def promote_surface(self, instance_id: str) -> dict[str, Any] | None:
        tid, iid = quote(self._thread_id, safe=""), quote(instance_id, safe="")
        data = await self._request_json(
            "POST", f"threads/{tid}/surfaces/{iid}/promote", payload={}, error_label="Promote", trace=False
        )
        return data.get("commit") if isinstance(data, dict) else None

    async def arrange_canvas(
        self, order: list[str], *, page_id: str | None = None, expected_layout_rev: int | None = None,
    ) -> dict[str, Any] | None:
        tid = quote(self._thread_id, safe="")
        data = await self._request_json(
            "POST", f"threads/{tid}/surfaces/arrange", payload={
                "order": order, "pageId": page_id, "expectedLayoutRev": expected_layout_rev,
            }, error_label="Arrange", trace=False
        )
        return data.get("commit") if isinstance(data, dict) else None

    async def dismiss_surface(self, instance_id: str) -> dict[str, Any] | None:
        tid, iid = quote(self._thread_id, safe=""), quote(instance_id, safe="")
        data = await self._request_json(
            "DELETE", f"threads/{tid}/surfaces/{iid}", error_label="Dismiss", trace=False
        )
        return data.get("commit") if isinstance(data, dict) else None

    async def trigger_surface_action(
        self, instance_id: str, surface_id: str, action_id: str, *, label: str = "",
        payload: dict[str, Any] | None = None, data_model: dict[str, Any] | None = None,
        source_component_id: str = "root", timestamp: str | None = None, user_message: str | None = None,
        confirmed: bool = False, confirmation_token: str | None = None,
        plan_digest: str | None = None,
    ) -> dict[str, Any]:
        action_obj: dict[str, Any] = {
            "name": action_id, "surfaceId": surface_id, "sourceComponentId": source_component_id,
            "timestamp": timestamp or utc_iso_now(), "context": dict(payload or {}),
            **({"userMessage": user_message} if user_message else {}),
        }
        req_payload: dict[str, Any] = {
            "instanceId": instance_id, "surfaceId": surface_id, "action": action_obj,
            "actionId": action_id, "label": label or user_message or action_id,
            "payload": payload or {}, "startRun": False, "confirmed": confirmed,
            **({"planDigest": plan_digest} if plan_digest is not None else {}),
            **({"confirmationToken": confirmation_token} if confirmation_token is not None else {}),
            **({"dataModel": data_model} if data_model is not None else {}),
        }
        return await self._request_json(
            "POST", f"threads/{quote(self._thread_id, safe='')}/surface-action",
            payload=req_payload, error_label="Surface action", ok_statuses=(200, 400, 404, 409, 422, 500), trace=False,
        )

    async def patch_surface_data(
        self, instance_id: str, *, patch: dict[str, Any], deletes: Sequence[str] = (),
        client_mutation_id: str | None = None,
    ) -> dict[str, Any]:
        tid, iid = quote(self._thread_id, safe=""), quote(instance_id, safe="")
        return await self._request_json(
            "PATCH", f"threads/{tid}/surfaces/{iid}/data",
            payload={"patch": patch, "deletes": list(deletes), "clientMutationId": client_mutation_id},
            error_label="Canvas draft",
        )

    async def report_canvas_presence(
        self, *, active_page_id: str | None, focused_instance_id: str | None,
        client_id: str, client_kind: str = "tui", leaving: bool = False, thread_id: str | None = None,
    ) -> dict[str, Any]:
        tid = quote(thread_id or self._thread_id, safe="")
        return await self._request_json(
            "POST", f"threads/{tid}/canvas/presence",
            payload={
                "activePageId": active_page_id, "focusedInstanceId": focused_instance_id,
                "clientId": client_id, "clientKind": client_kind, "leaving": leaving,
            },
            error_label="Canvas presence", trace=False,
        )

    async def apply_canvas_template(
        self, name: str, *, only_if_pristine: bool = False,
    ) -> dict[str, Any] | None:
        tid = quote(self._thread_id, safe="")
        data = await self._request_json(
            "POST", f"threads/{tid}/canvas/templates/apply",
            payload={"name": name, "onlyIfPristine": only_if_pristine},
            error_label="Canvas template", trace=False,
        )
        return data.get("commit") if isinstance(data, dict) else None
