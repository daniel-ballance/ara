"""Regression tests for agent configuration at the Pydantic AI boundary."""

from pathlib import Path

import pytest
from pydantic import ValidationError
from pydantic_ai.agent.spec import AgentSpec

from ara._shims.main._models import resolve_model_spec
from ara._shims.main.dynamic_workflow import _build_workflow_agent
from ara.agent_spec import (
    WorkspaceSpecBinding,
    _ACTIVE_SPEC_BINDING_VAR,
    _SPEC_READ_ONLY_VAR,
    bind_agent_spec,
    construct_agent_from_spec,
)


def test_workflow_binding_round_trips_positional_arguments(tmp_path: Path):
    capabilities = ["Citations", {"Advisor": "test"}, {"Example": {}}, {"Example": ["a", "b"]}]
    entry = {"name": "child", "description": "Test", "capabilities": [*capabilities, "Memory"]}
    spec = AgentSpec.from_dict({"capabilities": [{"DynamicWorkflow": {"agents": [entry]}}]})
    original = spec.model_copy(deep=True)
    binding = WorkspaceSpecBinding("chat", tmp_path, tmp_path / "state")
    bound = bind_agent_spec(spec, binding=binding)
    child = _build_workflow_agent(bound.capabilities[0].kwargs["agents"][0]).agent
    assert child._spec.capabilities[:-1] == AgentSpec.from_dict({"capabilities": capabilities}).capabilities
    assert child._spec.capabilities[-1].kwargs["database"] == str(binding.state_dir / "memory.db")
    assert bind_agent_spec(bound, binding=binding) == bound
    assert spec == original


def test_workflow_read_only_parses_boolean_values():
    child = {"name": "child", "description": "Test"}
    assert not _build_workflow_agent({**child, "read_only": "false"}).agent._read_only
    with pytest.raises(ValidationError, match="read_only"):
        _build_workflow_agent({**child, "read_only": "maybe"})


def test_failed_policy_check_restores_parent_binding(tmp_path: Path):
    parent = WorkspaceSpecBinding("chat", tmp_path, tmp_path)
    spec = AgentSpec.from_dict({"capabilities": [{"FileSystem": {"read_only": True, "tools": 42}}]})
    with _ACTIVE_SPEC_BINDING_VAR.set(parent), _SPEC_READ_ONLY_VAR.set(True):
        with pytest.raises(TypeError):
            construct_agent_from_spec(spec)
        assert _ACTIVE_SPEC_BINDING_VAR.get() is parent
        assert _SPEC_READ_ONLY_VAR.get() is True


@pytest.mark.parametrize("entry", [{}, {"model": 42}, {"model": "test", "settings": "bad"}])
def test_invalid_model_options_fail_before_resolution(entry):
    with pytest.raises(ValidationError):
        resolve_model_spec(entry)


def test_model_options_merge_without_dropping_provider_settings(monkeypatch):
    from ara._shims.main import _models

    captured = {}
    monkeypatch.setattr(_models, "is_ara_model", lambda name: True)
    monkeypatch.setattr(_models, "resolve_model", lambda name, *, settings: captured.update(settings))
    defaults = {"temperature": 0.5, "provider_option": "retain"}
    resolve_model_spec({"model": "custom:test", "settings": {"temperature": 0}}, settings=defaults)
    assert captured == {"temperature": 0, "provider_option": "retain"}
    assert defaults["temperature"] == 0.5


def test_delegate_model_validation_identifies_menu_key():
    from ara._shims.main.sub_agents import build_sub_agents_type

    with pytest.raises(ValidationError, match="researcher"):
        build_sub_agents_type().from_spec(models={"researcher": {"settings": {}}})
