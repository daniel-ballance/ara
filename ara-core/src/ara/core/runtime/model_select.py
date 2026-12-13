"""Model discovery and per-runtime model / reasoning-effort / permission-mode settings."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import anyio
from ag_ui.core import CustomEvent
from pydantic_ai.agent import AgentModelSettings
from pydantic_ai.models import Model, infer_model, infer_model_profile
from pydantic_ai.settings import ModelSettings, ThinkingLevel
from pydantic_ai_harness.permissions import PermissionMode, Permissions

from ara.core.protocol import RUNTIME_SETTINGS_EVENT_NAME
from ara.core.runtime.types import ModelChoice, normalize_reasoning_effort
from ara.providers import (
    PROVIDER_SETTINGS_FAMILY,
    discover_provider_models,
    format_model_display_name,
    is_ara_model,
    lookup_context_window,
    parse_provider_model,
    resolve_model,
    signed_in_providers,
)

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


_API_KEY_MODEL_SUGGESTIONS: tuple[tuple[str, str], ...] = (
    ("anthropic:claude-opus-5-5", "anthropic"),
    ("anthropic:claude-sonnet-5-5", "anthropic"),
    ("openai:gpt-6.3-astra", "openai"),
    ("openai:gpt-6.2-sol", "openai"),
    ("openai:gpt-6.2-astra", "openai"),
    ("google:gemini-4-neon", "google"),
)


async def discover_available_models(
    *,
    active_model: str | None = None,
    include_api_suggestions: bool = True,
) -> list[ModelChoice]:
    """Discover selectable models across signed-in subscription providers (+ API-key defaults)."""
    choices: list[ModelChoice] = []
    seen: set[str] = set()

    def _add(ref: str, provider: str, source: str) -> None:
        if not ref or ref in seen:
            return
        seen.add(ref)
        choices.append(
            ModelChoice(
                model_ref=ref,
                provider=provider,
                source=source,
                context_window=_resolve_context_window(None, ref),
            )
        )

    if active_model and ":" in active_model and not active_model.startswith("remote:"):
        prov = active_model.partition(":")[0].partition("@")[0]
        _add(active_model, prov, "active")

    # `signed_in_providers()` may probe local CLI auth (`claude auth status`),
    # so keep subprocess/keyring checks off the asyncio event loop.
    for prefix in await anyio.to_thread.run_sync(signed_in_providers):
        try:
            refs = await discover_provider_models(prefix)
        except Exception:
            refs = []
        for ref in refs:
            _add(ref, prefix, "subscription")

    if include_api_suggestions:
        for ref, prov in _API_KEY_MODEL_SUGGESTIONS:
            _add(ref, prov, "api-key")

    # Populate pretty display names after provider discovery so any
    # provider-supplied catalog labels apply to the active model too.
    for choice in choices:
        choice.display_name = format_model_display_name(choice.model_ref)

    return choices


def _resolve_context_window(model: Model | None, model_ref: str) -> int | None:
    if model is not None:
        ctx = getattr(model.profile, "context_window", None)
        if isinstance(ctx, int) and ctx > 0:
            return ctx
    parsed = parse_provider_model(model_ref)
    if parsed is not None:
        provider, _, name = parsed
        canonical = PROVIDER_SETTINGS_FAMILY.get(provider, provider)
        found = lookup_context_window(canonical, name)
        if found:
            return found
    try:
        profile = infer_model_profile(model_ref)
        ctx = getattr(profile, "context_window", None)
        if isinstance(ctx, int) and ctx > 0:
            return ctx
    except Exception:
        pass
    return None


class ModelSelector:
    """Active model, reasoning effort, and permission mode (plus per-run overrides)."""

    def __init__(self, rt: AraRuntime) -> None:
        self._rt = rt

    def detect_default_reasoning_effort(self) -> str | None:
        rt = self._rt
        settings = getattr(rt._agent, "model_settings", None)
        if not isinstance(settings, dict):
            return None
        raw = settings.get("thinking")
        if raw is False:
            return "none"
        if isinstance(raw, str):
            try:
                return normalize_reasoning_effort(raw)
            except ValueError:
                return None
        return None

    def set_reasoning_effort(self, effort: str | bool | None) -> str | None:
        """Override reasoning/thinking effort for subsequent turns (`None` resets to default)."""
        rt = self._rt
        new_effort = normalize_reasoning_effort(effort)
        if new_effort != rt._reasoning_effort:
            rt._reasoning_effort = new_effort
            self.broadcast_runtime_settings()
        return rt._reasoning_effort

    def build_run_model_settings(
        self, reasoning_effort: str | None = None, *, use_default: bool = True
    ) -> AgentModelSettings[Any] | None:
        rt = self._rt
        eff = rt._reasoning_effort if (reasoning_effort is None and use_default) else reasoning_effort
        if eff is None:
            return None
        if eff == "adaptive":
            from pydantic_ai_harness import AdaptiveReasoning

            # Resolve on each request. Never send "adaptive" as a provider thinking level.
            return AdaptiveReasoning(deliberate="high", routine="low").get_model_settings()
        thinking: ThinkingLevel = (
            False
            if eff == "none"
            else cast(ThinkingLevel, eff)
        )
        return ModelSettings(thinking=thinking)

    def set_permission_mode(self, mode: PermissionMode) -> None:
        rt = self._rt
        changed = rt._permission_mode != mode
        rt._permission_mode = mode
        if rt._enable_permissions:
            rt._permissions_cap = Permissions(mode=mode)
        if changed:
            self.broadcast_runtime_settings()

    def broadcast_runtime_settings(self) -> None:
        rt = self._rt
        rt.broadcast_event(CustomEvent(
            name=RUNTIME_SETTINGS_EVENT_NAME,
            value={"reasoningEffort": rt.reasoning_effort, "permissionMode": rt.permission_mode},
        ))

    def init_model(self, model: str | Model | None) -> None:
        rt = self._rt
        if model is None:
            agent_model = rt._agent.model
            if isinstance(agent_model, Model):
                rt._model_label = f"{agent_model.system}:{agent_model.model_name}"
                rt._context_window = _resolve_context_window(agent_model, rt._model_label)
            elif isinstance(agent_model, str):
                rt._model_label = agent_model
                rt._context_window = _resolve_context_window(None, agent_model)
            return

        if isinstance(model, str):
            rt.set_model(model)
        else:
            rt._model_override = model
            rt._model_label = f"{model.system}:{model.model_name}"
            rt._context_window = _resolve_context_window(model, rt._model_label)

    def set_model(self, model_ref: str) -> str:
        """Resolve and activate a new `<provider:model>` for subsequent turns."""
        rt = self._rt
        resolved = resolve_model(model_ref) if is_ara_model(model_ref) else infer_model(model_ref)
        rt._model_override = resolved
        rt._model_label = model_ref
        rt._context_window = _resolve_context_window(resolved, model_ref)
        return rt._model_label

    def resolve_run_model(self, model_ref: str | None) -> tuple[Model | None, str]:
        rt = self._rt
        if not model_ref or model_ref == rt._model_label:
            return rt._model_override, rt._model_label
        cached = rt._model_cache.get(model_ref)
        if cached is None:
            cached = resolve_model(model_ref) if is_ara_model(model_ref) else infer_model(model_ref)
            rt._model_cache[model_ref] = cached
        return cached, model_ref

    async def discover_models(self) -> list[ModelChoice]:
        """Discover selectable models for `/model` pickers and `GET /models`."""
        rt = self._rt
        return await discover_available_models(active_model=rt._model_label)

    async def aclose(self) -> None:
        """Close stateful subprocess-backed models (e.g. `claude:`, `google-ai:`) before loop shutdown."""
        rt = self._rt
        candidates: list[Any] = [
            rt._model_override,
            getattr(rt._agent, "model", None),
            *rt._model_cache.values(),
            *(profile.agent.model for profile in rt._profile_cache.values()),
        ]
        seen_ids: set[int] = set()
        for candidate in candidates:
            if candidate is None or id(candidate) in seen_ids:
                continue
            seen_ids.add(id(candidate))
            aexit = getattr(candidate, "__aexit__", None)
            if callable(aexit):
                try:
                    await aexit(None, None, None)
                except Exception:
                    pass
