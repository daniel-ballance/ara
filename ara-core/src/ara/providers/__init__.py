"""Registry for Ara's custom subscription providers (`chatgpt`, `x`, `claude`, `google-ai`).

Each provider lives in its own subpackage with optional dependencies defined in
`pyproject.toml` (`[project.optional-dependencies]`):
  - `chatgpt`:   OpenAI ChatGPT subscription via Codex backend (`uv sync --extra chatgpt`)
  - `x`:         SpaceXSI / xAI "The X Subscription" via OAuth (`uv sync --extra x`)
  - `claude`:    Anthropic Claude subscription via Claude Agent SDK + FastMCP (`uv sync --extra claude`)
  - `google-ai`: Google Antigravity via ACP + FastMCP (`uv sync --extra google-ai`)

Keeping distinct provider prefixes (`chatgpt:`, `x:`, `claude:`, `google-ai:`)
differentiates subscription-backed access from metered API keys
(`openai:`, `xai:`, `anthropic:`, `google:`) and keeps telemetry cleanly separated.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

lazy from pydantic_ai.exceptions import UserError

if TYPE_CHECKING:
    from pydantic_ai.models import Model
    from pydantic_ai.settings import ModelSettings


@dataclass(frozen=True, kw_only=True)
class ProviderSpec:
    """Metadata describing one Ara provider prefix and its optional dependency extra."""

    prefix: str
    display_name: str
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
        display_name="ChatGPT",
        extra="chatgpt",
        module="ara.providers.chatgpt",
        summary="OpenAI ChatGPT subscription (Codex backend branded as chatgpt:)",
        supports_profiles=True,
    ),
    "x": ProviderSpec(
        prefix="x",
        display_name="xAI",
        extra="x",
        module="ara.providers.x",
        summary="SpaceXSI / xAI Grok models via The X Subscription (OAuth)",
        supports_profiles=True,
    ),
    "claude": ProviderSpec(
        prefix="claude",
        display_name="Claude",
        extra="claude",
        module="ara.providers.claude",
        summary="Anthropic Claude subscription via Claude Agent SDK + FastMCP",
    ),
    "google-ai": ProviderSpec(
        prefix="google-ai",
        display_name="Google AI",
        extra="google-ai",
        module="ara.providers.google_ai",
        summary="Google Antigravity via ACP + FastMCP",
    ),
}

# Human-friendly provider names for both custom Ara subscription prefixes and standard API keys.
PROVIDER_DISPLAY_NAMES: dict[str, str] = {
    **{k: v.display_name for k, v in PROVIDERS.items()},
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "google": "Google",
    "google-gla": "Google",
    "google-vertex": "Google Vertex",
    "xai": "xAI",
    "openrouter": "OpenRouter",
    "groq": "Groq",
    "mistral": "Mistral",
    "ollama": "Ollama",
    "bedrock": "Bedrock",
}

# Cache of provider-supplied pretty model names populated during live model discovery
# (keyed by `"<provider>:<slug>"`, e.g. `"google-ai:gemini-4-neon" -> "Gemini 4 Neon"`).
_MODEL_DISPLAY_NAMES: dict[str, str] = {}

_UPPER_TOKENS: dict[str, str] = {
    "gpt": "GPT",
    "ai": "AI",
    "pro": "Pro",
    "mini": "Mini",
    "nano": "Nano",
    "max": "Max",
    "flash": "Flash",
    "lite": "Lite",
    "codex": "Codex",
    "haiku": "Haiku",
    "sonnet": "Sonnet",
    "opus": "Opus",
    "fable": "Fable",
    "claude": "Claude",
    "gemini": "Gemini",
    "grok": "Grok",
}


def register_model_display_names(provider: str, names: Mapping[str, str]) -> None:
    """Record provider-supplied pretty display names for discovered model slugs."""
    prov = provider.strip().lower()
    if not prov:
        return
    for slug, label in names.items():
        clean_slug = slug.strip()
        clean_label = label.strip()
        if clean_slug and clean_label:
            _MODEL_DISPLAY_NAMES[f"{prov}:{clean_slug}"] = clean_label


def _prettify_provider_name(provider: str, profile: str | None = None) -> str:
    base = PROVIDER_DISPLAY_NAMES.get(
        provider.lower(),
        " ".join(part.capitalize() for part in re.split(r"[-_]+", provider) if part),
    )
    return f"{base} · {profile}" if profile else base


def _prettify_model_slug(model_slug: str, *, provider: str | None = None) -> str:
    """Turn a raw slug like `gpt-6.1-terra` into `GPT-6.1 Terra`."""
    slug = model_slug.strip()
    if not slug:
        return slug
    # Keep OpenAI o-series lowercase prefix (`o1`, `o3-mini`, `o4-mini`).
    if re.match(r"^o\d+(?:-|$)", slug):
        return slug

    # Strip redundant leading `claude-` when provider badge already reads `(Claude)`.
    if provider == "claude" and slug.lower().startswith("claude-"):
        slug = slug[len("claude-") :]

    # Join dash-separated minor version numbers (`opus-5-5` -> `opus-5.5`, `fable-5-2` -> `fable-5.2`).
    slug = re.sub(r"(?<=\b\d)-(?=\d\b)", ".", slug)

    # Keep `GPT-6.1` hyphenated when `gpt` precedes a version token.
    parts = [p for p in slug.split("-") if p]
    out: list[str] = []
    idx = 0
    while idx < len(parts):
        tok = parts[idx]
        low = tok.lower()
        if low == "gpt" and idx + 1 < len(parts) and re.match(r"^\d", parts[idx + 1]):
            out.append(f"GPT-{parts[idx + 1]}")
            idx += 2
            continue
        if low in _UPPER_TOKENS:
            out.append(_UPPER_TOKENS[low])
        elif re.match(r"^\d", tok):
            out.append(tok)
        else:
            out.append(tok[0].upper() + tok[1:])
        idx += 1
    return " ".join(out) if out else model_slug


def format_model_display_name(
    model_ref: str,
    *,
    display_name: str | None = None,
) -> str:
    """Format a model ref as `Model Name (Provider)`, preferring provider-supplied names.

    Examples:
      - `chatgpt:gpt-6.1-terra` -> `GPT-6.1 Terra (ChatGPT)`
      - `claude:claude-opus-5-5` -> `Opus 5.5 (Claude)`
      - `google-ai:gemini-4-neon` -> `Gemini 4 Neon (Google AI)`
    """
    ref = model_ref.strip()
    if not ref:
        return ref
    parsed = parse_provider_model(ref)
    if parsed is None:
        return display_name.strip() if display_name and display_name.strip() else ref

    provider, profile, slug = parsed
    provider_label = _prettify_provider_name(provider, profile)
    raw_label = (
        display_name.strip()
        if display_name and display_name.strip()
        else _MODEL_DISPLAY_NAMES.get(f"{provider.lower()}:{slug}")
    )
    if raw_label and not (raw_label == raw_label.lower() and raw_label == slug.lower()):
        # Avoid double-prefixing `Claude ... (Claude)` if the provider already returned `Claude Opus 5.5`.
        if provider == "claude" and raw_label.lower().startswith("claude "):
            raw_label = raw_label[len("claude ") :].strip()
        model_label = raw_label
    else:
        model_label = _prettify_model_slug(slug, provider=provider.lower())

    return f"{model_label} ({provider_label})"

# Maps each Ara provider prefix to its canonical upstream family (used for
# `genai-prices` context-window lookup and model profile resolution).
PROVIDER_SETTINGS_FAMILY: dict[str, str] = {
    "chatgpt": "openai",
    "x": "xai",
    "claude": "anthropic",
    "google-ai": "google",
}


def lookup_context_window(canonical_provider: str, model_name: str) -> int | None:
    """Look up a model's `context_window` from `genai-prices` using its canonical provider.

    SHIM(pydantic-ai): Pydantic AI fills `context_window` automatically only for
    built-in providers; custom providers (`chatgpt:`, `claude:`, `google-ai:`)
    call this in `model_profile()` so Ara's status bar and compaction thresholds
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
            async with ChatGPTProvider(profile=profile) as prov:
                slugs = await discover_models(prov)
        except Exception:
            slugs = list(DEFAULT_MODELS)
        return [f"{qualifier}:{slug}" for slug in slugs]

    if prefix == "x":
        from ara.providers.x import DEFAULT_MODELS, XProvider, discover_models

        try:
            async with XProvider(profile=profile) as prov:
                raw = await discover_models(prov)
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
        from importlib.util import find_spec

        if find_spec("claude_agent_sdk") is None or find_spec("fastmcp") is None:
            return ProviderStatus(prefix=prefix, installed=False, signed_in=False)
        try:
            from ara.providers.claude import is_claude_authenticated, resolve_claude_binary

            binary = resolve_claude_binary()
            ok = is_claude_authenticated(cli_path=binary.path)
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
    device_code: bool = False,
) -> str:
    """Run interactive login for `prefix`, lazily importing only that provider's extra."""
    spec = PROVIDERS.get(prefix)
    if spec is None:
        supported = ", ".join(PROVIDERS)
        raise UserError(
            f"Unsupported provider {prefix!r}. Supported subscription providers: {supported}."
        )
    if device_code and prefix not in ("chatgpt", "x"):
        raise UserError(
            f"`--device-code` is only supported for `chatgpt` (and default for `x`), not `{prefix}`."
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

    if prefix == "chatgpt":
        return await login_interactive(
            profile=profile, console=console, device_code=device_code  # type: ignore[arg-type,call-arg]
        )
    if spec.supports_profiles:
        return await login_interactive(profile=profile, console=console)  # type: ignore[arg-type]
    return await login_interactive(console=console)  # type: ignore[arg-type]
