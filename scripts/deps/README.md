# Keeping Python dependencies current

[CI](../../.github/workflows/ci.yml) installs the committed lock with `uv sync --locked --extra all`. [Dependabot](../../.github/dependabot.yml) checks the root uv workspace every Monday and proposes grouped lockfile updates for the agent stack and for other Python packages. Direct and transitive upgrades stay inside the declared requirements. These PRs require review and have no automatic merge step.

[Python compatibility](../../.github/workflows/upstream.yml) runs at 06:23 UTC daily, on demand and on PRs touching dependency inputs, shims or the probe. The two jobs run independently with read-only repository permissions. Each resolves a fresh lock, installs all providers, checks the environment, runs Workbench and runs the Python suite.

| Command | Resolution |
|---|---|
| `scripts/deps/test-upstream.sh --minimum` | Lowest compatible direct dependency versions, with transitives selected by uv |
| `scripts/deps/test-upstream.sh --latest` | Highest compatible versions, followed by native adapter checks |
| `scripts/deps/test-upstream.sh` | Committed lock and focused integration tests |
| `scripts/deps/test-upstream.sh fastmcp==4.2.6` | Requested package versions and focused integration tests |

Use a clone with full Git history. The probe copies committed HEAD into a temporary clone so the manifest tests can resolve historical verification commits. It drops the clone and virtual environment on exit. Uncommitted changes stay outside this probe.

A minimum failure means the manifests allow a combination that needs investigation. Reproduce with a targeted version, check the oldest release with the required API and update the narrowest applicable requirement. A latest failure identifies a potential regression before adopting a new lock. Compare the resolver log against the failing boundary test.

## Reading the native compatibility report

After the latest suite passes, [native_report.py](native_report.py) compares key package versions to the committed lock, inspects the MCP extra's client requirement and tries dropping one YAML adapter at a time. Each subprocess gets a private Python import path. Its focused check must also pass with the unchanged registry in the full suite. The GitHub job summary and local output show the results. Blocked checks include their failures in the job log.

- **Blocked** means a focused integration test failed without the adapter. This is expected while Ara supplies missing behavior.
- **Review for removal** means that check passed. Verify the remaining [behavior and ownership requirements](../../examples/upstream-alignment.md) before removing code. Run the full suite after removal.
- **Inconclusive** means the check did not produce a complete passing result. **Needs coverage** identifies an adapter without a mapped check.

A compatible MCP extra still needs the stdio subprocess cleanup test and a review of Ara's explicit connection lifecycle. This report changes no source files, dependencies or approval policy.
