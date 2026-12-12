#!/usr/bin/env bash
# Probe candidate releases against committed code without changing this checkout or environment.
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
git archive HEAD | tar -x -C "$scratch"
cd "$scratch"
unset VIRTUAL_ENV UV_PROJECT_ENVIRONMENT

if (($#)); then
    upgrades=()
    for package in "$@"; do
        upgrades+=(--upgrade-package "$package")
    done
    uv lock "${upgrades[@]}"
else
    uv lock --check
fi
uv sync --extra all --frozen
export PYDANTIC_AI_NO_BANNER=1
.venv/bin/python examples/workbench.py
.venv/bin/python -m pytest -q \
    ara-mcp/tests ara-core/tests/test_mcp*.py ara-core/tests/test_workbench_reference.py \
    ara-core/tests/test_agent_construction.py ara-core/tests/test_agent_intelligence.py \
    ara-core/tests/test_conversation_search.py ara-core/tests/test_run_activity.py \
    ara-core/tests/test_agent_spec.py ara-core/tests/test_agent_spec_adapters.py ara-core/tests/test_spec_binding_and_context.py \
    ara-core/tests/test_workflow_workspace.py ara-core/tests/test_import_boundaries.py \
    ara-core/tests/test_a2ui*.py ara-core/tests/test_client_ui_discovery.py ara-core/tests/test_canvas*.py ara-core/tests/test_plugin_ui_components.py
