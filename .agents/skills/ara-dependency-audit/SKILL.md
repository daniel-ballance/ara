---
name: ara-dependency-audit
description: |
  Audit Python (`uv.lock` / `pyproject.toml`) and Web (`ara-web/package.json` / `package-lock.json`) dependencies across the Ara monorepo against latest GA versions, dispatch upstream & codebase impact research (e.g., via GPT-6.1 Terra High), validate blockers and `SHIM(` tags, and produce a staged upgrade plan—or roll and verify approved upgrade groups.
  Trigger when asked to analyze or audit dependencies, check for newer GA versions, assess upgrade readiness/blockers, check if upstream fixes allow retiring Ara shims, or roll dependencies safely.
---

# Ara Dependency Audit & Safe Upgrade Rollout

Use this skill to periodically check Ara's Python (`ara-core`, `ara-tui`, `ara-mcp`, workspace root) and Svelte/Vite web (`ara-web`) dependencies against the latest **GA** (non-prerelease) releases on PyPI and npm, assess upstream breaking changes and codebase impact, and either report findings (read-only by default) or execute and verify an approved rollout.

## Default Mode: Read-Only First

Unless the user explicitly asks to apply upgrades immediately, **do not modify any files, lockfiles, or virtual environments during the audit**. Always verify `git status -s` is clean at the end of an audit report.

---

## Workflow

### Step 1: Run the Automated Read-Only Inventory, Vulnerability & Shim Scan

Execute the bundled stdlib script to collect all locked versions, latest GA versions, release dates, `requires_dist` / `peerDependencies` / `engines`, `uv lock --upgrade --dry-run` output, **OSV.dev security vulnerability advisories across every locked Python & npm package**, and the live `SHIM(` index in one pass:

```bash
python3 .agents/skills/ara-dependency-audit/scripts/inventory_deps.py
npm --prefix ara-web audit --audit-level=moderate
```

Useful flags:
- `--format json` — structured JSON for feeding into subagent/delegate prompts
- `--python-only` / `--web-only` — scope to one ecosystem
- `--no-uv-dry-run` — skip `uv lock --upgrade --dry-run`
- `--no-vulns` — skip the OSV.dev batch scan (for offline runs)
- `--fail-on-vulns` — exit `1` if any known vulnerability is detected across `uv.lock` or `ara-web/package-lock.json`

*(This audit serves as **Stage 0: Dependencies, Vulnerabilities & Shims** of `ara-polish-pipeline`—always audit/roll security fixes, safe upgrades, and retireable `SHIM(` entries first before running code tests, formal verification, UI, and performance stages.)*

Also read `.github/workflows/ci.yml` (Node/Python CI versions) and `ara-web/{vite.config.ts,tsconfig.json,svelte.config.js}` when web packages are outdated.

#### Immediate Red Flags to Spot in Step 1
- **Resolver downgrades / dropped extras** in `uv lock --upgrade --dry-run` (e.g., `warning: The package ... does not have an extra named ...`, `Remove fastmcp-events`, or downgrading a package Ara relies on).
- **Transitive upper caps** in `requires_dist` (e.g., `pydantic-ai-slim[google]` pinning `google-genai<3` or `[mcp]` capping `fastmcp-slim`).
- **npm peer-dependency ceilings** (e.g., `svelte-check` excluding a newer `typescript` major, or `@sveltejs/vite-plugin-svelte` requiring a newer `vite` + `svelte` major together).
- **Multi-major jumps** where an intermediate GA major (`prev_major_ga`, e.g., TypeScript `6.x` when `7.x` is blocked) is the realistic ceiling today.

---

### Step 2: Dispatch Upstream & Codebase Impact Research

When outdated packages exist, delegate deep upstream changelog + codebase impact research using read-only workers—splitting **Python** and **Web (`ara-web`)** into two parallel tasks when both have updates so each gets deep focus.

- **Preferred research model (when available in T3 Code):** Call `orchestrator_capabilities` once per thread, then dispatch `delegate_task` with `role: "research"`, `mode: "async"`, `isolation: "shared"`, targeting **GPT-6.1 Terra (High)** (`providerInstanceId: "codex"`, `model: "gpt-6.1-terra"`, `options: { reasoningEffort: "high" }`).
- **Fallback (if Codex / GPT-6.1 Terra is unavailable or outside T3 Code):** Tell the user if they explicitly requested Terra; otherwise use the native `research` subagent (or run the upstream GitHub release-note lookup directly).

#### What Every Research Brief Must Require
1. **Strictly read-only:** Explicitly forbid editing files or running mutating `uv lock`/`uv sync`/`npm install`/`npm update`.
2. **Concrete evidence:** Exact upstream release tags/PRs/issues AND exact local Ara file paths + line numbers.
3. **Python brief checklist:**
   - Exact upstream changelogs/PRs between locked and latest GA for every outdated direct & notable transitive dependency.
   - Root cause of any `uv lock --upgrade --dry-run` warning, downgrade, or upstream upper bound (and whether a workaround exists or it is a hard upstream blocker).
   - Audit of relevant `SHIM(<upstream>):` entries across `ara-core/src/ara/_shims/`, `ara-core/src/ara/providers/`, and `ara-core/src/ara/agents/*.yaml`:
     - Does any upgrade break a private import/monkeypatch?
     - Does any upgrade fix an upstream gap so an existing shim can be **retired (`git rm`)**?
   - Check Ara's invariants (`AGENTS.md`): `ara-core` stays UI-framework-free, lazy CLI startup imports remain lazy, `httpx2` usage in `ara/providers/_http.py` and `ara/core/hub.py`, `fastmcp[tasks,events]` intact across `ara-core` and `ara-mcp`, subscription vs. API-key provider isolation intact.
   - Flag manifest floor/hygiene mismatches (e.g., stale lower bounds across extras).
4. **Web (`ara-web`) brief checklist:**
   - Every breaking change across all intervening majors (e.g., `marked` v16/v17/v18, `vite` v7/v8, `@sveltejs/vite-plugin-svelte` v6/v7, `typescript` v6/v7).
   - Coupled peer graphs (`vite` + `@sveltejs/vite-plugin-svelte` + `svelte` + `vitest`; `typescript` + `svelte-check`).
   - Exact impact on `ara-web/src/lib/markdown.ts` (custom renderers + `setHTML`/`DOMPurify` + `highlight.js`), `vite.config.ts`, `tsconfig.json` (watch TS defaults like `noUncheckedSideEffectImports`, `types: []`), `svelte.config.js`, `ara-web/bench/`, `benchmarks/run.py` (`8 KiB` gzip bundle growth gate), and `.github/workflows/ci.yml` Node floor.

---

### Step 3: Validate & Fill Gaps Independently

Never pass delegate findings straight through without verification:
1. If a delegate marks any package "partial" or "conditional/unverified", fetch the exact GitHub release notes / CHANGELOGs / PRs yourself (`https://api.github.com/repos/<owner>/<repo>/releases/tags/<tag>`).
2. Read the exact Ara files cited (especially `ara-core/src/ara/agents/*.yaml`, `ara-core/src/ara/providers/_http.py`, `ara-core/src/ara/core/hub.py`, `ara-core/src/ara/_shims/`, `ara-web/src/lib/markdown.ts`, `ara-web/tsconfig.json`, `ara-web/vite.config.ts`) to confirm every claimed impact or non-impact.
3. Verify `git status -s` is completely clean before delivering a read-only audit report.

---

### Step 4: Synthesize the Audit Report

Structure the report so the user can approve a rollout with one sentence ("Roll Group 1"):

1. **Bottom Line:** Direct Yes/No on whether *everything* can roll to latest GA today, naming each hard blocker in one line.
2. **Python Workspace Table + Deep Dive:** Package, Scope, Locked, Latest GA (date), Verdict (`Safe to roll` / `Requires code changes` / `Blocked (upstream)`), plus blocker PRs/issues, shims broken or retireable, and manifest hygiene notes.
3. **Web Client Table + Deep Dive:** Package, Scope, Spec, Locked, Latest GA (date), Verdict, Practical Target Today (e.g., `prev_major_ga` when latest major is blocked), plus config/CI/bundle-size notes.
4. **Already at Latest GA:** Compact verified list for both ecosystems.
5. **Staged Rollout Plan:**
   - **Group 1 — Ready to roll now** (safe minor/patch/security/coordinated major upgrades).
   - **Group 2 — Wait on upstream** (exact tracking issue/PR + code changes queued for when unblocked).

---

### Step 5: Rollout & Verification Procedure (Only When User Approves)

When the user asks to roll an approved group:

1. **Hydrate & capture pre-upgrade benchmark baseline** (ensures before/after comparison on latency, import hygiene, and Rolldown/Vite gzip bundle size):
   ```bash
   uv sync --extra all --frozen
   (cd ara-web && npm ci)
   uv run --offline --no-sync python benchmarks/run.py --output /tmp/ara-bench-before.json
   ```
2. **Apply Python upgrades selectively** (never let `uv lock --upgrade` silently downgrade or drop packages from blocked groups):
   - Bump `pyproject.toml` minimums where appropriate (e.g., security patch floors).
   - Dry-run targeted upgrades first:
     ```bash
     uv lock --upgrade-package <pkg1> --upgrade-package <pkg2> ... --dry-run
     ```
   - Confirm zero warnings/downgrades/removals, then drop `--dry-run` and sync:
     ```bash
     uv lock --upgrade-package <pkg1> --upgrade-package <pkg2> ...
     uv sync --extra all
     ```
3. **Apply Web upgrades cleanly:**
   - Update `ara-web/package.json` ranges for the approved targets.
   - Install without `--force` or `--legacy-peer-deps`. If coupled peer majors (such as `vite` + `@sveltejs/vite-plugin-svelte`) hit `ERESOLVE` solely because stale transitive peers remain pinned in `package-lock.json`, clean-resolve the lockfile (`rm -rf node_modules package-lock.json && npm install`), then verify reproducibility with `npm ci`.
   - Fix any legitimate config/type adjustments surfaced by `svelte-check` (e.g., `"types": ["vite/client"]` in `tsconfig.json` for TS 6 `noUncheckedSideEffectImports`).
4. **Run full verification suite:**
   - **Python:**
     ```bash
     uv run pytest
     uv run ara --help >/dev/null
     uv run ara list
     uv run ara providers
     uv run ara perf --help >/dev/null
     uv run ara serve --help >/dev/null
     uv run ara-mcp-workbench --help >/dev/null
     ```
     Also verify critical optional imports (`fastmcp`, `fastmcp_events`, `fastmcp_tasks`, upgraded packages) match expected versions.
   - **Web:**
     ```bash
     cd ara-web && npm ci && npm run check && npm test && npm run build
     ```
     If `marked`, `dompurify`, or `highlight.js` changed majors, also verify rendering & link/HTML sanitization edge cases (headings, GFM tables, loose/task lists, fenced code, `javascript:` URLs).
   - **Offline Benchmarks & Bundle Gate:**
     ```bash
     uv run --offline --no-sync python benchmarks/run.py \
       --compare /tmp/ara-bench-before.json \
       --fail-on-regression
     rm -f /tmp/ara-bench-before.json
     ```
5. **Report concrete verification results:** Upgraded versions (before → after), any code/config adjustments required, test counts, build output, benchmark & gzip bundle deltas, and remaining Group 2 blockers.
