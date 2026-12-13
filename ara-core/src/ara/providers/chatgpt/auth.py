"""OAuth credential storage and login flow for the `chatgpt` provider.

Wraps Pydantic AI's `OpenAICodexOAuthFlow` and `OpenAICodexCredentials`, with a
fallback to Codex CLI's `~/.codex/auth.json` so users already signed in via Codex
CLI don't have to sign in twice.
"""

from __future__ import annotations

import webbrowser

import anyio
from pydantic import TypeAdapter, ValidationError
from pydantic_core import from_json
from rich.console import Console

from pydantic_ai.exceptions import UserError
from pydantic_ai.providers.openai_codex import (
    OpenAICodexCredentials,
    OpenAICodexCredentialSource,
    OpenAICodexDeviceOAuthFlow,
    OpenAICodexOAuthFlow,
)

from ara.providers._storage import JsonCredentialStore
from ara.settings import ChatGPTProviderSettings

PROVIDER_NAME = "chatgpt"
_CREDENTIALS_TA = TypeAdapter(OpenAICodexCredentials)


def account_name(profile: str | None = None) -> str:
    return f"{PROVIDER_NAME}@{profile}" if profile else PROVIDER_NAME


def _load_codex_cli_credentials() -> OpenAICodexCredentials | None:
    """Read-only fallback to Codex CLI's `~/.codex/auth.json`."""
    path = ChatGPTProviderSettings().resolved_codex_home / "auth.json"
    if not path.is_file():
        return None
    try:
        data = from_json(path.read_bytes())
        return OpenAICodexCredentials.from_codex_cli_auth(data)
    except Exception:
        return None


def has_chatgpt_credentials(
    *, profile: str | None = None, store: JsonCredentialStore | None = None
) -> tuple[bool, str]:
    """Return `(signed_in, source)` checking Ara's store, then Codex CLI."""
    cred_store = store or JsonCredentialStore()
    if cred_store.has(account_name(profile)):
        return True, "ara"
    if profile is None and _load_codex_cli_credentials() is not None:
        return True, "codex cli"
    return False, "none"


class ChatGPTCredentialSource(OpenAICodexCredentialSource):
    """`OpenAICodexCredentialSource` that checks Ara's store first, then `~/.codex/auth.json`."""

    def __init__(
        self,
        *,
        profile: str | None = None,
        store: JsonCredentialStore | None = None,
    ) -> None:
        self._profile = profile
        self._account = account_name(profile)
        self._store = store or JsonCredentialStore()

    async def load(self) -> OpenAICodexCredentials:
        try:
            creds = await anyio.to_thread.run_sync(
                self._store.load_model, self._account, _CREDENTIALS_TA
            )
        except ValidationError as exc:
            raise UserError(
                f"Stored `{self._account}` credentials are malformed. "
                f"Run `uv run ara login {self._account}` to sign in again."
            ) from exc
        if creds is not None:
            return creds

        if self._profile is None:
            cli_creds = await anyio.to_thread.run_sync(_load_codex_cli_credentials)
            if cli_creds is not None:
                return cli_creds

        raise UserError(
            f"Not signed in to `{self._account}`. "
            f"Run `uv run ara login {self._account}` first."
        )

    async def save(self, credentials: OpenAICodexCredentials) -> None:
        await anyio.to_thread.run_sync(
            self._store.save_model, self._account, credentials, _CREDENTIALS_TA
        )


async def _login_with_device_code(
    *,
    target: str,
    out: Console,
    open_browser_tab: bool,
) -> OpenAICodexCredentials:
    flow = OpenAICodexDeviceOAuthFlow()
    challenge = await flow.start()
    out.print(
        f"[bold cyan]Starting device-code sign-in for {target} (ChatGPT subscription)...[/bold cyan]"
    )
    out.print(f"Open: [link={challenge.verification_uri}]{challenge.verification_uri}[/link]")
    out.print(f"Code: [bold yellow]{challenge.user_code}[/bold yellow]")
    if open_browser_tab:
        try:
            webbrowser.open(challenge.verification_uri)
        except Exception:
            pass
    out.print("[dim]Waiting for device-code approval...[/dim]")
    return await flow.wait_for_authorization()


async def login_interactive(
    *,
    profile: str | None = None,
    console: Console | None = None,
    store: JsonCredentialStore | None = None,
    open_browser_tab: bool = True,
    device_code: bool = False,
) -> str:
    """Run ChatGPT OAuth sign-in (localhost PKCE callback or headless device-code flow)."""
    out = console or Console()
    target = account_name(profile)
    if device_code:
        creds = await _login_with_device_code(
            target=target, out=out, open_browser_tab=open_browser_tab
        )
    else:
        flow = OpenAICodexOAuthFlow()
        url = flow.authorization_url()

        out.print(
            f"[bold cyan]Starting OAuth sign-in for {target} (ChatGPT subscription)...[/bold cyan]"
        )
        out.print(f"Open: [link={url}]{url}[/link]")
        if open_browser_tab:
            try:
                webbrowser.open(url)
            except Exception:
                pass

        out.print(
            "[dim]Waiting for browser callback on http://localhost:1455/auth/callback "
            "(or use `--device-code` on headless/SSH machines)...[/dim]"
        )
        try:
            creds = await flow.exchange_code_from_callback()
        except OSError as exc:
            out.print(
                f"[yellow]Local callback unavailable ({exc}); switching to device-code login.[/yellow]"
            )
            creds = await _login_with_device_code(
                target=target, out=out, open_browser_tab=open_browser_tab
            )

    cred_store = store or JsonCredentialStore()
    await anyio.to_thread.run_sync(cred_store.save_model, target, creds, _CREDENTIALS_TA)
    return f"Signed in to {target} (ChatGPT subscription)."
