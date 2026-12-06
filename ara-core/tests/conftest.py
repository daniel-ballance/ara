"""Shared offline fixtures for `ara-core` tests (runtime factory, ASGI client, isolated config dir).

Helpers are exposed as fixtures (not importable functions) so `ara-core/tests` and `ara-tui/tests`
can each keep a rootless `conftest.py` without `import conftest` name collisions.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic_ai import Agent
from pydantic_ai.models import Model
from pydantic_ai.models.test import TestModel

from ara.core.plugins import PluginRegistry
from ara.core.session import AraRuntime
from ara.core.sessions import SessionStore

MakeRuntime = Callable[..., AraRuntime]
AsgiClient = Callable[..., httpx2.AsyncClient]


def _make_runtime(
    workspace: Path,
    model: Model | str | None = None,
    *,
    agent: Agent[Any, Any] | None = None,
    name: str | None = "ara",
    sessions: bool | SessionStore = False,
    plugins: PluginRegistry | None = None,
    **overrides: Any,
) -> AraRuntime:
    """Build an offline `AraRuntime` with workspace tools, permissions and `AskUser` disabled.

    - `model` defaults to `TestModel(custom_output_text="ok")`; pass `agent=` to supply tools.
    - `sessions=True` persists to `<workspace>/sessions`; pass a `SessionStore` to share one.
    - `plugins` defaults to a workspace registry without entry points.
    - Any other `AraRuntime` keyword (`enable_a2ui`, `enable_permissions`, `thread_id`, ...) overrides.
    """
    if agent is None:
        agent = Agent(model if model is not None else TestModel(custom_output_text="ok"), name=name)
    if sessions is True:
        store: SessionStore | None = SessionStore(workspace / "sessions")
    else:
        store = sessions or None
    options: dict[str, Any] = {
        "enable_workspace": False,
        "enable_permissions": False,
        "enable_ask_user": False,
    }
    options.update(overrides)
    return AraRuntime(
        agent,
        workspace_dir=workspace,
        plugins=plugins or PluginRegistry(workspace_dir=workspace, load_entry_points=False),
        session_store=store,
        **options,
    )


def _asgi_client(app: Any, base_url: str = "http://testserver", **kwargs: Any) -> httpx2.AsyncClient:
    """In-memory `httpx2.AsyncClient` bound to an ASGI app (no sockets)."""
    return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=base_url, **kwargs)


@pytest.fixture
def make_runtime() -> MakeRuntime:
    """Factory fixture: `make_runtime(tmp_path, model, *, agent=, sessions=, plugins=, **overrides)`."""
    return _make_runtime


@pytest.fixture
def asgi_client() -> AsgiClient:
    """Factory fixture: `asgi_client(app, base_url="http://testserver", **kwargs)`."""
    return _asgi_client


@pytest.fixture
def ara_config_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate Ara's user config/state (`ARA_CONFIG_DIR`) under `tmp_path / "cfg"`."""
    cfg = tmp_path / "cfg"
    cfg.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ARA_CONFIG_DIR", str(cfg))
    return cfg
