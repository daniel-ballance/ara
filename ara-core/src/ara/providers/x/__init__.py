"""SpaceXSI / xAI ("The X Subscription") OAuth provider (`x:<model>`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ara.providers.x.auth import (
    DEFAULT_AUTH_ISSUER,
    DEFAULT_BASE_URL,
    DEFAULT_CLIENT_ID,
    DEFAULT_SCOPE,
    PROVIDER_NAME,
    StoredXCredentialSource,
    XCredentials,
    XCredentialSource,
    XDeviceAuthorization,
    XOAuthFlow,
    account_name,
    login_interactive,
    refresh_credentials,
)
from ara.providers.x.model import DEFAULT_MODELS, XModel, discover_models
from ara.providers.x.provider import XProvider

if TYPE_CHECKING:
    from pydantic_ai.settings import ModelSettings

__all__ = (
    "DEFAULT_AUTH_ISSUER",
    "DEFAULT_BASE_URL",
    "DEFAULT_CLIENT_ID",
    "DEFAULT_MODELS",
    "DEFAULT_SCOPE",
    "PROVIDER_NAME",
    "StoredXCredentialSource",
    "XCredentialSource",
    "XCredentials",
    "XDeviceAuthorization",
    "XModel",
    "XOAuthFlow",
    "XProvider",
    "account_name",
    "build_model",
    "discover_models",
    "login_interactive",
    "refresh_credentials",
)

# Cache one `XProvider` per account (`x`, `x@work`, ...) so rotated tokens and
# the single-flight refresh lock are shared across turns in a session.
_PROVIDERS: dict[str, XProvider] = {}


def build_model(
    model_name: str,
    *,
    profile: str | None = None,
    settings: ModelSettings | None = None,
) -> XModel:
    """Build an `XModel` for `model_name`, reusing the cached `XProvider` for `profile`."""
    key = account_name(profile)
    provider = _PROVIDERS.get(key)
    if provider is None:
        provider = XProvider(profile=profile)
        _PROVIDERS[key] = provider
    return XModel(model_name, provider=provider, settings=settings)
