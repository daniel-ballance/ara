"""Tests for shared provider utilities (`_http.py`, `_storage.py`)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx2
from pydantic import TypeAdapter

from ara.providers._http import create_async_http_client, managed_async_http_client
from ara.providers._storage import JsonCredentialStore
from ara.providers.x.auth import XCredentials


def test_httpx2_client_factory_and_context_manager() -> None:
    client = create_async_http_client(timeout=12.0, connect_timeout=3.0)
    assert isinstance(client, httpx2.AsyncClient)

    async def _check() -> None:
        async with managed_async_http_client(client) as yielded:
            assert yielded is client
        async with managed_async_http_client() as fresh:
            assert isinstance(fresh, httpx2.AsyncClient)
            assert fresh is not client

    asyncio.run(_check())


def test_credential_store_pydantic_round_trip(tmp_path: Path) -> None:
    store = JsonCredentialStore(fallback_dir=tmp_path, use_keyring=False)
    adapter = TypeAdapter(XCredentials)
    creds = XCredentials(access_token="acc", refresh_token="ref", expires_at=1234.5)

    store.save_model("x", creds, adapter)
    assert store.has("x")
    assert store.load_model("x", adapter) == creds

    raw = store.load_json("x")
    assert raw is not None and raw["access_token"] == "acc"

    cred_file = tmp_path / "credentials-x.json"
    assert (cred_file.stat().st_mode & 0o777) == 0o600

    store.delete("x")
    assert not store.has("x")


def test_chatgpt_discover_models_parses_catalog_and_falls_back() -> None:
    from ara.providers.chatgpt.model import DEFAULT_MODELS, discover_models

    class _FakeClient:
        def __init__(self, payload: bytes | Exception) -> None:
            self._payload = payload

        def with_options(self, **_kwargs: object) -> _FakeClient:
            return self

        async def get(self, _path: str, **_kwargs: object) -> bytes:
            if isinstance(self._payload, Exception):
                raise self._payload
            return self._payload

    class _FakeProvider:
        def __init__(self, payload: bytes | Exception) -> None:
            self.client = _FakeClient(payload)

    catalog_bytes = (
        b'{"models": ['
        b'{"slug": "gpt-6.2-sol", "visibility": "list"},'
        b'{"slug": "internal-hidden", "visibility": "hide"},'
        b'{"slug": "gpt-6.2-astra"}'
        b"]}"
    )
    found = asyncio.run(discover_models(_FakeProvider(catalog_bytes)))  # type: ignore[arg-type]
    assert found == ["gpt-6.2-sol", "gpt-6.2-astra"]

    fallback = asyncio.run(discover_models(_FakeProvider(RuntimeError("offline"))))  # type: ignore[arg-type]
    assert fallback == list(DEFAULT_MODELS)
