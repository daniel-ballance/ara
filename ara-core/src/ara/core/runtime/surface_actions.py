"""Surface action verification and dispatch for extension-owned and model-authored surfaces."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any, Literal

from ag_ui.core import BaseEvent
from pydantic_ai_harness.permissions import PermissionMode
from pydantic_core import to_json

from ara.core.a2ui import ActionEvent, extract_button_actions
from ara.core.canvas import A2UIPayload, CanvasError, SurfaceRecord
from ara.core.plugins import LoadedExtension, PluginGeneration
from ara.core.protocol import encode_surface_action_prompt

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


class SurfaceActions:
    """Verifies and dispatches A2UI surface actions."""

    def __init__(self, rt: AraRuntime) -> None:
        self._rt = rt

    def verify_action(
        self,
        surface_ref: str,
        action_name: str,
        *,
        source_component_id: str | None = None,
        thread_id: str | None = None,
    ) -> tuple[PluginGeneration, LoadedExtension, Any, SurfaceRecord, str]:
        """Validate thread/instance/generation/component ownership for an extension A2UI action."""
        rt = self._rt
        if rt._closed:
            raise LookupError("The runtime has closed.")
        target_tid = thread_id or rt._thread_id
        state = rt.get_surface_state(target_tid, create_cache=False)
        rec = state.get_active(surface_ref)
        if rec is None:
            if ":" not in surface_ref and not surface_ref.startswith("sf_"):
                raise ValueError("Direct A2UI actions require a plugin-owned '<plugin>:<local>' surfaceId.")
            raise LookupError(f"Surface {surface_ref!r} is stale or not found on this thread.")
        if rec.frozen:
            raise ValueError("Frozen snapshot tiles cannot execute surface actions.")
        if rec.owner_kind != "extension" or ":" not in rec.surface_id:
            raise ValueError("Direct A2UI actions require a plugin-owned '<plugin>:<local>' surfaceId.")
        if rec.stale or rec.extension_binding is None:
            raise LookupError(f"Surface {rec.surface_id!r} has expired; re-run its command to refresh.")
        plugin_name, _local_id = rec.surface_id.split(":", 1)
        binding = rec.extension_binding
        gen = rt.plugins.current
        if binding.runtime_id != rt._runtime_id:
            raise LookupError(f"Surface {rec.surface_id!r} is stale (issued by an older generation).")
        if not source_component_id or binding.button_actions.get(source_component_id) != action_name:
            raise LookupError(
                f"Action {action_name!r} from component {source_component_id!r} does not match "
                f"active surface {rec.surface_id!r}."
            )
        resolved = gen.resolve_action(plugin_name, action_name)
        if resolved is None:
            raise LookupError(f"Action {action_name!r} is not registered on extension {plugin_name!r}.")
        loaded, handler = resolved
        if loaded.instance_uid != binding.ext_instance_uid:
            raise LookupError(f"Surface {rec.surface_id!r} belongs to a reloaded extension instance.")
        if loaded.host is None or not loaded.started:
            raise LookupError(f"Extension {plugin_name!r} has no active host.")
        return gen, loaded, handler, rec, target_tid

    async def dispatch_action(
        self,
        surface_id: str,
        action_name: str,
        *,
        source_component_id: str = "root",
        timestamp: str | None = None,
        context: dict[str, Any] | None = None,
        user_message: str | None = None,
        thread_id: str | None = None,
    ) -> AsyncIterator[BaseEvent]:
        """Directly dispatch a canonical A2UI v1.0 action for a plugin-owned `plugin:local` surface (0 LLM tokens).

        Accepts either an immutable `instance_id` or an active logical `plugin:local` `surface_id`.
        """
        rt = self._rt
        await rt.start()
        target_tid = thread_id or rt._thread_id
        gen, loaded, handler, rec, target_tid = rt.verify_action(
            surface_id,
            action_name,
            source_component_id=source_component_id,
            thread_id=target_tid,
        )
        event_kwargs: dict[str, Any] = {
            "name": action_name,
            "surface_id": rec.surface_id,
            "source_component_id": source_component_id,
            "context": dict(context or {}),
            "user_message": user_message,
            "thread_id": target_tid,
        }
        if timestamp is not None:
            event_kwargs["timestamp"] = timestamp
        event = ActionEvent(**event_kwargs)

        errors: list[BaseException] = []
        async for ev in rt._commands.stream_handler_events(
            generation=gen,
            thread_id=target_tid,
            runner=lambda: handler(loaded.host, event),
            err_out=errors,
        ):
            yield ev

        # Record non-mutating interaction status on the surface (if still active).
        async with rt._canvas.surface_lock(target_tid):
            state = rt.get_surface_state(target_tid)
            next_state, commit = state.record_interaction(
                instance_id=rec.instance_id,
                action_id=action_name,
                label=(user_message or action_name),
                status="failed" if errors else "completed",
            )
            commit_ev = None
            if commit is not None:
                commit_ev = await rt._commit_surface_state(target_tid, next_state, commit, via_active_stream=False)
        if commit_ev is not None:
            yield commit_ev

    async def dispatch_model_surface_action(
        self,
        thread_id: str,
        surface_ref: str,
        action_id: str,
        *,
        label: str = "",
        payload: dict[str, Any] | None = None,
        data_model: dict[str, Any] | None = None,
        start_run: bool = True,
        source_component_id: str = "root",
        timestamp: str | None = None,
        surface_id: str | None = None,
        confirmed: bool = False,
        confirmation_token: str | None = None,
        view_id: str = "",
        plan_digest: str | None = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
        permission_mode: PermissionMode | None = None,
    ) -> dict[str, Any]:
        """Handle a user action on a model-authored inline or Canvas surface (idle or mid-run).

        Supports three execution modes:
        1. **Code only:** When the surface defines `handler_code` and `handle_action(...)` returns
           a dict without `prompt`, updates are committed directly with zero LLM tokens.
        2. **Code + prompt:** When `handle_action(...)` returns state/component updates AND a
           `prompt`, updates are committed first and then an agent turn/steer is launched with the
           computed prompt.
        3. **Prompt only:** When no `handler_code` is attached or `handle_action(...)` returns
           `None`, launches (or steers) an agent turn with the surface action payload.
        """
        rt = self._rt
        if not action_id or len(action_id) > 128 or len(source_component_id) > 128 or len(label) > 256:
            raise ValueError("Surface action ID, component ID, or label is too long or missing.")
        if len(to_json(payload)) > 16_384:
            raise ValueError("Surface action payload exceeds 16 KiB.")
        if data_model is not None and len(to_json(data_model)) > 65_536:
            raise ValueError("Surface action dataModel exceeds 64 KiB.")
        if confirmed or confirmation_token is not None:
            rec = rt.get_surface_state(thread_id).get_active(surface_ref)
            if rec is not None and rec.frozen:
                raise PermissionError("Frozen snapshot tiles cannot execute surface actions.")
            return await rt._canvas_bindings.execute_human_binding(
                thread_id=thread_id, instance_id=surface_ref, action_id=action_id,
                source_component_id=source_component_id, label=label or action_id,
                event_context=payload, client_data_model=data_model, surface_id=surface_id,
                confirmed=confirmed, confirmation_token=confirmation_token,
                view_id=view_id, plan_digest=plan_digest,
            )
        rec_handler_code: str | None = None
        rec_data_model: dict[str, Any] = {}
        has_tool_binding = False
        refresh_recipe_name: str | None = None
        async with rt._canvas.surface_lock(thread_id):
            state = rt.get_surface_state(thread_id)
            rec = state.get_active(surface_ref)
            if rec is None:
                raise LookupError(f"Surface {surface_ref!r} is no longer active.")
            if rec.frozen:
                raise PermissionError("Frozen snapshot tiles cannot execute surface actions.")
            if rec.owner_kind not in ("model", "module"):
                raise ValueError("Model/module surface action cannot target an extension-owned surface.")
            if surface_id is not None and surface_id != rec.surface_id:
                raise ValueError("Surface ID does not match the active surface.")
            if isinstance(rec.payload, A2UIPayload):
                component_id = source_component_id.split(":", 1)[0]
                if extract_button_actions(rec.payload.components).get(component_id) != action_id:
                    raise ValueError("Surface action does not match a rendered button.")
                rec_handler_code = rec.payload.handler_code
                rec_data_model = dict(rec.payload.data_model)
                has_tool_binding = action_id in rec.payload.tool_bindings
                rb = rec.payload.recipe_binding
                if rb is not None and rb.refresh_action == action_id:
                    refresh_recipe_name = rb.recipe
            rec_instance_id = rec.instance_id

        effective_label = label or action_id
        if refresh_recipe_name is not None:
            return await self._run_recipe_refresh(
                thread_id, rec_instance_id, action_id, effective_label, refresh_recipe_name, payload,
            )
        if has_tool_binding:
            return await rt._canvas_bindings.execute_human_binding(
                thread_id=thread_id,
                instance_id=rec_instance_id,
                action_id=action_id,
                source_component_id=source_component_id,
                label=effective_label,
                event_context=payload,
                client_data_model=data_model,
                view_id=view_id,
                plan_digest=plan_digest,
            )
        handler = await self._run_model_handler(
            thread_id, rec, action_id, effective_label, rec_handler_code,
            data_model if data_model is not None else rec_data_model, payload,
        )
        handler_prompt, handler_message, inline_data_model, handler_mutated = handler
        if handler_prompt is None and handler_mutated is not None:
            result: dict[str, Any] = {"ok": True, "mode": "code", "instanceId": rec_instance_id}
            if handler_message:
                result["message"] = handler_message
            if inline_data_model is not None:
                result["dataModel"] = inline_data_model
            return result

        return await self._send_model_action_prompt(
            thread_id, rec, action_id, effective_label, payload, source_component_id,
            timestamp, start_run, model, reasoning_effort, permission_mode, handler,
        )

    async def _run_recipe_refresh(
        self,
        thread_id: str,
        instance_id: str,
        action_id: str,
        label: str,
        recipe_name: str,
        payload: dict[str, Any] | None,
    ) -> dict[str, Any]:
        rt = self._rt
        res = await rt._recipes.run_recipe(
            thread_id,
            recipe_name,
            params=payload if payload else None,
            actor="user",
        )
        await self._record_model_interaction(
            thread_id, instance_id, action_id, label, "completed" if res.ok else "failed",
        )
        out: dict[str, Any] = {
            "ok": res.ok,
            "mode": "recipe",
            "instanceId": instance_id,
            "recipe": recipe_name,
            "asOf": res.as_of,
            "degraded": res.degraded,
        }
        if res.last_complete_as_of is not None:
            out["lastCompleteAsOf"] = res.last_complete_as_of
        if res.error:
            out["error"] = res.error
        return out

    async def _run_model_handler(
        self, thread_id: str, record: SurfaceRecord, action_id: str, label: str,
        code: str | None, data_model: dict[str, Any], payload: dict[str, Any] | None,
    ) -> tuple[str | None, str | None, dict[str, Any] | None, bool | None]:
        from ara.core.surface_runtime import SurfaceHandlerError

        if not code:
            return None, None, None, None
        rt = self._rt
        try:
            outcome = await rt._surface_handler_runner.execute(
                code, action=action_id, state=data_model, context=dict(payload or {}),
            )
        except SurfaceHandlerError as exc:
            await self._record_model_interaction(thread_id, record.instance_id, action_id, label, "failed")
            raise ValueError(str(exc)) from exc
        if not outcome.handled:
            return None, None, None, None

        inline_data = None
        mutated = False
        if outcome.has_state_mutation:
            if record.placement == "canvas":
                async with rt._canvas.surface_lock(thread_id):
                    state = rt.get_surface_state(thread_id)
                    active = state.get_active(record.instance_id)
                    if active is None or active.placement != "canvas":
                        raise LookupError(f"Surface {record.instance_id!r} is no longer on Canvas.")
                    try:
                        next_state, commit, _ = state.update_surface(
                            surface_ref=record.instance_id, actor="user",
                            expected_content_rev=record.content_rev,
                            components=outcome.components, remove_component_ids=outcome.remove_component_ids,
                            data_model=outcome.data_model, title=outcome.title,
                        )
                    except CanvasError as exc:
                        raise ValueError(exc.message) from exc
                    await rt._commit_surface_state(thread_id, next_state, commit, via_active_stream=False)
                    mutated = True
            else:
                inline_data = outcome.data_model
        if outcome.prompt is None and not mutated:
            await self._record_model_interaction(thread_id, record.instance_id, action_id, label, "completed")
        return outcome.prompt, outcome.message, inline_data, mutated

    async def _record_model_interaction(
        self, thread_id: str, instance_id: str, action_id: str, label: str,
        status: Literal["completed", "failed", "queued", "sent"],
    ) -> None:
        rt = self._rt
        async with rt._canvas.surface_lock(thread_id):
            state = rt.get_surface_state(thread_id)
            next_state, commit = state.record_interaction(
                instance_id=instance_id, action_id=action_id, label=label, status=status,
            )
            if commit is not None and next_state is not state:
                await rt._commit_surface_state(thread_id, next_state, commit, via_active_stream=False)

    async def _send_model_action_prompt(
        self, thread_id: str, record: SurfaceRecord, action_id: str, effective_label: str,
        payload: dict[str, Any] | None, source_component_id: str, timestamp: str | None,
        start_run: bool, model: str | None, reasoning_effort: str | None,
        permission_mode: PermissionMode | None,
        handler: tuple[str | None, str | None, dict[str, Any] | None, bool | None],
    ) -> dict[str, Any]:
        rt = self._rt
        handler_prompt, handler_message, inline_data_model, handler_mutated = handler
        rec_instance_id = record.instance_id
        rec_surface_id = record.surface_id
        rec_title = record.payload.title or record.surface_id
        rec_placement = record.placement
        currently_running = rt._runs.is_thread_running(thread_id) or (
            thread_id in rt._detached_run_tasks
            and not rt._detached_run_tasks[thread_id].done()
        )
        metadata = {
            "title": rec_title,
            "label": effective_label,
            "actionId": action_id,
            "surfaceId": rec_surface_id,
            "instanceId": rec_instance_id,
            "sourceComponentId": source_component_id,
            "timestamp": timestamp,
            "mode": "steer" if currently_running else "turn",
            **({"codeHandled": True} if handler_prompt is not None else {}),
        }
        prompt_text = encode_surface_action_prompt(
            metadata,
            details={**metadata, "placement": rec_placement, "payload": payload},
            handler_prompt=handler_prompt,
            handler_mutated=bool(handler_mutated),
        )

        result: dict[str, Any]
        if start_run:
            started = rt.start_thread_run(
                thread_id, prompt=prompt_text, queue_mode="steer",
                model=model, reasoning_effort=reasoning_effort, permission_mode=permission_mode,
            )
            if started.get("queued"):
                mode = "code+prompt" if handler_prompt is not None else "steer"
                entry = started.get("entry") or {}
                result = {
                    "ok": True,
                    "mode": mode,
                    "entryId": entry.get("id"),
                    "instanceId": rec_instance_id,
                }
            else:
                mode = "code+prompt" if handler_prompt is not None else "turn"
                result = {
                    "ok": True,
                    "mode": mode,
                    "runId": started.get("runId"),
                    "instanceId": rec_instance_id,
                }
        else:
            if currently_running:
                queued = rt.enqueue_prompt(thread_id, prompt_text, kind="steer")
                mode = "code+prompt" if handler_prompt is not None else "steer"
                result = {
                    "ok": True,
                    "mode": mode,
                    "entryId": queued.id,
                    "instanceId": rec_instance_id,
                }
            else:
                mode = "code+prompt" if handler_prompt is not None else "turn"
                result = {
                    "ok": True,
                    "mode": mode,
                    "prompt": prompt_text,
                    "instanceId": rec_instance_id,
                }

        if handler_message:
            result["message"] = handler_message
        if inline_data_model is not None:
            result["dataModel"] = inline_data_model

        await self._record_model_interaction(
            thread_id, rec_instance_id, action_id, effective_label,
            "queued" if currently_running else "sent",
        )
        return result
