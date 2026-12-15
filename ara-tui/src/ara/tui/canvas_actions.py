"""Managed Canvas actions and one-shot MCP confirmations."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from textual.widget import Widget

from ara.tui.widgets.a2ui.surface import A2UIActionTriggered
from ara.tui.widgets.canvas_confirm import CanvasConfirmCard
from ara.tui.widgets.composer import Composer

if TYPE_CHECKING:
    from ara.tui.canvas_controller import CanvasController


@dataclass(frozen=True)
class ManagedAction:
    thread_id: str
    instance_id: str
    surface_id: str
    name: str
    component_id: str
    label: str
    timestamp: str
    user_message: str | None


@dataclass(frozen=True)
class PendingConfirmation:
    action: ManagedAction
    card: CanvasConfirmCard
    token: str
    previous_focus: Widget | None
    plan_digest: str | None


class CanvasActions:
    def __init__(self, canvas: CanvasController) -> None:
        self._canvas = canvas
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self.confirmation: PendingConfirmation | None = None

    def draft_paused(self, instance_id: str) -> bool:
        return instance_id in self._tasks or (
            self.confirmation is not None and self.confirmation.action.instance_id == instance_id
        )

    async def start(self, message: A2UIActionTriggered, instance_id: str) -> None:
        app = self._canvas.app
        if instance_id in self._tasks:
            return
        if app._active_interrupt_card is not None or app._turns.inline_shell_running:
            await self._canvas.notice("Finish the pending interaction before running this action.", level="warning")
            return
        action = ManagedAction(
            app.transport.thread_id, instance_id, message.surface_id, message.name, message.source_component_id,
            message.user_message or message.name, message.timestamp, message.user_message,
        )
        self._spawn(action, message=message)

    def _spawn(
        self, action: ManagedAction, *, message: A2UIActionTriggered | None = None, token: str | None = None,
        plan_digest: str | None = None,
    ) -> None:
        app = self._canvas.app

        async def execute() -> None:
            try:
                if message is not None and not await self._canvas.drafts.flush(action.instance_id):
                    return
                if action.thread_id != app.transport.thread_id or app._unmounting:
                    return
                data_model = None
                if message is not None and self._canvas.surface_data(action.instance_id) is None:
                    data_model = message.data_model
                result = await app.transport.trigger_surface_action(
                    action.instance_id, action.surface_id, action.name,
                    label=action.label, source_component_id=action.component_id,
                    timestamp=action.timestamp, user_message=action.user_message,
                    payload=message.context if message else None,
                    data_model=data_model,
                    confirmed=token is not None, confirmation_token=token, plan_digest=plan_digest,
                )
                if action.thread_id == app.transport.thread_id:
                    await self._handle_result(action, result, already_confirmed=token is not None)
            except Exception as exc:
                if action.thread_id == app.transport.thread_id:
                    await self._canvas.notice(f"Surface action failed: {exc}")
            finally:
                if self._tasks.get(action.instance_id) is asyncio.current_task():
                    del self._tasks[action.instance_id]
                if action.thread_id == app.transport.thread_id and not app._unmounting:
                    if not self.draft_paused(action.instance_id):
                        self._canvas.drafts.schedule(action.instance_id)
                    if token is not None:
                        await app._drain_queue_if_ready()

        self._tasks[action.instance_id] = asyncio.create_task(execute(), name="ara-tui-canvas-action")

    async def _handle_result(
        self, action: ManagedAction, result: dict[str, Any] | None, *, already_confirmed: bool,
    ) -> None:
        app = self._canvas.app
        if not isinstance(result, dict):
            await self._canvas.notice("The surface action returned no result.")
            return
        if result.get("code") == "confirmation_required":
            details = result.get("confirmation")
            token = details.get("confirmationToken") if isinstance(details, dict) else None
            if already_confirmed or not self._is_live(action):
                await self._canvas.notice("This tool confirmation is no longer valid. Select the action again.")
            elif not isinstance(details, dict) or not isinstance(token, str) or not token:
                await self._canvas.notice("The server returned an incomplete tool confirmation.")
            elif app._active_interrupt_card is not None:
                await self._canvas.notice("Finish the pending interaction, then select the tool again.", level="warning")
            else:
                card = CanvasConfirmCard(details)
                digest = details.get("planDigest")
                self.confirmation = PendingConfirmation(
                    action, card, token, app.focused, digest if isinstance(digest, str) else None,
                )
                await app._mount_interrupt_card(card)
            return
        if result.get("ok") is False or result.get("detail"):
            detail = result.get("detail") or result.get("message") or result.get("code") or "Tool execution failed."
            await self._canvas.notice(f"Surface action failed: {detail}")
            return
        await self._canvas.apply_commit(result.get("commit"))
        if isinstance(model := result.get("dataModel"), dict):
            await app.show_inline_surface_result(action.instance_id, model)
        if isinstance(message := result.get("message"), str) and message.strip():
            await self._canvas.notice(message, level="info")
        elif result.get("entryId") or result.get("mode") == "steer":
            await self._canvas.notice("Canvas action queued for the agent.", level="info")
        if result.get("mode") in ("turn", "code+prompt") and isinstance(prompt := result.get("prompt"), str):
            if app._is_busy:
                await self._canvas.notice("Another operation is already running.", level="warning")
                return
            await app._dismiss_welcome()
            if not app._is_busy and action.thread_id == app.transport.thread_id:
                await app._turns.start_run(prompt=prompt)

    def _is_live(self, action: ManagedAction) -> bool:
        app = self._canvas.app
        record = app.state.surfaces_by_id.get(action.instance_id, {})
        return (
            action.thread_id == app.transport.thread_id and record.get("placement") in ("canvas", "inline")
            and record.get("surfaceId") == action.surface_id and not record.get("stale")
        )

    async def decide(self, message: CanvasConfirmCard.Decided) -> None:
        pending = self.confirmation
        if pending is None or message.card is not pending.card:
            return
        await self.dismiss()
        if message.approved:
            if self._is_live(pending.action):
                self._spawn(pending.action, token=pending.token, plan_digest=pending.plan_digest)
            else:
                await self._canvas.notice("This surface is no longer active.")
        else:
            self._canvas.drafts.schedule(pending.action.instance_id)
            await self._canvas.app._drain_queue_if_ready()

    def forget_card(self, card: Widget) -> None:
        if self.confirmation is not None and self.confirmation.card is card:
            self.confirmation = None

    async def dismiss(self, *, restore_previous: bool = True) -> None:
        pending, self.confirmation = self.confirmation, None
        app = self._canvas.app
        if pending is None or app._active_interrupt_card is not pending.card:
            return
        if app._unmounting:
            return
        await app._remove_active_card()
        previous = pending.previous_focus
        if (
            restore_previous and previous is not None and previous.is_mounted and previous.visible
            and all(node.display for node in previous.ancestors_with_self) and not previous.disabled
        ):
            previous.focus()
        else:
            app.query_one(Composer).editor.focus()

    async def reconcile(self) -> None:
        if self.confirmation is not None and not self._is_live(self.confirmation.action):
            await self.dismiss(restore_previous=False)
            await self._canvas.notice("Tool confirmation cancelled because the surface is no longer active.", level="warning")

    async def interrupt(self) -> bool:
        if not self._tasks:
            return False
        if self._canvas.app.transport.is_remote:
            if self._canvas.app._turns.run_active or self._canvas.app._turns.inline_shell_running:
                return False
            await self._canvas.notice("The Canvas action is still running on the server.", level="info")
        else:
            self._cancel_tasks()
            await self._canvas.notice("Canvas action cancelled.", level="warning")
        return True

    def _cancel_tasks(self) -> None:
        for task in self._tasks.values():
            if not task.cancelling():
                task.cancel()

    async def reset(self) -> None:
        self._cancel_tasks()
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        self._tasks.clear()
        await self.dismiss(restore_previous=False)
