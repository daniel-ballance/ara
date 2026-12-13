"""Tests for shared provider utilities (`_storage.py`, display names) and provider adapters."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from pydantic import TypeAdapter

from ara.providers._storage import JsonCredentialStore
from ara.providers.x.auth import XCredentials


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
    import openai

    from ara.providers.chatgpt.model import DEFAULT_MODELS, discover_models

    requests: list[object] = []

    class _FakeClient:
        def __init__(self, payload: bytes | Exception) -> None:
            self._payload = payload

        def with_options(self, **_kwargs: object) -> _FakeClient:
            return self

        async def get(self, _path: str, **_kwargs: object) -> bytes:
            requests.append(_kwargs.get("options"))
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
    assert requests == [{"params": {"client_version": openai.__version__}}]
    assert found == ["gpt-6.2-sol", "gpt-6.2-astra"]

    empty = asyncio.run(discover_models(_FakeProvider(b'{"models":[]}')))  # type: ignore[arg-type]
    assert empty == list(DEFAULT_MODELS)
    assert "gpt-6.3-astra" in empty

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
        from ara.providers.claude import session as claude_session

        class Client:
            def __init__(self, **kwargs):
                pass

            async def connect(self):
                pass

            async def disconnect(self):
                pass

        monkeypatch.setattr(claude_session, "FastMCPToolBridge", Bridge)
        monkeypatch.setattr(claude_session, "ClaudeSDKClient", Client)
        session = claude_session.ClaudeSession(model_name="claude-test", provider=provider)
        kwargs["model_settings"] = None
        expected = ["bridge_start", "sdk_connect"]
    else:
        pytest.importorskip("acp")
        from ara.providers.google_ai import session as acp_session

        api_keys = ("GEMINI_API_KEY", "GOOGLE_API_KEY")
        for key in api_keys:
            monkeypatch.setenv(key, "mock-api-key")

        class Connection:
            async def initialize(self, **kwargs):
                pass

            async def new_session(self, **kwargs):
                return SimpleNamespace(session_id="session", config_options=[])

        @asynccontextmanager
        async def spawn(*args, env, **kwargs):
            assert all(key not in env for key in api_keys)
            assert all(os.environ[key] == "mock-api-key" for key in api_keys)
            yield Connection(), None

        monkeypatch.setattr(acp_session, "FastMCPToolBridge", Bridge)
        monkeypatch.setattr(acp_session.acp, "spawn_agent_process", spawn)
        session = acp_session.AntigravityACPSession(model_name="google-test", provider=provider)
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


def test_model_display_names_prefer_provider_labels_with_smart_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """`format_model_display_name` prefers provider-supplied labels and formats slugs cleanly."""
    from ara import providers

    monkeypatch.setattr(providers, "_MODEL_DISPLAY_NAMES", {})
    fmt = providers.format_model_display_name
    assert fmt("chatgpt:gpt-6.1-terra") == "GPT-6.1 Terra (ChatGPT)"
    assert fmt("chatgpt@work:gpt-6.2-sol") == "GPT-6.2 Sol (ChatGPT · work)"
    assert fmt("claude:claude-opus-5-5") == "Opus 5.5 (Claude)"
    assert fmt("google-ai:gemini-4-neon") == "Gemini 4 Neon (Google AI)"
    assert fmt("x:grok-4-7") == "Grok 4.7 (xAI)"

    # Provider-supplied catalog names take precedence when present.
    providers.register_model_display_names("google-ai", {"gemini-4-neon": "Gemini 4 Neon Preview"})
    assert fmt("google-ai:gemini-4-neon") == "Gemini 4 Neon Preview (Google AI)"
    # Redundant `Claude ` prefix is trimmed when the `(Claude)` badge is appended.
    providers.register_model_display_names("claude", {"claude-opus-5-5": "Claude Opus 5.5"})
    assert fmt("claude:claude-opus-5-5") == "Opus 5.5 (Claude)"
    # Raw lowercase slug echoes from a catalog still fall back to smart formatting.
    providers.register_model_display_names("chatgpt", {"gpt-6.1-terra": "gpt-6.1-terra"})
    assert fmt("chatgpt:gpt-6.1-terra") == "GPT-6.1 Terra (ChatGPT)"


def test_subscription_providers_stay_isolated_from_metered_api_names() -> None:
    """Every subscription provider uses its distinct name and Model.system (never metered API IDs)."""
    from openai import AsyncOpenAI
    from ara.providers.chatgpt.model import ChatGPTModel
    from ara.providers.chatgpt.provider import ChatGPTProvider
    from ara.providers.claude.model import ClaudeModel
    from ara.providers.claude.provider import ClaudeProvider
    from ara.providers.google_ai.model import GoogleAIModel
    from ara.providers.google_ai.provider import GoogleAIProvider
    from ara.providers.x.model import XModel
    from ara.providers.x.provider import XProvider

    metered_names = {"openai", "openai-codex", "xai", "anthropic", "google", "google-gla"}
    dummy_openai = AsyncOpenAI(api_key="test-token")
    cases = [
        ("chatgpt", ChatGPTProvider(openai_client=dummy_openai), ChatGPTModel),
        ("x", XProvider(openai_client=dummy_openai), XModel),
        ("claude", ClaudeProvider(), ClaudeModel),
        ("google-ai", GoogleAIProvider(), GoogleAIModel),
    ]
    for expected_name, provider, model_cls in cases:
        assert provider.name == expected_name
        assert provider.name not in metered_names
        model = model_cls("test-model", provider=provider)
        assert model.system == expected_name
        assert model.system not in metered_names


def test_claude_and_google_ai_env_isolation_never_mutates_parent_environ(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Subscription providers unconditionally mask/strip API-key env vars without mutating os.environ."""
    from ara.providers.claude.auth import sdk_env as claude_sdk_env
    from ara.providers.claude.auth import subprocess_env as claude_subprocess_env
    from ara.providers.google_ai.auth import subprocess_env as google_subprocess_env

    secrets = {
        "ANTHROPIC_API_KEY": "sk-ant-parent",
        "ANTHROPIC_AUTH_TOKEN": "tok-ant-parent",
        "GEMINI_API_KEY": "gem-parent",
        "GOOGLE_API_KEY": "goog-parent",
    }
    for key, val in secrets.items():
        monkeypatch.setenv(key, val)

    c_sdk = claude_sdk_env()
    assert c_sdk["ANTHROPIC_API_KEY"] == ""
    assert c_sdk["ANTHROPIC_AUTH_TOKEN"] == ""

    c_sub = claude_subprocess_env()
    assert "ANTHROPIC_API_KEY" not in c_sub
    assert "ANTHROPIC_AUTH_TOKEN" not in c_sub

    g_sub = google_subprocess_env()
    assert "GEMINI_API_KEY" not in g_sub
    assert "GOOGLE_API_KEY" not in g_sub

    for key, val in secrets.items():
        assert os.environ[key] == val


def test_custom_providers_resolve_context_window_via_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every custom provider model_profile() populates context_window from lookup_context_window()."""
    from ara.providers.chatgpt import provider as chatgpt_mod
    from ara.providers.claude import provider as claude_mod
    from ara.providers.google_ai import provider as google_mod
    from ara.providers.x import provider as x_mod

    for mod, cls, expected_canon, sample_model in (
        (chatgpt_mod, chatgpt_mod.ChatGPTProvider, "openai", "gpt-5"),
        (x_mod, x_mod.XProvider, "xai", "grok-4"),
        (claude_mod, claude_mod.ClaudeProvider, "anthropic", "claude-sonnet-4-5"),
        (google_mod, google_mod.GoogleAIProvider, "google", "gemini-2.5-pro"),
    ):
        calls: list[tuple[str, str]] = []

        def fake_lookup(canon: str, model_name: str, *, _calls=calls) -> int:
            _calls.append((canon, model_name))
            return 321_000

        monkeypatch.setattr(mod, "lookup_context_window", fake_lookup)
        profile = cls.model_profile(sample_model)
        assert calls == [(expected_canon, sample_model)]
        window = profile.get("context_window") if isinstance(profile, dict) else getattr(profile, "context_window", None)
        assert window == 321_000


def test_missing_optional_provider_extra_mentions_uv_sync_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing optional provider packages raise a clear UserError with `uv sync --extra <name>`."""
    import sys
    from pydantic_ai.exceptions import UserError
    from ara.providers import PROVIDERS, resolve_model

    for prefix, spec in PROVIDERS.items():
        pkg = f"ara.providers.{prefix.replace('-', '_')}"
        monkeypatch.setitem(sys.modules, pkg, None)
        with pytest.raises(UserError, match=rf"uv sync --extra {spec.extra}"):
            resolve_model(f"{prefix}:demo-model")


@pytest.mark.anyio
async def test_credential_store_corrupt_json_and_chatgpt_load_error(tmp_path: Path) -> None:
    """`JsonCredentialStore.has()` tolerates corrupt JSON; `ChatGPTCredentialSource.load()` surfaces `UserError`."""
    from pydantic_ai.exceptions import UserError
    from ara.providers.chatgpt.auth import ChatGPTCredentialSource

    store = JsonCredentialStore(fallback_dir=tmp_path, use_keyring=False)
    (tmp_path / "credentials-x.json").write_text("{corrupt", encoding="utf-8")
    assert not store.has("x")

    (tmp_path / "credentials-chatgpt.json").write_text('{"access_token": 123}', encoding="utf-8")
    source = ChatGPTCredentialSource(store=store)
    with pytest.raises(UserError, match="malformed"):
        await source.load()


@pytest.mark.anyio
async def test_chatgpt_sanitizing_stream_close_and_profile() -> None:
    """`_SanitizingResponseEventStream` delegates `close()`/`__aexit__` and `ChatGPTProvider` disables image output."""
    from ara.providers.chatgpt.model import _SanitizingResponseEventStream
    from ara.providers.chatgpt.provider import ChatGPTProvider

    closed = False

    class _ClosableStream:
        def __aiter__(self):
            async def _gen():
                if False:
                    yield None

            return _gen()

        async def close(self) -> None:
            nonlocal closed
            closed = True

    proxy = _SanitizingResponseEventStream(_ClosableStream())
    await proxy.close()
    assert closed

    closed = False
    async with _SanitizingResponseEventStream(_ClosableStream()):
        pass
    assert closed

    profile = ChatGPTProvider.model_profile("gpt-6.2-sol")
    assert profile is not None
    assert profile.get("supports_image_output") is False


def test_x_provider_profile_reasoning_and_native_tool_restrictions() -> None:
    """`XProvider`/`XModel` enforce Grok effort clamping, encrypted reasoning, sealed blocks, and web restrictions."""
    from datetime import UTC, datetime
    from pydantic_ai.models import ModelRequestParameters
    from pydantic_ai.native_tools import WebSearchTool, XSearchTool
    from pydantic_ai.settings import ModelSettings
    from ara.providers.x.model import XModel
    from ara.providers.x.provider import XProvider

    creds = XCredentials(access_token="tok", refresh_token="ref")
    grok47 = XModel("grok-4.7", provider=XProvider(credentials=creds))
    grok43 = XModel("grok-4.3", provider=XProvider(credentials=creds))
    grok_nr = XModel("grok-4.20-non-reasoning", provider=XProvider(credentials=creds))

    assert grok47.tool_addition_mode is None
    assert grok47.tool_deferral_mode is None
    assert grok47.profile.get("supports_inline_system_prompts") is False
    assert grok47.profile.get("needs_sealed_system_blocks") is True
    assert grok47.profile.get("openai_supports_batch_api") is False
    assert grok47.profile.get("openai_supports_input_token_counting") is False
    assert grok47.profile.get("openai_supports_encrypted_reasoning_content") is True
    assert grok_nr.profile.get("openai_supports_encrypted_reasoning_content") is False

    for model, level, expected in (
        (grok47, "minimal", "low"),
        (grok47, "xhigh", "high"),
        (grok47, "max", "high"),
        (grok47, False, "low"),
        (grok43, False, "none"),
        (grok43, "minimal", "low"),
    ):
        settings, params = model.prepare_request(ModelSettings(thinking=level), ModelRequestParameters())
        reasoning = model._translate_thinking(settings or {}, params)
        assert isinstance(reasoning, dict) and reasoning["effort"] == expected
        assert "reasoning.encrypted_content" in model._build_include(settings or {})

    assert grok47.unsupported_native_tool_settings(WebSearchTool(allowed_domains=["x.ai"])) == frozenset()
    assert grok47.unsupported_native_tool_settings(WebSearchTool(blocked_domains=["spam.test"])) == {"blocked_domains"}
    assert grok47.unsupported_native_tool_settings(WebSearchTool(external_web_access=False)) == {"external_web_access"}

    dt = datetime(2026, 6, 1, 12, 30, tzinfo=UTC)
    tools = grok47._get_native_tools(
        ModelRequestParameters(native_tools=[XSearchTool(from_date=dt, enable_image_understanding=True)])
    )
    assert tools == [
        {"type": "x_search", "from_date": "2026-06-01T12:30:00+00:00", "enable_image_understanding": True}
    ]


def test_claude_usage_tracker_settings_and_bridged_profiles() -> None:
    """Claude SSE usage merges cumulatively per pass, thinking maps idiomatically, and bridged profiles stay honest."""
    from ara.providers.claude.events import ClaudeUsageTracker, map_stop_reason, resolve_claude_settings
    from ara.providers.claude.provider import ClaudeProvider
    from ara.providers.google_ai.provider import GoogleAIProvider

    tracker = ClaudeUsageTracker()
    # Same API pass: `message_delta` replaces cumulative totals rather than double-counting.
    tracker.update(1, {"input_tokens": 100, "cache_read_input_tokens": 50, "output_tokens": 3})
    total = tracker.update(
        1,
        {
            "input_tokens": 100,
            "cache_read_input_tokens": 50,
            "output_tokens": 42,
            "output_tokens_details": {"thinking_tokens": 15},
            "server_tool_use": {"web_search_requests": 1},
        },
    )
    assert total.input_tokens == 100
    assert total.cache_read_tokens == 50
    assert total.output_tokens == 42
    assert total.output_reasoning_tokens == 15
    assert total.details == {"thinking_tokens": 15, "web_search_requests": 1}

    # Second API pass inside the same step sums cleanly onto pass 1.
    total2 = tracker.update(2, {"input_tokens": 20, "output_tokens": 10})
    assert total2.input_tokens == 120
    assert total2.output_tokens == 52
    assert map_stop_reason("max_tokens") == "length"
    assert map_stop_reason("refusal") == "content_filter"

    sonnet_profile = ClaudeProvider.model_profile("claude-sonnet-5-5")
    opus_profile = ClaudeProvider.model_profile("claude-opus-5-5")
    gemini_profile = GoogleAIProvider.model_profile("gemini-4-neon")
    assert sonnet_profile is not None and opus_profile is not None and gemini_profile is not None
    for prof in (sonnet_profile, gemini_profile):
        assert prof.get("supports_json_schema_output") is False
        assert prof.get("supports_json_object_output") is False
        assert prof.get("supports_tool_return_schema") is False

    assert resolve_claude_settings({"thinking": "minimal"}, default_effort=None, profile=sonnet_profile) == (
        "low",
        {"type": "adaptive", "display": "summarized"},
    )
    assert resolve_claude_settings(
        {"thinking": "high", "thinking_summary": False}, default_effort=None, profile=sonnet_profile
    ) == ("high", {"type": "adaptive", "display": "omitted"})
    # `claude-opus-5-5` has `thinking_always_enabled=True`: never send `disabled`, drop to low effort.
    assert resolve_claude_settings({"thinking": False}, default_effort=None, profile=opus_profile) == (
        "low",
        {"type": "adaptive"},
    )


def test_google_ai_acp_thinking_usage_stop_reason_and_common_helpers() -> None:
    """ACP thinking resolution, thought tokens, stop reasons, output tools, and `RetryFeedbackPart` work end-to-end."""
    from types import SimpleNamespace
    from pydantic_ai.messages import InstructionPart, ModelRequest, RetryFeedbackPart, RetryInfo, SystemPromptPart, UserPromptPart
    from pydantic_ai.models import ModelRequestParameters
    from pydantic_ai.tools import ToolDefinition
    from ara.providers._common import (
        bridge_tool_definitions,
        extract_instructions,
        extract_latest_user_prompt,
        serialize_history_seed,
    )
    from ara.providers.google_ai.acp_config import extract_thinking_option, resolve_acp_thinking_value
    from ara.providers.google_ai.events import map_stop_reason, usage_from_acp

    select_opt = extract_thinking_option([
        SimpleNamespace(
            id="thought_level",
            type="select",
            options=[SimpleNamespace(value="low"), SimpleNamespace(value="medium"), SimpleNamespace(value="high")],
        )
    ])
    assert select_opt is not None
    assert resolve_acp_thinking_value("minimal", select_opt) == "low"
    assert resolve_acp_thinking_value("xhigh", select_opt) == "high"
    assert resolve_acp_thinking_value(False, select_opt) == "low"
    assert resolve_acp_thinking_value(True, select_opt) == "medium"

    bool_opt = extract_thinking_option([SimpleNamespace(id="thinking", type="boolean")])
    assert bool_opt is not None
    assert resolve_acp_thinking_value(False, bool_opt) is False
    assert resolve_acp_thinking_value("high", bool_opt) is True

    acp_usage = usage_from_acp(
        SimpleNamespace(input_tokens=50, output_tokens=20, thought_tokens=12, cached_read_tokens=5, cached_write_tokens=0)
    )
    assert acp_usage.output_reasoning_tokens == 12
    assert acp_usage.details == {"thoughts_tokens": 12}
    assert map_stop_reason("max_tokens") == "length"
    assert map_stop_reason("refusal") == "content_filter"

    params = ModelRequestParameters(
        function_tools=[ToolDefinition(name="run_code"), ToolDefinition(name="hidden_tool", defer_loading=True)],
        tool_visibility={"run_code": "visible", "hidden_tool": "withheld"},
        output_tools=[ToolDefinition(name="final_result")],
    )
    assert [td.name for td in bridge_tool_definitions(params)] == ["run_code", "final_result"]

    feedback = RetryFeedbackPart("Fix JSON shape", retry=RetryInfo(cause="validation_error"))
    msgs = [
        ModelRequest(parts=[SystemPromptPart("Stand"), UserPromptPart("Hi")], instructions="Base"),
        ModelRequest(parts=[feedback], instructions="Base"),
    ]
    instr = extract_instructions(msgs, [InstructionPart(content="Base"), InstructionPart(content="Prompted schema")])
    assert instr == "Base\n\nPrompted schema\n\nStand"
    assert "Fix JSON shape" in extract_latest_user_prompt(msgs)
    assert "Fix JSON shape" in serialize_history_seed(msgs)


@pytest.mark.anyio
async def test_chatgpt_device_code_login_and_callback_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ChatGPT login supports explicit `--device-code` and falls back when localhost:1455 cannot bind."""
    from rich.console import Console
    from pydantic_ai.exceptions import UserError
    from pydantic_ai.providers.openai_codex import OpenAICodexCredentials, OpenAICodexDeviceAuthorization
    from ara.providers import login_provider
    from ara.providers.chatgpt import auth as chatgpt_auth

    fake_creds = OpenAICodexCredentials(access_token="acc-dev", refresh_token="ref-dev", account_id="acct-1")
    device_calls = 0

    class _FakeDeviceFlow:
        async def start(self) -> OpenAICodexDeviceAuthorization:
            return OpenAICodexDeviceAuthorization(device_auth_id="d1", user_code="ABCD-1234")

        async def wait_for_authorization(self) -> OpenAICodexCredentials:
            nonlocal device_calls
            device_calls += 1
            return fake_creds

    class _FailingCallbackFlow:
        def authorization_url(self) -> str:
            return "https://auth.openai.com/oauth/authorize"

        async def exchange_code_from_callback(self) -> OpenAICodexCredentials:
            raise OSError("Address already in use")

    monkeypatch.setattr(chatgpt_auth, "OpenAICodexDeviceOAuthFlow", _FakeDeviceFlow)
    monkeypatch.setattr(chatgpt_auth, "OpenAICodexOAuthFlow", _FailingCallbackFlow)

    store = JsonCredentialStore(fallback_dir=tmp_path, use_keyring=False)
    console = Console(record=True)
    msg1 = await chatgpt_auth.login_interactive(
        store=store, console=console, open_browser_tab=False, device_code=True
    )
    assert "Signed in to chatgpt" in msg1
    assert device_calls == 1
    assert store.load_model("chatgpt", chatgpt_auth._CREDENTIALS_TA) == fake_creds

    msg2 = await chatgpt_auth.login_interactive(
        profile="ssh", store=store, console=console, open_browser_tab=False, device_code=False
    )
    assert "Signed in to chatgpt@ssh" in msg2
    assert device_calls == 2
    assert store.load_model("chatgpt@ssh", chatgpt_auth._CREDENTIALS_TA) == fake_creds

    with pytest.raises(UserError, match="--device-code"):
        await login_provider("claude", device_code=True)
