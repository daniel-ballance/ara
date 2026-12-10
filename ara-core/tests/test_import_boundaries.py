"""Lazy-import and package-boundary invariants (AGENTS.md invariants 1 and 5), checked in fresh interpreters.

Every leaf module must import without eagerly loading heavy runtime/UI/provider/OTel dependencies
or `ara.core` (whose `__init__` eagerly loads A2UI + plugins). Each probe needs its own
interpreter, so all probes launch concurrently once per module and the parametrized tests read the
results.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from ara.perf_summary import PerfReport

# Top-level packages that must never be imported eagerly by CLI / config / leaf modules.
HEAVY_ROOTS = frozenset({
    "pydantic_ai",
    "pydantic_ai_harness",
    "textual",
    "ag_ui",
    "a2ui",
    "starlette",
    "uvicorn",
    "httpx2",
    "opentelemetry",
    "claude_agent_sdk",
    "acp",
    "fastmcp",
    "fastmcp_tasks",
    "fastmcp_events",
    "openai",
    "stackone_defender",
})

_NON_LEAF_TOP_LEVEL = frozenset({"__init__", "main", "agent_spec"})
_ARA_SRC_DIR = Path(__file__).resolve().parents[1] / "src" / "ara"
_DISCOVERED_TOP_LEVEL_LEAVES = tuple(
    f"ara.{p.stem}"
    for p in sorted(_ARA_SRC_DIR.glob("*.py"))
    if p.stem not in _NON_LEAF_TOP_LEVEL
)

LEAF_MODULES = (
    "ara.cli",
    "ara.telemetry",
    *_DISCOVERED_TOP_LEVEL_LEAVES,
    "ara.providers",
    "ara.providers._common",
    "ara._shims",
    "ara._shims.mcp",
    "ara.mcp",
)

_PROBE = "import importlib, json, sys; importlib.import_module(sys.argv[1]); print(json.dumps(sorted(sys.modules)))"


@pytest.fixture(scope="module")
def loaded_modules() -> Iterator[dict[str, list[str]]]:
    """Import each leaf module in its own interpreter (all in parallel) and record `sys.modules`."""
    procs = {
        module: subprocess.Popen(
            [sys.executable, "-c", _PROBE, module],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for module in LEAF_MODULES
    }
    results: dict[str, list[str]] = {}
    for module, proc in procs.items():
        out, err = proc.communicate(timeout=60)
        assert proc.returncode == 0, f"import {module} failed:\n{err}"
        results[module] = json.loads(out)
    yield results


@pytest.mark.parametrize("module", LEAF_MODULES)
def test_leaf_module_imports_stay_lazy(module: str, loaded_modules: dict[str, list[str]]) -> None:
    loaded = loaded_modules[module]
    eager = sorted({name for name in loaded if name.split(".")[0] in HEAVY_ROOTS})
    assert not eager, f"{module} eagerly imported: {eager}"
    assert "ara.core" not in loaded, f"{module} must stay outside / not import `ara.core`"


def test_core_is_ui_framework_free_and_fastmcp_lazy() -> None:
    """Importing every `ara.core` entry module never pulls in Textual or eagerly loads FastMCP."""
    code = (
        "import sys, ara.core, ara.core.a2ui, ara.core.plugins, ara.core.sessions, "
        "ara.core.session, ara.core.server, ara.core.headless, ara.core.mcp_plugin; "
        "assert 'textual' not in sys.modules, 'ara.core must stay UI-framework-free'; "
        "assert 'fastmcp' not in sys.modules, 'ara.core.mcp_plugin must keep fastmcp lazy'"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_yaml_argument_repair_loads_on_first_run(tmp_path: Path) -> None:
    spec = tmp_path / "repair.yaml"
    spec.write_text("capabilities: [RepairToolArguments]\n", encoding="utf-8")
    script = """
import sys
from pathlib import Path

from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel

from ara.main import load_agent

def respond(messages, info):
    for part in messages[-1].parts:
        if isinstance(part, ToolReturnPart):
            return ModelResponse(parts=[TextPart(str(part.content))])
    return ModelResponse(parts=[ToolCallPart("echo", '{"text": "repaired"')])

agent = load_agent(Path(sys.argv[1]), model=FunctionModel(respond))
assert "json_repair" not in sys.modules

@agent.tool_plain
def echo(text: str) -> str:
    return text

assert agent.run_sync("Call echo").output == "repaired"
assert "json_repair" in sys.modules
"""
    proc = subprocess.run([sys.executable, "-c", script, str(spec)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_cli_help_boots_with_heavy_imports_blocked(tmp_path: Path) -> None:
    """`ara --help` renders with every heavy root hard-blocked at the import system."""
    script = f"""
import importlib.abc, sys

class NoHeavyImports(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in {sorted(HEAVY_ROOTS)!r}:
            raise AssertionError(f"unexpected CLI startup import {{fullname}}")

sys.meta_path.insert(0, NoHeavyImports())
sys.argv = ["ara", "--help"]
from ara.cli import app
app()
"""
    result = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "Usage" in result.stdout


def test_perf_cli_offline_report_does_not_import_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`ara perf --json` against local logs answers without loading `ara.core` or the agent stack."""
    script = """
import sys
from ara.cli import app
sys.argv = ["ara", "perf", "--json"]
app(standalone_mode=False)
for module in ("ara.core", "pydantic_ai", "ag_ui", "starlette", "httpx2", "opentelemetry"):
    assert module not in sys.modules, module
"""
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("ARA_OTEL_LOG_FILE", str(tmp_path / "missing.jsonl"))
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert PerfReport.model_validate_json(result.stdout).summary.turns.count == 0
