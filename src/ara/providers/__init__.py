"""Registry for Ara's custom subscription providers (`x`, `claude`, `google-ai`).

Each provider lives in its own subpackage with optional dependencies defined in
`pyproject.toml` (`[project.optional-dependencies]`):
  - `x`:         SpaceXSI / xAI "The X Subscription" via OAuth (`uv sync --extra x`)
  - `claude`:    Anthropic Claude subscription via Claude Agent SDK + FastMCP (`uv sync --extra claude`)
  - `google-ai`: Google Antigravity via ACP + FastMCP (`uv sync --extra google-ai`)

Keeping distinct provider prefixes (`x:`, `claude:`, `google-ai:`) differentiates
subscription-backed access from metered API keys (`xai:`, `anthropic:`, `google:`)
and keeps telemetry / reporting metrics cleanly separated.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic_ai.exceptions import UserError

if TYPE_CHECKING:
    from pydantic_ai.models import Model
    from pydantic_ai.settings import ModelSettings


@dataclass(frozen=True, kw_only=True)
class ProviderSpec:
    """Metadata describing one Ara provider prefix and its optional dependency extra."""

    prefix: str
    extra: str
    module: str
    summary: str
    supports_profiles: bool = False


@dataclass(frozen=True, kw_only=True)
class ProviderStatus:
    """Installation and authentication state for a single Ara provider."""

    prefix: str
    installed: bool
    signed_in: bool
    source: str | None = None
    error: str | None = None

    @property
    def rich_status(self) -> str:
        """Rich-markup status label for CLI tables."""
        if self.error:
            return f"[red]{self.error}[/red]"
        if not self.installed:
            return "[dim]extra not installed[/dim]"
        if self.signed_in:
            suffix = f" [dim]({self.source})[/dim]" if self.source else ""
            return f"[green]signed in[/green]{suffix}"
        if self.source:
            return f"[yellow]installed ({self.source}, not signed in)[/yellow]"
        return "[yellow]ready (not signed in)[/yellow]"


# Order determines display order in `ara` help/plugins.
PROVIDERS: dict[str, ProviderSpec] = {
    "chatgpt": ProviderSpec(
        prefix="chatgpt",
        extra="chatgpt",
        module="ara.providers.chatgpt",
        summary="OpenAI ChatGPT subscription (Codex backend branded as chatgpt:)",
        supports_profiles=True,
    ),
    "x": ProviderSpec(
        prefix="x",
        extra="x",
        module="ara.providers.x",
        summary="SpaceXSI / xAI Grok models via The X Subscription (OAuth)",
        supports_profiles=True,
    ),
    "claude": ProviderSpec(
        prefix="claude",
        extra="claude",
        module="ara.providers.claude",
        summary="Anthropic Claude subscription via Claude Agent SDK + FastMCP",
    ),
    "google-ai": ProviderSpec(
        prefix="google-ai",
        extra="google-ai",
        module="ara.providers.google_ai",
        summary="Google Antigravity via ACP + FastMCP",
    ),
}

# Maps each Ara provider prefix to Pax's `settings_from` family so `/model settings`
# and seeded defaults validate against the exact controls Pax renders.
PROVIDER_SETTINGS_FAMILY: dict[str, str] = {
    "chatgpt": "openai",
    "x": "openai",
    "claude": "anthropic",
    "google-ai": "google",
}


def lookup_context_window(canonical_provider: str, model_name: str) -> int | None:
    """Look up a model's `context_window` from `genai-prices` using its canonical provider.

    SHIM(pydantic-ai): Pydantic AI fills `context_window` automatically only for
    built-in providers; custom providers (`chatgpt:`, `claude:`, `google-ai:`)
    call this in `model_profile()` so Pax's status bar and compaction thresholds
    know the real token limit instead of showing `?`.
    Remove when: Pydantic AI populates `context_window` from `canonical_system`
    automatically for custom providers.
    """
    try:
        from genai_prices.data_snapshot import get_snapshot

        _, model = get_snapshot().find_provider_model(
            model_name, None, canonical_provider, None
        )
    except Exception:
        return None
    return int(model.context_window) if model.context_window else None


def parse_provider_model(model_ref: str) -> tuple[str, str | None, str] | None:
    """Parse `PROVIDER[@PROFILE]:MODEL` into `(provider, profile, model_name)`.

    Returns `None` if `model_ref` does not carry a `:` provider prefix.
    """
    if ":" not in model_ref:
        return None
    head, _, model_name = model_ref.partition(":")
    if not head or not model_name:
        return None
    provider, sep, profile = head.partition("@")
    return provider, (profile or None if sep else None), model_name


def is_ara_model(model_ref: str) -> bool:
    """Return True if `model_ref` uses one of Ara's custom provider prefixes."""
    parsed = parse_provider_model(model_ref)
    return parsed is not None and parsed[0] in PROVIDERS


def resolve_model(
    model_ref: str, *, settings: ModelSettings | None = None
) -> Model:
    """Resolve `PROVIDER[@PROFILE]:MODEL` for an Ara provider into a Pydantic AI `Model`.

    Lazily imports only the requested provider subpackage so missing optional
    extras for *other* providers never interfere.
    """
    parsed = parse_provider_model(model_ref)
    if parsed is None or parsed[0] not in PROVIDERS:
        raise UserError(
            f"Unknown Ara model reference {model_ref!r}. "
            f"Expected one of: {', '.join(f'{p}:<model>' for p in PROVIDERS)}."
        )
    prefix, profile, model_name = parsed
    spec = PROVIDERS[prefix]

    if prefix == "chatgpt":
        try:
            from ara.providers.chatgpt import build_model as build_chatgpt_model
        except ImportError as exc:
            raise UserError(
                f"Provider `{prefix}` requires optional dependencies. "
                f"Install them with: uv sync --extra {spec.extra}"
            ) from exc
        return build_chatgpt_model(model_name, profile=profile, settings=settings)

    if prefix == "x":
        try:
            from ara.providers.x import build_model
        except ImportError as exc:
            raise UserError(
                f"Provider `{prefix}` requires optional dependencies. "
                f"Install them with: uv sync --extra {spec.extra}"
            ) from exc
        return build_model(model_name, profile=profile, settings=settings)

    if prefix == "claude":
        try:
            from ara.providers.claude import build_model as build_claude_model
        except ImportError as exc:
            raise UserError(
                f"Provider `{prefix}` requires optional dependencies. "
                f"Install them with: uv sync --extra {spec.extra}"
            ) from exc
        return build_claude_model(model_name, settings=settings)

    if prefix == "google-ai":
        try:
            from ara.providers.google_ai import build_model as build_google_ai_model
        except ImportError as exc:
            raise UserError(
                f"Provider `{prefix}` requires optional dependencies. "
                f"Install them with: uv sync --extra {spec.extra}"
            ) from exc
        return build_google_ai_model(model_name, settings=settings)

    raise UserError(
        f"Provider `{prefix}` is reserved in Ara ({spec.summary}) and not implemented yet."
    )


async def discover_provider_models(
    prefix: str, *, profile: str | None = None
) -> list[str]:
    """Discover available `PREFIX[@PROFILE]:MODEL` names for a signed-in Ara provider.

    Queries the provider's live catalog when possible and falls back cleanly to
    its built-in `DEFAULT_MODELS` tuple when offline or unsupported.
    """
    qualifier = f"{prefix}@{profile}" if profile else prefix

    if prefix == "chatgpt":
        from ara.providers.chatgpt import ChatGPTProvider, DEFAULT_MODELS, discover_models

        try:
            slugs = await discover_models(ChatGPTProvider(profile=profile))
        except Exception:
            slugs = list(DEFAULT_MODELS)
        return [f"{qualifier}:{slug}" for slug in slugs]

    if prefix == "x":
        from ara.providers.x import DEFAULT_MODELS, XProvider, discover_models

        try:
            raw = await discover_models(XProvider(profile=profile))
            # Filter out non-chat image/video/embedding endpoints if returned by /v1/models.
            slugs = [
                m
                for m in raw
                if not any(tag in m.lower() for tag in ("image", "video", "imagine", "embed"))
            ] or list(DEFAULT_MODELS)
        except Exception:
            slugs = list(DEFAULT_MODELS)
        return [f"{qualifier}:{slug}" for slug in slugs]

    if prefix == "claude":
        from ara.providers.claude import DEFAULT_MODELS, discover_models

        try:
            slugs = await discover_models()
        except Exception:
            slugs = list(DEFAULT_MODELS)
        return [f"{qualifier}:{slug}" for slug in slugs]

    if prefix == "google-ai":
        from ara.providers.google_ai import DEFAULT_MODELS, discover_models

        try:
            slugs = await discover_models()
        except Exception:
            slugs = list(DEFAULT_MODELS)
        return [f"{qualifier}:{slug}" for slug in slugs]

    return []


def default_settings_for_model(model_ref: str) -> dict[str, object]:
    """Compute sensible, Pax-validated default `/model settings` for one Ara model.

    Checked against Pax's `model_options()` + `validate_model_options()` so every
    saved field renders cleanly in `/model settings` without validation errors.
    """
    from pydantic_ai_pax.models.model_options import model_options, validate_model_options
    from pydantic_ai_pax.models.model_settings import ModelSettingsForm

    parsed = parse_provider_model(model_ref)
    if parsed is None:
        return {}
    prefix, _, model_name = parsed
    family = PROVIDER_SETTINGS_FAMILY.get(prefix)
    if family is None:
        return {}

    canonical_ref = f"{family}:{model_name}"
    opts = model_options(model=canonical_ref)
    candidate: dict[str, object] = {}

    if prefix == "claude":
        candidate["cache"] = True
        for cache_key in (
            "anthropic_cache",
            "anthropic_cache_instructions",
            "anthropic_cache_tool_definitions",
        ):
            if cache_key in opts:
                candidate[cache_key] = True

        modes = opts.get("anthropic_thinking_mode", ())
        if "adaptive" in modes:
            candidate["anthropic_thinking_mode"] = "adaptive"
        elif "enabled" in modes:
            candidate["anthropic_thinking_mode"] = "enabled"
            if "anthropic_thinking_budget" in opts:
                candidate["anthropic_thinking_budget"] = 10000
            if "anthropic_interleaved_thinking" in opts:
                candidate["anthropic_interleaved_thinking"] = True

        efforts = opts.get("anthropic_effort", ())
        if "medium" in efforts:
            candidate["anthropic_effort"] = "medium"
        elif efforts:
            candidate["anthropic_effort"] = efforts[0]

        displays = opts.get("anthropic_thinking_display", ())
        if "summarized" in displays:
            candidate["anthropic_thinking_display"] = "summarized"

    elif prefix == "google-ai":
        if "cache" in opts:
            candidate["cache"] = True
        if "thinking" in opts:
            candidate["thinking"] = True

    elif prefix == "x":
        if "cache" in opts:
            candidate["cache"] = True
        if "thinking" in opts:
            candidate["thinking"] = True

    elif prefix == "chatgpt":
        # Pax's `gpt_defaults()` automatically supplies all GPT-6 / GPT-5.6
        # reasoning defaults for any provider serving `gpt-*`, so we don't need
        # to duplicate them—leaving the row clean until the user customizes it.
        return {}

    # Filter strictly to keys supported by Pax's options for this model and validate.
    filtered = {k: v for k, v in candidate.items() if k in opts}
    if not filtered:
        return {}
    try:
        form = ModelSettingsForm.model_validate(filtered)
        validate_model_options(model=canonical_ref, form=form)
    except Exception:
        return {}
    return filtered


async def sync_models_to_pax(
    prefix: str,
    *,
    profile: str | None = None,
    store: object | None = None,
) -> list[str]:
    """Discover models for `prefix`, register them in Pax's `/model`, and seed default settings."""
    from pydantic_ai_pax.config.settings_store import SettingsStore

    target_store = store if isinstance(store, SettingsStore) else SettingsStore()
    models = await discover_provider_models(prefix, profile=profile)
    for name in models:
        target_store.add_model(name=name)
        # Seed family defaults only when the user hasn't saved custom overrides yet.
        if not target_store.model_settings(name):
            defaults = default_settings_for_model(name)
            if defaults:
                target_store.save_model_settings(name, defaults)  # type: ignore[arg-type]
    return models


def check_provider_status(prefix: str, *, store: object | None = None) -> ProviderStatus:
    """Inspect install and sign-in status for `prefix` without importing other extras."""
    from ara.providers._storage import JsonCredentialStore

    cred_store = store if isinstance(store, JsonCredentialStore) else JsonCredentialStore()

    if prefix == "chatgpt":
        try:
            from ara.providers.chatgpt import has_chatgpt_credentials

            ok, source = has_chatgpt_credentials(store=cred_store)
        except ImportError:
            return ProviderStatus(prefix=prefix, installed=False, signed_in=False)
        except Exception as exc:
            return ProviderStatus(prefix=prefix, installed=True, signed_in=False, error=str(exc))
        return ProviderStatus(
            prefix=prefix, installed=True, signed_in=ok, source=source if ok else None
        )

    if prefix == "x":
        try:
            import ara.providers.x  # noqa: F401
        except ImportError:
            return ProviderStatus(prefix=prefix, installed=False, signed_in=False)
        return ProviderStatus(prefix=prefix, installed=True, signed_in=cred_store.has("x"))

    if prefix == "claude":
        try:
            from ara.providers.claude import is_claude_authenticated, resolve_claude_binary

            binary = resolve_claude_binary()
            ok = is_claude_authenticated()
        except ImportError:
            return ProviderStatus(prefix=prefix, installed=False, signed_in=False)
        except Exception as exc:
            return ProviderStatus(prefix=prefix, installed=True, signed_in=False, error=str(exc))
        return ProviderStatus(prefix=prefix, installed=True, signed_in=ok, source=binary.source)

    if prefix == "google-ai":
        try:
            from ara.providers.google_ai import (
                has_antigravity_credentials,
                resolve_antigravity_binary,
            )

            binary = resolve_antigravity_binary()
            ok = has_antigravity_credentials()
        except ImportError:
            return ProviderStatus(prefix=prefix, installed=False, signed_in=False)
        except Exception as exc:
            return ProviderStatus(prefix=prefix, installed=True, signed_in=False, error=str(exc))
        return ProviderStatus(prefix=prefix, installed=True, signed_in=ok, source=binary.source)

    return ProviderStatus(prefix=prefix, installed=False, signed_in=False)


def signed_in_providers(*, store: object | None = None) -> list[str]:
    """Return prefixes of all installed Ara providers with active credentials."""
    from ara.providers._storage import JsonCredentialStore

    cred_store = store if isinstance(store, JsonCredentialStore) else JsonCredentialStore()
    return [
        prefix
        for prefix in PROVIDERS
        if check_provider_status(prefix, store=cred_store).signed_in
    ]


async def login_provider(
    prefix: str,
    *,
    profile: str | None = None,
    console: object | None = None,
) -> str:
    """Run interactive login for `prefix`, lazily importing only that provider's extra."""
    spec = PROVIDERS.get(prefix)
    if spec is None:
        supported = ", ".join(PROVIDERS)
        raise UserError(
            f"Unsupported provider {prefix!r}. Currently implemented: {supported} "
            "(use `/login` inside Pax for Pax built-ins)."
        )

    try:
        if prefix == "chatgpt":
            from ara.providers.chatgpt import login_interactive
        elif prefix == "x":
            from ara.providers.x import login_interactive
        elif prefix == "claude":
            from ara.providers.claude import login_interactive
        elif prefix == "google-ai":
            from ara.providers.google_ai import login_interactive
        else:
            raise UserError(f"Provider `{prefix}` does not support `login`.")
    except ImportError as exc:
        raise UserError(
            f"Missing `{spec.extra}` extra. Run `uv sync --extra {spec.extra}` first."
        ) from exc

    if spec.supports_profiles:
        return await login_interactive(profile=profile, console=console)  # type: ignore[arg-type]
    return await login_interactive(console=console)  # type: ignore[arg-type]


def ensure_initial_models_synced(store: object) -> None:
    """Populate Pax's `/model` list once for any signed-in Ara provider missing entries."""
    import asyncio
    from typing import Any

    pax_store: Any = store
    existing = pax_store.models()
    prefixes_present = {m.partition(":")[0].partition("@")[0] for m in existing}

    to_sync = [
        prefix
        for prefix in signed_in_providers()
        if prefix not in prefixes_present
    ]
    if not to_sync:
        return

    async def _run() -> None:
        for prefix in to_sync:
            await sync_models_to_pax(prefix, store=store)

    try:
        asyncio.run(_run())
    except Exception:
        pass


def replace_codex_models_in_pax(*, store: object | None = None) -> int:
    """Replace saved `openai-codex:*` models (and saved default) with `chatgpt:*` in Pax.

    SHIM(pydantic-ai-pax): Rewrites saved `openai-codex:*` rows in Pax's
    `SettingsStore` to `chatgpt:*` (changing the active default first so
    `remove_model` allows deletion and dropping the codex-only `codex_speed` key).
    Remove when: Users no longer have legacy `openai-codex:*` entries to migrate.
    """
    from pydantic_ai_pax.config.settings_store import SettingsStore

    target_store = store if isinstance(store, SettingsStore) else SettingsStore()
    codex_models = [m for m in target_store.models() if m.startswith("openai-codex")]
    if not codex_models:
        return 0

    # If the user's saved default model is `openai-codex:...`, switch it to `chatgpt:...`
    # first so `remove_model` won't refuse to delete the active saved default.
    current_default = target_store.overrides().get("model")
    if isinstance(current_default, str) and current_default.startswith("openai-codex"):
        new_default = "chatgpt" + current_default.removeprefix("openai-codex")
        target_store.add_model(name=new_default)
        target_store.set("model", new_default)

    removed = 0
    for old_name in codex_models:
        new_name = "chatgpt" + old_name.removeprefix("openai-codex")
        old_settings = target_store.model_settings(old_name)
        target_store.add_model(name=new_name)
        if old_settings and not target_store.model_settings(new_name):
            # Drop codex-only `codex_speed` key that only applies to `openai-codex:`.
            migrated = {k: v for k, v in old_settings.items() if k != "codex_speed"}
            if migrated:
                target_store.save_model_settings(new_name, migrated)
        if target_store.remove_model(name=old_name):
            removed += 1
    return removed
