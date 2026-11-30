"""Pax `Plugin` exposing Ara's custom providers (`chatgpt`, `x`, `claude`, `google-ai`).

Registering Ara's providers through a Pax `Plugin` enables:
  - `/login chatgpt`, `/login x`, `/login claude`, `/login google-ai` directly inside Pax
  - `/model chatgpt:gpt-6.2-astra`, `/model x:grok-4.7`, `/model claude:claude-sonnet-5-5`,
    `/model google-ai:gemini-4-neon` mid-session
  - `/sync-models` to query each signed-in provider's live catalog, populate `/model`,
    and seed validated per-model default settings
  - `/accounts` visibility alongside Pax's built-in sign-ins

Because `ara` launches Pax with ONLY this plugin (omitting Pax's stock `coder`
plugin), Ara's own `FileSystem`/`Shell`/`CodeMode` tools never collide with Pax's.
Users can also add this plugin inside plain `pax` via:
    /plugins add ara_providers ara.plugins.providers:AraProvidersPlugin
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic_ai_pax.commands import Command
from pydantic_ai_pax.plugins import ModelProvider, Plugin, PluginLogin


class AraProvidersPlugin(Plugin):
    """Registers Ara's subscription-backed `ModelProvider`, `PluginLogin`, and `/sync-models`."""

    def get_model_providers(self) -> Sequence[ModelProvider]:
        providers: list[ModelProvider] = []

        try:
            from ara.providers.chatgpt import (
                DEFAULT_MODELS as CHATGPT_MODELS,
                build_model as build_chatgpt,
            )
        except ImportError:
            pass
        else:
            providers.append(
                ModelProvider(
                    prefix="chatgpt",
                    resolve=lambda name: build_chatgpt(name),
                    resolve_profile=lambda name, profile: build_chatgpt(name, profile=profile),
                    models=CHATGPT_MODELS,
                    settings_from="openai",
                )
            )

        try:
            from ara.providers.x import DEFAULT_MODELS as X_MODELS, build_model as build_x
        except ImportError:
            pass
        else:
            providers.append(
                ModelProvider(
                    prefix="x",
                    resolve=lambda name: build_x(name),
                    resolve_profile=lambda name, profile: build_x(name, profile=profile),
                    models=X_MODELS,
                    settings_from="openai",
                )
            )

        try:
            from ara.providers.claude import (
                DEFAULT_MODELS as CLAUDE_MODELS,
                build_model as build_claude,
            )
        except ImportError:
            pass
        else:
            providers.append(
                ModelProvider(
                    prefix="claude",
                    resolve=lambda name: build_claude(name),
                    models=CLAUDE_MODELS,
                    settings_from="anthropic",
                )
            )

        try:
            from ara.providers.google_ai import (
                DEFAULT_MODELS as GOOGLE_AI_MODELS,
                build_model as build_google_ai,
            )
        except ImportError:
            pass
        else:
            providers.append(
                ModelProvider(
                    prefix="google-ai",
                    resolve=lambda name: build_google_ai(name),
                    models=GOOGLE_AI_MODELS,
                    settings_from="google",
                )
            )

        return tuple(providers)

    def get_logins(self) -> Sequence[PluginLogin]:
        logins: list[PluginLogin] = []

        try:
            from ara.providers.chatgpt import (
                DEFAULT_MODELS as CHATGPT_MODELS,
                login_interactive as login_chatgpt,
            )
        except ImportError:
            pass
        else:
            async def _login_chatgpt(profile: str | None = None) -> str:
                from ara.providers import sync_models_to_pax

                msg = await login_chatgpt(profile=profile, console=self.host.console)
                synced = await sync_models_to_pax("chatgpt", profile=profile)
                return f"{msg} Added {len(synced)} models to /model."

            logins.append(
                PluginLogin(
                    name="chatgpt",
                    handler=lambda: _login_chatgpt(),
                    profile_handler=lambda profile: _login_chatgpt(profile),
                    models=tuple(f"chatgpt:{m}" for m in CHATGPT_MODELS),
                )
            )

        try:
            from ara.providers.x import (
                DEFAULT_MODELS as X_MODELS,
                login_interactive as login_x,
            )
        except ImportError:
            pass
        else:
            async def _login_x(profile: str | None = None) -> str:
                from ara.providers import sync_models_to_pax

                msg = await login_x(profile=profile, console=self.host.console)
                synced = await sync_models_to_pax("x", profile=profile)
                return f"{msg} Added {len(synced)} models to /model."

            logins.append(
                PluginLogin(
                    name="x",
                    handler=lambda: _login_x(),
                    profile_handler=lambda profile: _login_x(profile),
                    models=tuple(f"x:{m}" for m in X_MODELS),
                )
            )

        try:
            from ara.providers.claude import (
                DEFAULT_MODELS as CLAUDE_MODELS,
                login_interactive as login_claude,
            )
        except ImportError:
            pass
        else:
            async def _login_claude() -> str:
                from ara.providers import sync_models_to_pax

                msg = await login_claude(console=self.host.console)
                synced = await sync_models_to_pax("claude")
                return f"{msg} Added {len(synced)} models to /model."

            logins.append(
                PluginLogin(
                    name="claude",
                    handler=_login_claude,
                    models=tuple(f"claude:{m}" for m in CLAUDE_MODELS),
                )
            )

        try:
            from ara.providers.google_ai import (
                DEFAULT_MODELS as GOOGLE_AI_MODELS,
                login_interactive as login_google_ai,
            )
        except ImportError:
            pass
        else:
            async def _login_google_ai() -> str:
                from ara.providers import sync_models_to_pax

                msg = await login_google_ai(console=self.host.console)
                synced = await sync_models_to_pax("google-ai")
                return f"{msg} Added {len(synced)} models to /model."

            logins.append(
                PluginLogin(
                    name="google-ai",
                    handler=_login_google_ai,
                    models=tuple(f"google-ai:{m}" for m in GOOGLE_AI_MODELS),
                )
            )

        return tuple(logins)

    def get_commands(self) -> Sequence[Command]:
        async def _sync_models(_args: list[str]) -> str:
            from ara.providers import sync_models_to_pax
            from ara.providers._storage import JsonCredentialStore

            added: list[str] = []
            try:
                from ara.providers.chatgpt import has_chatgpt_credentials

                signed_in, _ = has_chatgpt_credentials()
                if signed_in:
                    cg_models = await sync_models_to_pax("chatgpt")
                    added.append(f"chatgpt ({len(cg_models)})")
            except ImportError:
                pass
            if JsonCredentialStore().has("x"):
                x_models = await sync_models_to_pax("x")
                added.append(f"x ({len(x_models)})")
            try:
                from ara.providers.claude import is_claude_authenticated

                if is_claude_authenticated():
                    c_models = await sync_models_to_pax("claude")
                    added.append(f"claude ({len(c_models)})")
            except ImportError:
                pass
            try:
                from ara.providers.google_ai import has_antigravity_credentials

                if has_antigravity_credentials():
                    g_models = await sync_models_to_pax("google-ai")
                    added.append(f"google-ai ({len(g_models)})")
            except ImportError:
                pass
            if not added:
                return (
                    "No signed-in Ara providers found. "
                    "Run /login chatgpt, /login x, /login claude, or /login google-ai."
                )
            return f"Synced /model catalog & default settings for: {', '.join(added)}."

        return (
            Command(
                name="sync-models",
                description="Refresh Pax's /model menu and default settings from signed-in Ara providers",
                handler=_sync_models,
            ),
        )
