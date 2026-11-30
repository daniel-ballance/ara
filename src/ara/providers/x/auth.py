"""OAuth 2.0 Device Code flow and credential storage for SpaceXSI / xAI ("The X Subscription").

Modeled directly on Pydantic AI's `OpenAICodexOAuthFlow` and `GitHubCopilotOAuthFlow`:
- Core OAuth primitives (`XOAuthFlow`, `refresh_credentials`) do no browser or disk I/O
  on their own so they stay easy to test and compose.
- `StoredXCredentialSource` persists credentials via Ara's `JsonCredentialStore`
  (OS keyring with automatic `0600` JSON fallback).
- `login_interactive()` drives the terminal login experience for both `ara login x`
  and Pax's `/login x` slash command.
"""

from __future__ import annotations

import time
import webbrowser
from dataclasses import KW_ONLY, dataclass, field
from datetime import UTC, datetime
from time import monotonic
from typing import Annotated, Any, Protocol

import anyio
import httpx2
from pydantic import Field, TypeAdapter, ValidationError
from rich.console import Console

from pydantic_ai.exceptions import UserError
# SHIM(pydantic-ai): Reuse Pydantic AI's internal OAuth helper module.
# Remove when: `pydantic_ai.providers` exports OAuth helpers publicly.
from pydantic_ai.providers._oauth_provider import (
    CredentialsRefreshError,
    OAuthCredentialSource,
    jwt_claims,
    post_token_request,
)

from ara.providers._http import managed_async_http_client
from ara.providers._storage import JsonCredentialStore
from ara.settings import XProviderSettings

PROVIDER_NAME = "x"

# Single source of truth in `XProviderSettings` (overridable via `ARA_X_*`, `.env`, or TOML).
DEFAULT_AUTH_ISSUER: str = str(XProviderSettings.model_fields["auth_url"].default)
DEFAULT_DEVICE_URL: str = f"{DEFAULT_AUTH_ISSUER}/oauth2/device/code"
DEFAULT_TOKEN_URL: str = f"{DEFAULT_AUTH_ISSUER}/oauth2/token"
DEFAULT_BASE_URL: str = str(XProviderSettings.model_fields["base_url"].default)
DEFAULT_CLIENT_ID: str = str(XProviderSettings.model_fields["client_id"].default)
DEFAULT_SCOPE: str = str(XProviderSettings.model_fields["scope"].default)


def account_name(profile: str | None = None) -> str:
    """Credential storage key: `'x'` for the default account, `'x@PROFILE'` otherwise."""
    return f"{PROVIDER_NAME}@{profile}" if profile else PROVIDER_NAME


@dataclass(frozen=True, kw_only=True)
class XDeviceAuthorization:
    """An RFC 8628 device authorization challenge. Display `user_code` at `verification_uri`."""

    device_code: Annotated[str, Field(min_length=1)] = field(repr=False)
    user_code: Annotated[str, Field(min_length=1)]
    verification_uri: Annotated[str, Field(min_length=1)]
    verification_uri_complete: str | None = None
    expires_in: Annotated[int, Field(strict=True, gt=0)] = 600
    interval: Annotated[int, Field(strict=True, gt=0)] = 5


@dataclass
class XCredentials:
    """OAuth credentials for The X Subscription (tokens excluded from `repr`)."""

    _: KW_ONLY
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    id_token: str | None = field(default=None, repr=False)
    account_id: str | None = None
    token_type: str = "Bearer"
    scope: str | None = None
    # Unix epoch seconds computed from `expires_in`; used as a proactive refresh hint
    # alongside JWT `exp` (helpful if the access token is opaque rather than a JWT).
    expires_at: float | None = None

    @property
    def expires_at_datetime(self) -> datetime | None:
        if self.expires_at is None:
            return None
        return datetime.fromtimestamp(self.expires_at, tz=UTC)

    def to_dict(self) -> dict[str, Any]:
        return _credentials_ta.dump_python(self, mode="json")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> XCredentials:
        try:
            return _credentials_ta.validate_python(data)
        except ValidationError as exc:
            raise UserError(
                f"Stored `{PROVIDER_NAME}` credentials are malformed. "
                f"Run `/login {PROVIDER_NAME}` or `uv run ara login {PROVIDER_NAME}` to sign in again."
            ) from exc


class XCredentialSource(OAuthCredentialSource[XCredentials], Protocol):
    """Application-owned storage for `XCredentials` (`load()` on first use, `save()` on rotation)."""


@dataclass
class _OidcDiscovery:
    device_authorization_endpoint: str | None = None
    token_endpoint: str | None = None


@dataclass
class _OAuthError:
    error: str
    error_description: str | None = None


@dataclass
class _TokenResponse:
    access_token: Annotated[str, Field(min_length=1)]
    refresh_token: str | None = None
    id_token: str | None = None
    token_type: str = "Bearer"
    scope: str | None = None
    expires_in: int | None = None


@dataclass
class _JwtAccountClaims:
    sub: str | None = None
    account_id: str | None = None


_credentials_ta = TypeAdapter(XCredentials)
_discovery_ta = TypeAdapter(_OidcDiscovery)
_device_response_ta: TypeAdapter[XDeviceAuthorization | _OAuthError] = TypeAdapter(
    XDeviceAuthorization | _OAuthError
)
_token_poll_ta: TypeAdapter[_TokenResponse | _OAuthError] = TypeAdapter(_TokenResponse | _OAuthError)
_token_response_ta = TypeAdapter(_TokenResponse)
_jwt_account_ta = TypeAdapter(_JwtAccountClaims)


def _account_id_from_token(token: str | None) -> str | None:
    if not token:
        return None
    claims = jwt_claims(token, _jwt_account_ta)
    if claims is None:
        return None
    return claims.account_id or claims.sub


def _credentials_from_token_response(
    data: _TokenResponse, *, fallback_refresh_token: str | None = None
) -> XCredentials:
    refresh_token = data.refresh_token or fallback_refresh_token
    if not refresh_token:
        raise CredentialsRefreshError(
            "Token endpoint response omitted `refresh_token`.", PROVIDER_NAME
        )
    expires_at = (time.time() + data.expires_in) if data.expires_in else None
    account_id = _account_id_from_token(data.id_token) or _account_id_from_token(data.access_token)
    return XCredentials(
        access_token=data.access_token,
        refresh_token=refresh_token,
        id_token=data.id_token,
        account_id=account_id,
        token_type=data.token_type,
        scope=data.scope,
        expires_at=expires_at,
    )


async def refresh_credentials(
    credentials: XCredentials,
    *,
    http_client: httpx2.AsyncClient | None = None,
    client_id: str | None = None,
    token_url: str | None = None,
) -> XCredentials:
    """Exchange `credentials.refresh_token` for a fresh set of `XCredentials`."""
    settings = XProviderSettings() if (token_url is None or client_id is None) else None
    resolved_token_url = token_url or f"{settings.auth_url}/oauth2/token"  # type: ignore[union-attr]
    resolved_client_id = client_id or settings.client_id  # type: ignore[union-attr]
    data = await post_token_request(
        resolved_token_url,
        {
            "grant_type": "refresh_token",
            "refresh_token": credentials.refresh_token,
            "client_id": resolved_client_id,
        },
        _token_response_ta,
        provider_name=PROVIDER_NAME,
        http_client=http_client,
    )
    return _credentials_from_token_response(data, fallback_refresh_token=credentials.refresh_token)


class XOAuthFlow:
    """RFC 8628 OAuth 2.0 Device Authorization flow for SpaceXSI / xAI (`auth.x.ai`).

    Construction performs no I/O:
      1. `challenge = await flow.start()` (discovers endpoints + requests device code)
      2. Display `challenge.user_code` and `challenge.verification_uri`
      3. `creds = await flow.wait_for_authorization()` (polls until approved or expired)
    """

    def __init__(
        self,
        *,
        client_id: str | None = None,
        scope: str | None = None,
        issuer: str | None = None,
        device_url: str | None = None,
        token_url: str | None = None,
        http_client: httpx2.AsyncClient | None = None,
    ) -> None:
        settings = XProviderSettings()
        self._client_id = (client_id or settings.client_id).strip()
        if not self._client_id:
            raise UserError("`client_id` must be a non-empty OAuth client ID.")
        self._scope = scope if scope is not None else settings.scope
        self._issuer = (issuer or settings.auth_url).rstrip("/")
        self._device_url = device_url
        self._token_url = token_url
        self._http_client = http_client
        self._authorization: tuple[XDeviceAuthorization, float] | None = None

    @property
    def token_url(self) -> str:
        return self._token_url or f"{self._issuer}/oauth2/token"

    async def _discover_endpoints(self, client: httpx2.AsyncClient) -> tuple[str, str]:
        """Query OIDC discovery once when explicit endpoints weren't passed; fall back to defaults."""
        if self._device_url and self._token_url:
            return self._device_url, self._token_url
        device_url = self._device_url or f"{self._issuer}/oauth2/device/code"
        token_url = self._token_url or f"{self._issuer}/oauth2/token"
        try:
            resp = await client.get(
                f"{self._issuer}/.well-known/openid-configuration",
                headers={"Accept": "application/json"},
            )
            if resp.status_code == 200:
                meta = _discovery_ta.validate_json(resp.content)
                if not self._device_url and meta.device_authorization_endpoint:
                    device_url = meta.device_authorization_endpoint
                if not self._token_url and meta.token_endpoint:
                    token_url = meta.token_endpoint
        except Exception:
            # Best-effort discovery; fall back to standard xAI OAuth endpoints.
            pass
        self._device_url = device_url
        self._token_url = token_url
        return device_url, token_url

    async def start(self) -> XDeviceAuthorization:
        """Request a device code challenge from xAI's authorization server."""
        self._authorization = None
        async with managed_async_http_client(self._http_client) as client:
            device_url, _ = await self._discover_endpoints(client)
            response = await client.post(
                device_url,
                data={"client_id": self._client_id, "scope": self._scope},
                headers={"Accept": "application/json"},
            )
        received_at = monotonic()
        if response.status_code >= 400:
            raise UserError(
                f"xAI device authorization failed (HTTP {response.status_code}): {response.text[:200]}"
            )
        try:
            result = _device_response_ta.validate_json(response.content)
        except ValidationError as exc:
            raise UserError("xAI returned an invalid device authorization response.") from exc
        if isinstance(result, _OAuthError):
            detail = result.error_description or result.error
            raise UserError(f"xAI device authorization failed: {detail}")
        self._authorization = (result, received_at + result.expires_in)
        return result

    async def wait_for_authorization(self) -> XCredentials:
        """Poll the token endpoint until the user approves, denies, or the code expires."""
        if self._authorization is None:
            raise UserError("Call `start()` before `wait_for_authorization()`.")
        challenge, deadline = self._authorization
        self._authorization = None
        interval = challenge.interval

        try:
            with anyio.fail_after(max(0.0, deadline - monotonic())):
                async with managed_async_http_client(self._http_client) as client:
                    while True:
                        await anyio.sleep(interval)
                        response = await client.post(
                            self.token_url,
                            data={
                                "client_id": self._client_id,
                                "device_code": challenge.device_code,
                                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                            },
                            headers={"Accept": "application/json"},
                        )
                        try:
                            result = _token_poll_ta.validate_json(response.content)
                        except ValidationError as exc:
                            raise UserError(
                                f"xAI token endpoint returned an invalid response (HTTP {response.status_code})."
                            ) from exc

                        if isinstance(result, _TokenResponse):
                            return _credentials_from_token_response(result)

                        if result.error == "authorization_pending":
                            continue
                        if result.error == "slow_down":
                            interval += 5
                            continue
                        if result.error == "expired_token":
                            raise UserError(
                                "The X login code expired before authorization completed. Try again."
                            )
                        if result.error == "access_denied":
                            raise UserError("The X login was cancelled or denied.")
                        detail = result.error_description or result.error
                        raise UserError(f"xAI OAuth login failed: {detail}")
        except TimeoutError:
            raise UserError(
                "The X login code expired before authorization completed. Try again."
            ) from None


class StoredXCredentialSource:
    """`OAuthCredentialSource` backed by Ara's `JsonCredentialStore`."""

    def __init__(
        self,
        *,
        profile: str | None = None,
        store: JsonCredentialStore | None = None,
    ) -> None:
        self._account = account_name(profile)
        self._store = store or JsonCredentialStore()

    @property
    def account(self) -> str:
        return self._account

    async def load(self) -> XCredentials:
        try:
            creds = await anyio.to_thread.run_sync(
                self._store.load_model, self._account, _credentials_ta
            )
        except ValidationError as exc:
            raise UserError(
                f"Stored `{PROVIDER_NAME}` credentials are malformed. "
                f"Run `/login {PROVIDER_NAME}` or `uv run ara login {PROVIDER_NAME}` to sign in again."
            ) from exc
        if creds is None:
            raise UserError(
                f"Not signed in to `{self._account}`. "
                f"Run `/login {self._account}` in Pax or `uv run ara login {self._account}` first."
            )
        return creds

    async def save(self, credentials: XCredentials) -> None:
        await anyio.to_thread.run_sync(
            self._store.save_model, self._account, credentials, _credentials_ta
        )


async def login_interactive(
    *,
    profile: str | None = None,
    console: Console | None = None,
    store: JsonCredentialStore | None = None,
    open_browser_tab: bool = True,
) -> str:
    """Run the interactive device-code login flow and persist credentials."""
    out = console or Console()
    target = account_name(profile)
    flow = XOAuthFlow()

    out.print(f"[bold cyan]Starting OAuth sign-in for {target} (The X Subscription)...[/bold cyan]")
    challenge = await flow.start()
    url = challenge.verification_uri_complete or challenge.verification_uri

    out.print(f"Open: [link={url}]{url}[/link]")
    out.print(f"Code: [bold yellow]{challenge.user_code}[/bold yellow]")
    if open_browser_tab:
        try:
            webbrowser.open(url)
        except Exception:
            pass

    out.print("[dim]Waiting for browser authorization...[/dim]")
    creds = await flow.wait_for_authorization()

    source = StoredXCredentialSource(profile=profile, store=store)
    await source.save(creds)
    return f"Signed in to {target} (The X Subscription)."
