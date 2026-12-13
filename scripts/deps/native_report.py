"""Exercise each YAML capability with just its Ara override removed."""

import os
import shutil
import subprocess
import sys
import tomllib
from importlib import metadata
from pathlib import Path
from tempfile import TemporaryDirectory

from packaging.requirements import Requirement

from ara._shims import main as registry

AGENT = "test_agent_spec.py::test_ara_yaml_wires_scanners_defender_task_control_and_deferred_tools"
COMPACTION = "test_agent_spec_adapters.py::test_compaction_thresholds_and_manual_strategy"
CHECKS = {
    "Advisor": AGENT,
    "ConversationSearch": AGENT,
    "FileUnderstanding": AGENT,
    "Memory": AGENT,
    "ModelFallback": AGENT,
    "SubAgents": AGENT,
    "CDPBrowser": "test_agent_capabilities.py::test_browser_profile_and_driver",
    "ClearToolResults": COMPACTION,
    "CodeMode": "test_agent_spec.py::test_py_yaml_code_mode_drops_superseded_tools_and_spills_to_read_file",
    "CompactionThreshold": "test_agent_spec_adapters.py::test_unknown_window_uses_scoped_threshold_without_changing_model_defaults",
    "DynamicWorkflow": "test_agent_spec.py::test_ara_streaming_run_workflow_background_tools_and_lazy_cdp",
    "FallbackCompaction": COMPACTION,
    "RepairToolArguments": "test_import_boundaries.py::test_yaml_argument_repair_loads_on_first_run",
    "Skills": "test_agent_spec.py::test_bundled_specs_load_cleanly_and_respect_code_mode_safety_invariants",
}


def probe(name: str, check: str) -> str:
    """Use an isolated namespace overlay so child interpreters see the same override."""
    with TemporaryDirectory() as directory:
        overlay = Path(directory)
        package = Path(registry.__file__).parent.parent
        target = overlay / "ara" / "_shims"
        shutil.copytree(package, target, ignore=shutil.ignore_patterns("__pycache__"))
        # Confirm the actual test interpreter imports this registry without the
        # dropped builder. A silent path change must never report a passing check.
        marker = overlay / "loaded"
        with (target / "main" / "__init__.py").open("a") as source:
            source.write(f"\n_SHIM_BUILDERS.pop({name!r})\n")
            source.write(f"from pathlib import Path\nPath({str(marker)!r}).touch()\n")
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-qx", "--tb=short", f"ara-core/tests/{check}"],
            env={**os.environ, "PYTHONPATH": directory},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=120,
        )
        if not marker.exists() or result.returncode not in (0, 1):
            raise RuntimeError(f"Could not probe {name}: {result.stdout}")
        if result.returncode:
            print(f"{name}\n{result.stdout}", file=sys.stderr)
            return "Blocked"
        if " passed" not in result.stdout or " skipped" in result.stdout:
            return "Inconclusive"
        return "Review for removal"


def main() -> None:
    print("## Native capability compatibility")
    print()
    lock = tomllib.loads(subprocess.check_output(["git", "show", "HEAD:uv.lock"], text=True))
    versions = {p["name"]: p.get("version") for p in lock["package"]}
    for package in ("pydantic-ai-slim", "pydantic-ai-harness", "fastmcp-slim"):
        current, candidate = versions.get(package), metadata.version(package)
        change = f"{current} → {candidate}" if current != candidate else candidate
        print(f"- {package} {change}")
    for requirement in map(Requirement, metadata.requires("pydantic-ai-slim") or ()):
        if requirement.name != "fastmcp-slim":
            continue
        if requirement.marker and not requirement.marker.evaluate({"extra": "mcp"}):
            continue
        compatible = metadata.version("fastmcp-slim") in requirement.specifier
        status = "Review MCP extra and stdio lifecycle" if compatible else "Keep direct client dependency"
        print(f"- {status} (`{requirement}`)")
    print()
    print("Each row disables one YAML adapter. Passing a focused check warrants a full behavior review.")
    print()
    print("| YAML adapter | Native result | Check |")
    print("|---|---|---|")
    for name in sorted(registry._SHIM_BUILDERS):
        if check := CHECKS.get(name):
            print(f"| {name} | {probe(name, check)} | `{check}` |", flush=True)
        else:
            print(f"| {name} | Needs coverage | Add a focused check |")


if __name__ == "__main__":
    main()
