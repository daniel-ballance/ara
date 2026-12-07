"""Typed environment settings injected by `ProjectHub` into child bot worker processes."""

from __future__ import annotations

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class BotWorkerSettings(BaseSettings):
    """Per-worker bot identity & Hub peer-bus connection (`ARA_BOT_*`)."""

    model_config = SettingsConfigDict(
        env_prefix="ARA_BOT_",
        extra="ignore",
        populate_by_name=True,
    )

    id: str | None = None
    handle: str | None = None
    hub_peers_url: str | None = None
    hub_peers_token: SecretStr | None = None
    hub_peers_auth_token: SecretStr | None = None
