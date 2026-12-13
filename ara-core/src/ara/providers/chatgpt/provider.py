"""Pydantic AI `Provider` exposing ChatGPT subscription models under the `chatgpt:` prefix.

Subclasses `OpenAICodexProvider` directly—reusing all of Pydantic AI's PKCE OAuth,
single-flight token refresh, and Codex Responses wire dialect—while changing the
provider name from `openai-codex` to `chatgpt` so `/model`, Ara's status footer, and
telemetry/reporting metrics display `chatgpt:<model>`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic_ai.profiles import ModelProfile, merge_profile
from pydantic_ai.providers import AsyncHTTPClient
from pydantic_ai.providers.openai_codex import (
    OpenAICodexCredentials,
    OpenAICodexCredentialSource,
    OpenAICodexProvider,
)

from ara.providers import lookup_context_window
from ara.providers.chatgpt.auth import PROVIDER_NAME, ChatGPTCredentialSource

if TYPE_CHECKING:
    from openai import AsyncOpenAI


class ChatGPTProvider(OpenAICodexProvider):
    """OpenAI Codex subscription provider branded as `chatgpt`."""

    @property
    def name(self) -> str:
        # Renders `chatgpt:<model>` in Ara and keeps telemetry distinct from `openai:` / `openai-codex:`.
        return PROVIDER_NAME

    @staticmethod
    def model_profile(model_name: str) -> ModelProfile | None:
        base = OpenAICodexProvider.model_profile(model_name)
        override = ModelProfile(
            # `ChatGPTModel.supported_native_tools()` excludes `ImageGenerationTool`
            # (unsupported on the Codex backend), so reject `allow_image_output` upfront.
            supports_image_output=False,
        )
        window = lookup_context_window("openai", model_name)
        if window is not None:
            override["context_window"] = window
        return merge_profile(base, override)

    def __init__(
        self,
        credentials: OpenAICodexCredentials | None = None,
        *,
        credential_source: OpenAICodexCredentialSource | None = None,
        profile: str | None = None,
        base_url: str | None = None,
        openai_client: AsyncOpenAI | None = None,
        http_client: AsyncHTTPClient | None = None,
    ) -> None:
        if openai_client is None and credentials is None and credential_source is None:
            credential_source = ChatGPTCredentialSource(profile=profile)
        super().__init__(
            credentials,
            credential_source=credential_source,
            base_url=base_url,
            openai_client=openai_client,
            http_client=http_client,
        )
