"""Tests for shared provider utilities (`_http.py`, `_storage.py`)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx2
import pytest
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


def test_credential_store_falls_back_when_keyring_unimportable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    monkeypatch.setitem(sys.modules, "keyring", None)
    monkeypatch.setitem(sys.modules, "keyring.errors", None)

    store = JsonCredentialStore(fallback_dir=tmp_path, use_keyring=True)
    assert store.load_json("chatgpt") is None

    store.save_json("chatgpt", {"token": "abc"})
    assert store.has("chatgpt")
    assert store.load_json("chatgpt") == {"token": "abc"}

    cred_file = tmp_path / "credentials-chatgpt.json"
    assert cred_file.is_file()
    assert (cred_file.stat().st_mode & 0o777) == 0o600

    store.delete("chatgpt")
    assert not store.has("chatgpt")
    assert not cred_file.exists()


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


@pytest.mark.anyio
@pytest.mark.parametrize("provider_name", ["claude", "google-ai"])
async def test_provider_cold_start_only_on_connect_and_restart(tmp_path, monkeypatch, provider_name) -> None:
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from pydantic_ai.models import ModelRequestParameters

    from ara.settings import TelemetrySettings
    from ara.telemetry import configure_telemetry, shutdown_telemetry, start_active_span

    class Bridge:
        server_name = "ara"
        url = "http://127.0.0.1:1234/mcp"
        headers = {"Authorization": "Bearer mock-secret"}
        mcp_http_config = {"type": "http", "url": url, "headers": headers}

        def __init__(self, **kwargs):
            pass

        async def start(self):
            pass

        async def stop(self):
            pass

        def sync_tools(self, tools):
            pass

        def cancel_pending(self, message):
            pass

        def mcp_tool_prefix(self):
            return "mcp__ara__"

    provider = SimpleNamespace(
        binary=SimpleNamespace(path=tmp_path / "binary"), effort=None, disable_telemetry=False,
    )
    kwargs = {"messages": [], "model_request_parameters": ModelRequestParameters()}
    if provider_name == "claude":
        pytest.importorskip("claude_agent_sdk")
        from ara.providers.claude import model

        class Client:
            def __init__(self, **kwargs):
                pass

            async def connect(self):
                pass

            async def disconnect(self):
                pass

        monkeypatch.setattr(model, "FastMCPToolBridge", Bridge)
        monkeypatch.setattr(model, "ClaudeSDKClient", Client)
        session = model._ClaudeSession(model_name="claude-test", provider=provider)
        kwargs["model_settings"] = None
        expected = ["bridge_start", "sdk_connect"]
    else:
        pytest.importorskip("acp")
        from ara.providers.google_ai import model

        class Connection:
            async def initialize(self, **kwargs):
                pass

            async def new_session(self, **kwargs):
                return SimpleNamespace(session_id="session", config_options=[])

        @asynccontextmanager
        async def spawn(*args, **kwargs):
            yield Connection(), None

        monkeypatch.setattr(model, "FastMCPToolBridge", Bridge)
        monkeypatch.setattr(model.acp, "spawn_agent_process", spawn)
        session = model._AntigravityACPSession(model_name="google-test", provider=provider)
        expected = ["bridge_start", "process_spawn", "initialize", "new_session"]

    exporter = InMemorySpanExporter()
    configure_telemetry(
        settings=TelemetrySettings(enabled=False, log_file=tmp_path / "ara.jsonl"),
        span_processor=SimpleSpanProcessor(exporter),
    )
    try:
        with start_active_span("parent") as parent:
            assert await session.ensure_connected(instructions="initial", **kwargs)
            assert not await session.ensure_connected(instructions="initial", **kwargs)
            assert await session.ensure_connected(instructions="changed", **kwargs)
        starts = [span for span in exporter.get_finished_spans() if span.name == "ara.provider.cold_start"]
        assert [span.attributes["ara.provider.restart"] for span in starts] == [False, True]
        for span in starts:
            assert span.parent.span_id == parent.get_span_context().span_id
            assert span.attributes["ara.provider"] == provider_name
            assert span.attributes["ara.bridge.start_ms"] >= 0
            assert [event.name for event in span.events] == expected
            assert all(event.attributes["ara.elapsed_ms"] >= 0 for event in span.events)
            assert "mock-secret" not in repr(span.attributes)
    finally:
        await session.reset()
        shutdown_telemetry()


def test_chatgpt_pua_markup_strip_and_stream_sanitizer() -> None:
    from ara.providers.chatgpt.model import (
        _ChatGPTPuaStreamSanitizer,
        strip_chatgpt_pua_markup,
    )

    sample = (
        "He led by **2,284,967 votes**. "
        "\ue200cite\ue202turn683969view2\ue202turn625332view0\ue201\n"
        "In \ue200entity\ue202[\"location\",\"Pennsylvania\",\"US\"]\ue201, "
        "\ue203Electoral College\ue204 votes decided it."
        "\ue200filecite\ue202turn1file0\ue201"
    )
    expected = (
        "He led by **2,284,967 votes**. \n"
        "In Pennsylvania, Electoral College votes decided it."
    )
    assert strip_chatgpt_pua_markup(sample) == expected

    # Incremental streaming across 1-character chunks must match batch output identically.
    sanitizer = _ChatGPTPuaStreamSanitizer()
    streamed = "".join(sanitizer.feed(ch) for ch in sample)
    sanitizer.flush()
    assert streamed == expected

    # Unclosed PUA tag at end of line or EOF is dropped without swallowing the next line.
    unclosed = "Line 1 \ue200cite\ue202turn0view0\nLine 2 \ue200cite\ue202turn1"
    assert strip_chatgpt_pua_markup(unclosed) == "Line 1 \nLine 2 "
    sanitizer2 = _ChatGPTPuaStreamSanitizer()
    assert "".join(sanitizer2.feed(ch) for ch in unclosed) == "Line 1 \nLine 2 "
    sanitizer2.flush()


@pytest.mark.anyio
async def test_chatgpt_sanitizing_response_event_stream() -> None:
    pytest.importorskip("openai")
    from openai.types import responses as openai_responses

    from ara.providers.chatgpt.model import _SanitizingResponseEventStream

    raw_events = [
        openai_responses.ResponseTextDeltaEvent(
            type="response.output_text.delta",
            item_id="msg_1",
            output_index=0,
            content_index=0,
            delta="Result: 312. ",
            logprobs=[],
            sequence_number=1,
        ),
        openai_responses.ResponseTextDeltaEvent(
            type="response.output_text.delta",
            item_id="msg_1",
            output_index=0,
            content_index=0,
            delta="\ue200cite\ue202turn683969",
            logprobs=[],
            sequence_number=2,
        ),
        openai_responses.ResponseTextDeltaEvent(
            type="response.output_text.delta",
            item_id="msg_1",
            output_index=0,
            content_index=0,
            delta="view2\ue201 Done.",
            logprobs=[],
            sequence_number=3,
        ),
        openai_responses.ResponseTextDoneEvent(
            type="response.output_text.done",
            item_id="msg_1",
            output_index=0,
            content_index=0,
            text="Result: 312. \ue200cite\ue202turn683969view2\ue201 Done.",
            logprobs=[],
            sequence_number=4,
        ),
    ]

    class _FakeStream:
        def __aiter__(self):
            async def _gen():
                for ev in raw_events:
                    yield ev

            return _gen()

    out = [ev async for ev in _SanitizingResponseEventStream(_FakeStream())]
    deltas = [ev.delta for ev in out if isinstance(ev, openai_responses.ResponseTextDeltaEvent)]
    done = [ev.text for ev in out if isinstance(ev, openai_responses.ResponseTextDoneEvent)]
    assert "".join(deltas) == "Result: 312.  Done."
    assert done == ["Result: 312.  Done."]
    assert len(deltas) == 2  # pure-citation middle delta skipped completely
