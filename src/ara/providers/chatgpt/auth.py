"""OAuth credential storage and login flow for the `chatgpt` provider.

Wraps Pydantic AI's `OpenAICodexOAuthFlow` and `OpenAICodexCredentials`, with a
seamless fallback to Pax's existing `openai-codex` login (and `~/.codex/auth.json`)
so users already signed in to `openai-codex` don't have to sign in twice.
"""

from __future__ import annotations

import json
import os
import webbrowser
from dataclasses import asdict
from pathlib import Path
from typing import Literal

import anyio
from pydantic import TypeAdapter
from rich.console import Console

from pydantic_ai.exceptions import UserError
from pydantic_ai.providers.openai_codex import (
    OpenAICodexCredentials,
    OpenAICodexCredentialSource,
    OpenAICodexOAuthFlow,
)

from ara.providers._storage import JsonCredentialStore

PROVIDER_NAME = "chatgpt"
_CODEX_ACCOUNT_PREFIX = "openai-codex"
_CREDENTIALS_TA = TypeAdapter(OpenAICodexCredentials)


def account_name(profile: str | None = None) -> str:
    return f"{PROVIDER_NAME}@{profile}" if profile else PROVIDER_NAME


def _codex_account_name(profile: str | None = None) -> str:
    return f"{_CODEX_ACCOUNT_PREFIX}@{profile}" if profile else _CODEX_ACCOUNT_PREFIX


def _load_pax_codex_credentials(profile: str | None = None) -> OpenAICodexCredentials | None:
    """Read an existing `openai-codex` login from Pax's encrypted credential store, if any."""
    try:
        from pydantic_ai_pax.config.credential_store import load_codex_credentials

        raw = load_codex_credentials(account=_codex_account_name(profile))
    except Exception:
        return None
    if not raw:
        return None
    try:
        return _CREDENTIALS_TA.validate_json(raw)
    except Exception:
        return None


def _save_pax_codex_credentials(
    credentials: OpenAICodexCredentials, *, profile: str | None = None
) -> None:
    """Persist rotated tokens back into Pax's `openai-codex` credential store."""
    try:
        from pydantic_ai_pax.config.credential_store import replace_credentials

        payload = _CREDENTIALS_TA.dump_json(credentials).decode()
        replace_credentials(value=payload, account=_codex_account_name(profile))
    except Exception:
        pass


def _load_codex_cli_credentials() -> OpenAICodexCredentials | None:
    """Read-only fallback to Codex CLI's `~/.codex/auth.json`."""
    codex_home = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex")
    path = codex_home / "auth.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return OpenAICodexCredentials.from_codex_cli_auth(data)
    except Exception:
        return None


def has_chatgpt_credentials(
    *, profile: str | None = None, store: JsonCredentialStore | None = None
) -> tuple[bool, str]:
    """Return `(signed_in, source)` checking Ara's store, Pax's Codex store, then Codex CLI."""
    cred_store = store or JsonCredentialStore()
    if cred_store.has(account_name(profile)):
        return True, "ara"
    try:
        from pydantic_ai_pax.config.credential_store import has_credentials

        if has_credentials(account=_codex_account_name(profile)):
            return True, "pax openai-codex"
    except Exception:
        pass
    if profile is None and _load_codex_cli_credentials() is not None:
        return True, "codex cli"
    return False, "none"


class ChatGPTCredentialSource(OpenAICodexCredentialSource):
    """`OpenAICodexCredentialSource` that checks Ara's store first, then Pax's `openai-codex`."""

    def __init__(
        self,
        *,
        profile: str | None = None,
        store: JsonCredentialStore | None = None,
    ) -> None:
        self._profile = profile
        self._account = account_name(profile)
        self._store = store or JsonCredentialStore()
        self._origin: Literal["ara", "pax", "codex-cli"] | None = None

    async def load(self) -> OpenAICodexCredentials:
        data = await anyio.to_thread.run_sync(self._store.load_json, self._account)
        if data is not None:
            self._origin = "ara"
            return _CREDENTIALS_TA.validate_python(data)

        pax_creds = await anyio.to_thread.run_sync(
            _load_pax_codex_credentials, self._profile
        )
        if pax_creds is not None:
            self._origin = "pax"
            return pax_creds

        if self._profile is None:
            cli_creds = await anyio.to_thread.run_sync(_load_codex_cli_credentials)
            if cli_creds is not None:
                self._origin = "codex-cli"
                return cli_creds

        raise UserError(
            f"Not signed in to `{self._account}`. "
            f"Run `/login {self._account}` in Pax or `uv run ara login {self._account}` first."
        )

    async def save(self, credentials: OpenAICodexCredentials) -> None:
        # Persist rotated refresh tokens back to whichever store they originated from.
        if self._origin == "pax":
            await anyio.to_thread.run_sync(
                lambda: _save_pax_codex_credentials(credentials, profile=self._profile)
            )
            return
        await anyio.to_thread.run_sync(
            self._store.save_json, self._account, asdict(credentials)
        )


async def login_interactive(
    *,
    profile: str | None = None,
    console: Console | None = None,
    store: JsonCredentialStore | None = None,
    open_browser_tab: bool = True,
) -> str:
    """Run the ChatGPT PKCE localhost-callback OAuth flow and save credentials under `chatgpt`."""
    out = console or Console()
    target = account_name(profile)
    flow = OpenAICodexOAuthFlow()
    url = flow.authorization_url()

    out.print(f"[bold cyan]Starting OAuth sign-in for {target} (ChatGPT subscription)...[/bold cyan]")
    out.print(f"Open: [link={url}]{url}[/link]")
    if open_browser_tab:
        try:
            webbrowser.open(url)
        except Exception:
            pass

    out.print("[dim]Waiting for browser callback on http://localhost:1455/auth/callback...[/dim]")
    creds = await flow.exchange_code_from_callback()

    cred_store = store or JsonCredentialStore()
    await anyio.to_thread.run_sync(cred_store.save_json, target, asdict(creds))
    return f"Signed in to {target} (ChatGPT subscription)."
