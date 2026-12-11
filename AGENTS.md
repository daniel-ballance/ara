# AGENTS.md

Irreducible engineering rules and local operations for `ara`. Mechanical architecture, boundary, dependency, protocol-parity, size, and verification-sync checks are enforced by `make hygiene` and `make check`.

## Verification Gates

Run before finishing any change:

```bash
make hygiene                     # architecture, ruff, oxlint, knip, verification/check-sync.sh
make check                       # hygiene + svelte-check, vitest, builds, pytest, git diff --check
./verification/run-tla.sh        # when touching files tracked in verification/manifest.json
```

## Irreducible Judgment Rules

1. **Preserve queue-suspended tool ownership in `FastMCPToolBridge`:** Never execute Ara tools directly inside Claude Code or Antigravity; always yield `ToolCallPart` to Pydantic AI and resume the suspended FastMCP handler on `ToolReturnPart`.
2. **Extract instead of bloating facades:** Add focused collaborators, helpers, or components rather than piling methods onto `AraRuntime`, `WorkbenchStore`, `App.svelte`, or `AraTuiApp` (during both features and bugfixes).
3. **Sanctioned protocols only:** Never spoof client identity or fingerprint headers to bypass server-side checks.
4. **Formal verification discipline:** Whenever `./verification/check-sync.sh` reports `DRIFTED`, reconcile the TLA+ model or property suite from the code (never weaken an invariant to force a pass), replay counterexamples live with real gates, verify a scratch mutation fails, and advance `sync_commit` in `verification/manifest.json`.
5. **Runtime skill vs contributor docs:** `ara-core/src/ara/skills/a2ui-visualizations/SKILL.md` is bundled product prompt data for end-user Ara agents, not contributor instructions.

## Local Deployment (`ara-web.service`)

Keep `ara-web.service` (`127.0.0.1:8000`, Tailscale Serve `:443`) as the single persistent local service; stop ephemeral test servers when done.

On Framework, [ara-web-deploy.timer](scripts/deploy/README.md) checks `origin/main` every minute. It builds and restarts `ara-web.service` from an isolated release. After pushing, verify the `ara-revision` meta tag at `/` matches the pushed SHA and check `/health`. To trigger the same deployment immediately, run `systemctl --user start ara-web-deploy.service`. Restarting the web process alone only reloads the selected release.

Default delivery loop (unless asked for draft/PR-only):
1. Commit verified changes on the working branch, fast-forward merge into `main`, and push `origin/main`.
2. In `/home/danballance/Code/ara`, sync and restart:

```bash
git fetch origin && git merge --ff-only origin/main
uv sync --extra all                      # if pyproject.toml / uv.lock changed
pnpm --filter ara-web run build          # if ara-web/ or ara-ui/ changed
systemctl --user restart ara-web.service && systemctl --user is-active ara-web.service
curl -fsS http://127.0.0.1:8000/health
```
