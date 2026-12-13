"""Exercise native browser, file, model policy and extension behavior without live providers."""

from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from PIL import Image
from pydantic import ValidationError
from pydantic_ai import BinaryContent
from pydantic_ai.agent.spec import AgentSpec
from pydantic_ai.capabilities import ModelFallback
from pydantic_ai.exceptions import ModelUnavailableError
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai_harness import CDPBrowser, CDPDriver

from ara.agent_spec import build_agent_from_spec
from ara.main import load_agent, load_bound_agent


def _capability(agent, cls):
    return next(item for item in agent.root_capability.capabilities if isinstance(item, cls))


def test_browser_profile_and_driver(tmp_path):
    path = tmp_path / "agent.yaml"
    path.write_text("""capabilities:
  - CDPBrowser:
      profile: qa
      defer_loading: true
      headless: false
      overlay: true
      driver:
        model: openai:decide
        text_model: openai:write
        max_steps: 7
""")

    def browser(workspace):
        return _capability(load_bound_agent(
            path, model=TestModel(), workspace_dir=tmp_path / workspace, state_dir=tmp_path / "state",
            mode="code",
        ), CDPBrowser)

    first = browser("one")
    assert first.user_data_dir == browser("one").user_data_dir
    assert first.user_data_dir != browser("two").user_data_dir
    assert first.user_data_dir.is_relative_to(tmp_path / "state" / "browser-profiles")
    assert first.user_data_dir.name == "qa" and not first.user_data_dir.exists()
    assert first.overlay and first.defer_loading and first.block_private_addresses
    assert first.driver == CDPDriver("openai:decide", text_model="openai:write", max_steps=7)
    assert "browser_drive" in first.get_toolset().tools
    with pytest.raises(ValueError, match="bound workspace"):
        load_agent(path, model=TestModel())
    first.user_data_dir.parent.mkdir(parents=True)
    first.user_data_dir.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="symlinks"):
        browser("one")


@pytest.mark.parametrize("profile", ["../other", "/tmp/profile", "", "A/File", "a" * 49])
def test_browser_profile_name_is_not_a_path(tmp_path, profile):
    path = tmp_path / "agent.yaml"
    path.write_text(f"capabilities: [{{CDPBrowser: {{profile: '{profile}'}}}}]")
    with pytest.raises(ValidationError):
        load_bound_agent(path, workspace_dir=tmp_path, state_dir=tmp_path / "state", mode="code")


@pytest.mark.anyio
async def test_convert_files_request_preserves_original_history():
    def respond(messages, info):
        image = messages[0].parts[0].content[0]
        assert image.media_type == "image/png"
        assert image.data.startswith(b"\x89PNG")
        return ModelResponse(parts=[TextPart("visible")])

    stream = BytesIO()
    Image.new("RGB", (3, 3)).save(stream, format="TIFF")
    content = BinaryContent(data=stream.getvalue(), media_type="image/tiff")
    model = FunctionModel(respond, profile={"supported_image_media_types": frozenset({"image/png"})})
    agent = build_agent_from_spec(AgentSpec(capabilities=["ConvertFiles"]), model=model)
    result = await agent.run([content])
    assert result.output == "visible"
    assert result.all_messages()[0].parts[0].content[0] == content


@pytest.mark.anyio
async def test_retry_transient_failure_through_full_chain(monkeypatch):
    calls = []

    def primary(messages, info):
        calls.append("primary")
        if len(calls) == 1:
            raise ModelUnavailableError("primary", "unavailable")
        return ModelResponse(parts=[TextPart("restored")])

    def alternate(messages, info):
        calls.append("alternate")
        raise ModelUnavailableError("alternate", "unavailable")

    def resolve(name, *, settings):
        assert name == "claude:alternate" and settings["thinking"] == "medium"
        return FunctionModel(alternate, model_name="alternate", settings=settings)

    monkeypatch.setattr("ara._shims.main._models.resolve_model", resolve)
    spec = AgentSpec(capabilities=[{"ModelFallback": {
        "models": [{"model": "claude:alternate", "settings": {"thinking": "medium"}}],
        "passes": 2, "initial_delay": 0, "max_delay": 0,
    }}])
    agent = build_agent_from_spec(spec, model=FunctionModel(primary, model_name="primary"))
    assert _capability(agent, ModelFallback).passes == 2
    assert (await agent.run("test")).output == "restored"
    assert calls == ["primary", "alternate", "primary"]


def test_invalid_passes_rejected():
    with pytest.raises(ValueError, match="passes"):
        build_agent_from_spec(
            AgentSpec(capabilities=[{"ModelFallback": {"models": ["openai:other"], "passes": 0}}]),
            model=TestModel(),
        )


def test_entry_point_needs_operator_approval(tmp_path, monkeypatch):
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.chdir(tmp_path)
    config = tmp_path / "capabilities.toml"
    config.write_text('[capabilities]\nTestExtensionCapability = "ara-demo"\n')
    spec = AgentSpec(capabilities=["TestExtensionCapability"])
    with pytest.raises(ValueError, match="TestExtensionCapability"):
        build_agent_from_spec(spec, model=TestModel())
    from ara.packages import overlay_site_packages

    packages = overlay_site_packages()
    packages.mkdir(parents=True)
    info = packages / "ara_demo-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Name: ara-demo\nVersion: 1.0\n")
    (info / "entry_points.txt").write_text(
        "[pydantic_ai.capabilities]\nTestExtensionCapability = demo_extension:TestExtensionCapability\n"
    )
    (packages / "demo_extension.py").write_text(
        "from dataclasses import dataclass\nfrom pydantic_ai.capabilities import AbstractCapability\n"
        "@dataclass\nclass TestExtensionCapability(AbstractCapability): pass\n"
    )
    monkeypatch.syspath_prepend(str(packages))
    approved = config.rename(tmp_path / "config" / "capabilities.toml")
    with monkeypatch.context() as patch:
        (tmp_path / "demo_extension.py").write_text('raise AssertionError("workspace module loaded")')
        patch.syspath_prepend(str(tmp_path))
        with pytest.raises(ValueError, match="must come from"):
            build_agent_from_spec(spec, model=TestModel())
    agent = build_agent_from_spec(spec, model=TestModel())
    assert any(type(c).__name__ == "TestExtensionCapability" for c in agent.root_capability.capabilities)
    approved.write_text('[capabilities]\nFileSystem = "ara-demo"\n')
    with pytest.raises(ValueError, match="reserved"):
        build_agent_from_spec(spec, model=TestModel())


@pytest.mark.anyio
@pytest.mark.parametrize("failure", [False, True])
async def test_gemini_cache_lifetime(monkeypatch, failure):
    from google.genai import Client, types
    from google.genai.caches import AsyncCaches
    from google.genai.models import AsyncModels

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    from examples.gemini_cached import answer

    name = "cachedContents/123"
    create = AsyncMock(return_value=types.CachedContent(name=name))
    delete = AsyncMock()
    response = types.GenerateContentResponse(candidates=[
        types.Candidate(content=types.Content(role="model", parts=[types.Part(text="ok")]))
    ])
    generate = AsyncMock(return_value=response, side_effect=RuntimeError("failed") if failure else None)
    monkeypatch.setattr(AsyncCaches, "create", create)
    monkeypatch.setattr(AsyncCaches, "delete", delete)
    monkeypatch.setattr(AsyncModels, "generate_content", generate)
    with Client(api_key="fake") as client:
        async with client.aio:
            task = answer(client, "gemini-3.5-flash-lite", "shared document", ["first", "second"], 60)
            if failure:
                with pytest.raises(RuntimeError, match="failed"):
                    await task
            else:
                assert await task == ["ok", "ok"]
    assert create.await_args.kwargs["config"].ttl == "60s"
    assert generate.await_count == (1 if failure else 2)
    for call in generate.await_args_list:
        assert call.kwargs["config"]["cached_content"] == name
    delete.assert_awaited_once_with(name=name)


def test_bound_profile_cannot_silently_replace_remote_workspace(tmp_path):
    path = tmp_path / "agent.yaml"
    path.write_text("capabilities: [BedrockAgentCoreSandbox]")
    with pytest.raises(ValueError, match="local workspace"):
        load_bound_agent(path, workspace_dir=tmp_path, state_dir=tmp_path / "state", mode="code")
