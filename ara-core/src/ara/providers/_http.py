"""Shared `httpx2` client factory for Ara providers.

Centralizes timeouts, headers, and connection-lifecycle handling so every HTTP
call in Ara uses `httpx2` consistently (matching `pydantic-ai-slim`,
`pydantic-ai-harness`, and `openai>=3`). Only imported lazily by providers that
require HTTP access so core CLI commands stay fast and optional-extra free.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager

import httpx2

DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_CONNECT_TIMEOUT_SECONDS = 5.0


def create_async_http_client(
    *,
    timeout: float | httpx2.Timeout | None = DEFAULT_TIMEOUT_SECONDS,
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT_SECONDS,
    headers: Mapping[str, str] | None = None,
    transport: httpx2.AsyncBaseTransport | None = None,
    auth: httpx2.Auth | None = None,
) -> httpx2.AsyncClient:
    """Create a configured `httpx2.AsyncClient` with standard Ara timeouts."""
    return httpx2.AsyncClient(
        timeout=timeout if isinstance(timeout, httpx2.Timeout) else httpx2.Timeout(timeout, connect=connect_timeout),
        headers=dict(headers) if headers else None,
        transport=transport,
        auth=auth,
    )


@asynccontextmanager
async def managed_async_http_client(
    existing: httpx2.AsyncClient | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT_SECONDS,
    headers: Mapping[str, str] | None = None,
) -> AsyncGenerator[httpx2.AsyncClient]:
    """Yield `existing` unchanged if provided, otherwise manage a fresh `httpx2.AsyncClient`."""
    if existing is not None:
        yield existing
        return
    async with create_async_http_client(
        timeout=timeout,
        connect_timeout=connect_timeout,
        headers=headers,
    ) as client:
        yield client
