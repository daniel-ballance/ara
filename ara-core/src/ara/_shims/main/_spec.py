"""Parse agent specs and resolve custom model names before construction."""

from pathlib import Path

lazy from pydantic_ai.agent.spec import AgentSpec
lazy from pydantic_ai.exceptions import UserError
lazy from pydantic_ai.models import Model

lazy from ara.providers import is_ara_model, resolve_model


def load_agent_spec(path: Path) -> AgentSpec:
    """Parse an `AgentSpec` file, preferring PyYAML's C `CSafeLoader` when available.

    SHIM(pydantic-ai): `AgentSpec.from_text()` calls pure-Python `yaml.safe_load()`
    even when `libyaml` (`yaml.CSafeLoader`) is installed (~12x faster on `ara.yaml`).
    Remove when: `pydantic_ai.agent.spec` uses `yaml.CSafeLoader` when available.
    """
    if path.suffix.lower() in {".yaml", ".yml"}:
        import yaml

        c_loader = getattr(yaml, "CSafeLoader", None)
        if c_loader is not None:
            content = path.read_text(encoding="utf-8").removeprefix("\ufeff")
            data = yaml.load(content, Loader=c_loader)
            if not isinstance(data, dict) or not all(isinstance(k, str) for k in data):
                raise UserError(f"Agent spec must parse to an object, got {type(data).__name__}")
            return AgentSpec.from_dict(data)
    return AgentSpec.from_file(path)


def resolve_spec_model(requested_model: str | Model | None) -> str | Model | None:
    """Pre-resolve Ara custom provider model strings before `Agent.from_spec`.

    SHIM(pydantic-ai): Core Pydantic AI only knows built-in provider prefixes, so
    Ara-prefixed specs (`x:grok-4.7`, `chatgpt:...`, `claude:...`, `google-ai:...`)
    must be resolved before `Agent.from_spec`.
    Remove when: `pydantic_ai` supports global/entrypoint custom provider registration.
    """
    if isinstance(requested_model, str) and is_ara_model(requested_model):
        return resolve_model(requested_model)
    return requested_model
