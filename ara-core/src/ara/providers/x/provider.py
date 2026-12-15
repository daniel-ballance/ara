"""Pydantic AI `Provider` for SpaceXSI / xAI Grok models via The X Subscription.

Modeled directly on `pydantic_ai.providers.openai_codex.OpenAICodexProvider`:
- Subclasses `OAuthCredentialsProvider[XCredentials]` so we inherit single-flight
  401 refresh-and-replay, HTTPS-origin-only header injection, and multi-process
  refresh-token safety.
- Reports `name == 'x'` (keeping telemetry/metrics distinct from `xai:`) while
  using `canonical_system == 'xai'` and `grok_model_profile` for Grok model
  capabilities (reasoning effort, sealed system blocks, etc.).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, cast

import httpx2

from pydantic_ai.profiles import ModelProfile, merge_profile
from pydantic_ai.profiles.grok import grok_model_profile
from pydantic_ai.profiles.openai import (
    OpenAIJsonSchemaTransformer,
    OpenAIModelProfile,
    OpenAIReasoningEffort,
)
# SHIM(pydantic-ai): Subclass Pydantic AI's internal `OAuthCredentialsProvider`.
# Remove when: `pydantic_ai.providers` exports `OAuthCredentialsProvider` publicly.
from pydantic_ai.providers import AsyncHTTPClient
from pydantic_ai.providers._oauth_provider import OAuthCredentialsProvider, jwt_expires_at

from ara.providers import lookup_context_window
from ara.providers.x.auth import (
    PROVIDER_NAME,
    StoredXCredentialSource,
    XCredentials,
    XCredentialSource,
    refresh_credentials,
)
from ara.settings import XProviderSettings

if TYPE_CHECKING:
    from openai import AsyncOpenAI

_PROACTIVE_REFRESH_BUFFER = timedelta(seconds=30)


class XProvider(OAuthCredentialsProvider[XCredentials]):
    """OAuth-authenticated provider for SpaceXSI / xAI Grok subscription access."""

    @property
    def name(self) -> str:
        # Keeps OpenTelemetry `gen_ai.system` and `model_id` (`x:grok-4.7`) distinct from `xai:`.
        return PROVIDER_NAME

    @property
    def canonical_system(self) -> str:
        # Allows cross-compatible Grok reasoning/history handling with `xai`.
        return "xai"

    @property
    def base_url(self) -> str:
        return self._base_url

    @staticmethod
    def model_profile(model_name: str) -> ModelProfile | None:
        # Layer xAI's `/v1/responses` wire dialect onto `grok_model_profile`
        # without inheriting OpenAI first-party flags (batch API, `additional_tools`,
        # native `tool_search`, inline system prompts, or OpenAI reasoning efforts).
        grok_profile = grok_model_profile(model_name)
        grok_efforts = frozenset(
            cast(
                frozenset[OpenAIReasoningEffort],
                grok_profile.get("grok_reasoning_efforts", frozenset()) if grok_profile else frozenset(),
            )
        )
        unsupported_settings: tuple[str, ...] = ("presence_penalty", "frequency_penalty")
        if not (grok_profile and grok_profile.get("grok_supports_stop_sequences", True)):
            unsupported_settings = (*unsupported_settings, "stop_sequences")

        responses_profile = OpenAIModelProfile(
            json_schema_transformer=OpenAIJsonSchemaTransformer,
            # Keep `openai_supports_reasoning=False` so Grok retains sampling params
            # and never receives OpenAI-only `reasoning.context` fields, while
            # `openai_reasoning_efforts` drives exact effort clamping (`minimal -> low`,
            # `xhigh/max -> high`, `False -> none|low`).
            openai_supports_reasoning=False,
            openai_supports_minimal_reasoning_effort=False,
            openai_supports_reasoning_effort_none="none" in grok_efforts,
            openai_supports_encrypted_reasoning_content=bool(grok_efforts),
            openai_unsupported_model_settings=unsupported_settings,
            openai_supports_batch_api=False,
            openai_supports_input_token_counting=False,
            openai_responses_supports_websocket=False,
            openai_responses_rejects_cut_off_reasoning=False,
            openai_chat_supports_allowed_tools=False,
            # Honor `grok_model_profile`'s `needs_sealed_system_blocks=True` for
            # mid-conversation system blocks instead of OpenAI's inline system role.
            supports_inline_system_prompts=False,
            supports_compaction_on_demand=True,
            compaction_instructions="system_prompt",
            rejects_unpaired_tool_calls=True,
            tool_addition_mode=None,
            tool_deferral_mode=None,
        )
        if grok_efforts:
            responses_profile["openai_reasoning_efforts"] = grok_efforts
        window = lookup_context_window("xai", model_name)
        if window is not None:
            responses_profile["context_window"] = window
        return merge_profile(grok_profile, responses_profile)

    def __init__(
        self,
        credentials: XCredentials | None = None,
        *,
        credential_source: XCredentialSource | None = None,
        profile: str | None = None,
        base_url: str | None = None,
        client_id: str | None = None,
        token_url: str | None = None,
        openai_client: AsyncOpenAI | None = None,
        http_client: AsyncHTTPClient | None = None,
    ) -> None:
        """Create an `XProvider`.

        If neither `credentials`, `credential_source`, nor `openai_client` is
        passed, credentials are loaded lazily from Ara's credential store for
        `x` (or `x@<profile>`).
        """
        if openai_client is None and credentials is None and credential_source is None:
            credential_source = StoredXCredentialSource(profile=profile)
        assert openai_client is None or base_url is None, (
            "Cannot provide both `openai_client` and `base_url`"
        )
        if base_url is None or client_id is None:
            settings = XProviderSettings()
            self._base_url = (base_url or settings.base_url).rstrip("/")
            self._client_id = client_id or settings.client_id
        else:
            self._base_url = base_url.rstrip("/")
            self._client_id = client_id
        self._token_url = token_url
        super().__init__(
            credentials,
            credential_source=credential_source,
            openai_client=openai_client,
            http_client=http_client,
        )

    def _auth_headers(self, credentials: XCredentials) -> dict[str, str]:
        return {"Authorization": f"Bearer {credentials.access_token}"}

    def _is_stale(self) -> bool:
        # Check JWT `exp` first; fall back to `expires_at` recorded from `expires_in`
        # so proactive refresh also works if xAI issues opaque access tokens.
        expires_at = (
            jwt_expires_at(self.credentials.access_token) or self.credentials.expires_at_datetime
        )
        return expires_at is not None and datetime.now(UTC) >= expires_at - _PROACTIVE_REFRESH_BUFFER

    async def _refresh_grant(
        self, credentials: XCredentials, http_client: httpx2.AsyncClient
    ) -> XCredentials:
        return await refresh_credentials(
            credentials,
            http_client=http_client,
            client_id=self._client_id,
            token_url=self._token_url,
        )
