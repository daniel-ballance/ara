"""Surface action verification and dispatch for extension-owned and model-authored surfaces."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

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
        rec_handler_code: str | None = None
        rec_data_model: dict[str, Any] = {}
        has_tool_binding = False
        async with rt._canvas.surface_lock(thread_id):
            state = rt.get_surface_state(thread_id)
            rec = state.get_active(surface_ref)
            if rec is None:
                raise LookupError(f"Surface {surface_ref!r} is no longer active.")
            if rec.owner_kind != "model":
                raise ValueError("Model surface action cannot target an extension-owned surface.")
            if surface_id is not None and surface_id != rec.surface_id:
                raise ValueError("Surface ID does not match the active surface.")
            if isinstance(rec.payload, A2UIPayload):
                component_id = source_component_id.split(":", 1)[0]
                if extract_button_actions(rec.payload.components).get(component_id) != action_id:
                    raise ValueError("Surface action does not match a rendered button.")
                rec_handler_code = rec.payload.handler_code
                rec_data_model = dict(rec.payload.data_model)
                has_tool_binding = action_id in rec.payload.tool_bindings
            rec_instance_id = rec.instance_id
            rec_surface_id = rec.surface_id
            rec_title = rec.payload.title or rec.surface_id
            rec_placement = rec.placement

        effective_label = label or action_id
        if has_tool_binding:
            return await rt._canvas_bindings.execute_human_binding(
                thread_id=thread_id,
                instance_id=rec_instance_id,
                action_id=action_id,
                source_component_id=source_component_id,
                label=effective_label,
                event_context=payload,
                client_data_model=data_model,
                confirmed=confirmed,
            )
        handler_prompt: str | None = None
        handler_message: str | None = None
        inline_data_model: dict[str, Any] | None = None
        handler_mutated = False

        if rec_handler_code:
            from ara.core.surface_runtime import SurfaceHandlerError

            handler_state = data_model if isinstance(data_model, dict) else rec_data_model
            try:
                outcome = await rt._surface_handler_runner.execute(
                    rec_handler_code,
                    action=action_id,
                    state=handler_state,
                    context=dict(payload or {}),
                )
            except SurfaceHandlerError as exc:
                async with rt._canvas.surface_lock(thread_id):
                    cur_state = rt.get_surface_state(thread_id)
                    next_state, commit = cur_state.record_interaction(
                        instance_id=rec_instance_id,
                        action_id=action_id,
                        label=effective_label,
                        status="failed",
                    )
                    if commit is not None and next_state is not cur_state:
                        await rt._commit_surface_state(thread_id, next_state, commit, via_active_stream=False)
                raise ValueError(str(exc)) from exc

            if outcome.handled:
                handler_message = outcome.message
                if outcome.has_state_mutation:
                    if rec_placement == "canvas":
                        async with rt._canvas.surface_lock(thread_id):
                            cur_state = rt.get_surface_state(thread_id)
                            active_rec = cur_state.get_active(rec_instance_id)
                            if active_rec is None or active_rec.placement != "canvas":
                                raise LookupError(f"Surface {rec_instance_id!r} is no longer on Canvas.")
                            try:
                                next_state, commit, _ = cur_state.update_surface(
                                    surface_ref=rec_instance_id,
                                    actor="user",
                                    components=outcome.components,
                                    remove_component_ids=outcome.remove_component_ids,
                                    data_model=outcome.data_model,
                                    title=outcome.title,
                                )
                            except CanvasError as exc:
                                raise ValueError(exc.message) from exc
                            await rt._commit_surface_state(thread_id, next_state, commit, via_active_stream=False)
                            handler_mutated = True
                    elif outcome.data_model is not None:
                        # Preserve strict server-side inline immutability; return local update to client.
                        inline_data_model = outcome.data_model

                if outcome.prompt is None:
                    if not handler_mutated:
                        async with rt._canvas.surface_lock(thread_id):
                            cur_state = rt.get_surface_state(thread_id)
                            next_state, commit = cur_state.record_interaction(
                                instance_id=rec_instance_id,
                                action_id=action_id,
                                label=effective_label,
                                status="completed",
                            )
                            if commit is not None and next_state is not cur_state:
                                await rt._commit_surface_state(thread_id, next_state, commit, via_active_stream=False)
                    code_result: dict[str, Any] = {
                        "ok": True,
                        "mode": "code",
                        "instanceId": rec_instance_id,
                    }
                    if handler_message:
                        code_result["message"] = handler_message
                    if inline_data_model is not None:
                        code_result["dataModel"] = inline_data_model
                    return code_result

                handler_prompt = outcome.prompt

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
            handler_mutated=handler_mutated,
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

        async with rt._canvas.surface_lock(thread_id):
            state = rt.get_surface_state(thread_id)
            next_state, commit = state.record_interaction(
                instance_id=rec_instance_id,
                action_id=action_id,
                label=effective_label,
                status="queued" if currently_running else "sent",
            )
            if commit is not None:
                if next_state is not state:
                    await rt._commit_surface_state(thread_id, next_state, commit, via_active_stream=False)

        return result
