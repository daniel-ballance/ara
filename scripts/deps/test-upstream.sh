#!/usr/bin/env bash
# Probe candidate releases against committed code without changing this checkout or environment.
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
# The full suite verifies historical commits named in verification/manifest.json.
git clone --quiet --no-checkout --no-hardlinks . "$scratch"
git -C "$scratch" checkout --quiet --detach "$(git rev-parse HEAD)"
cd "$scratch"
unset VIRTUAL_ENV UV_PROJECT_ENVIRONMENT

mode=${1:-}
if [[ $mode == --minimum || $mode == --latest ]]; then
    if (($# != 1)); then
        echo "Matrix modes cannot be combined with package overrides" >&2
        exit 2
    fi
    resolution=highest
    if [[ $mode == --minimum ]]; then resolution=lowest-direct; fi
    uv lock --upgrade --resolution "$resolution"
elif (($#)); then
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
uv pip check
.venv/bin/python examples/workbench.py
if [[ $mode == --minimum || $mode == --latest ]]; then
    .venv/bin/python -m pytest -q
    if [[ $mode == --latest ]]; then
        .venv/bin/python scripts/deps/native_report.py | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"
    fi
    exit 0
fi
.venv/bin/python -m pytest -q \
    ara-mcp/tests ara-core/tests/test_mcp*.py ara-core/tests/test_workbench_reference.py \
    ara-core/tests/test_agent_capabilities.py ara-core/tests/test_agent_construction.py ara-core/tests/test_agent_intelligence.py \
    ara-core/tests/test_conversation_search.py ara-core/tests/test_step_retention.py ara-core/tests/test_run_activity.py \
    ara-core/tests/test_parallel_review.py \
    ara-core/tests/test_agent_spec.py ara-core/tests/test_agent_spec_adapters.py ara-core/tests/test_spec_binding_and_context.py \
    ara-core/tests/test_workflow_workspace.py ara-core/tests/test_import_boundaries.py \
    ara-core/tests/test_a2ui*.py ara-core/tests/test_client_ui_discovery.py ara-core/tests/test_canvas*.py ara-core/tests/test_plugin_ui_components.py
