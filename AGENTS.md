# AGENTS.md

Engineering rules and orientation for coding agents working in `ara`. Prefer reading code over duplicating prose here; this file documents package boundaries, non-obvious invariants, and anti-spaghetti guardrails.

## Overview & Package Boundaries

Ara is a YAML-driven Pydantic AI + Harness monorepo organized around a virtual `uv` workspace root (`pyproject.toml`, Python 3.15+ with PEP 810 `lazy import`) and four peer components sharing the PEP 420 `ara.*` namespace via `uv_build` (`namespace = true`):

- **`ara-core/`** — UI-framework-free runtime speaking **AG-UI 1.0** + **A2UI v1.0** (`ara serve`, `ara run`, CLI, providers, agents, extensions, multi-project hub, shims). Zero `textual` dependency.
- **`ara-tui/`** — Textual AG-UI 1.0 TUI client (in-process or `--url`), unified TOML themes, and `.ara/tui/` customizations.
- **`ara-web/`** — Svelte 5 + Vite + TypeScript AG-UI 1.0 + A2UI web client built to `ara-web/dist/` and served at `/` by `ara serve`.
- **`ara-mcp/`** — Standalone FastMCP 4 (MCP 2.0 `2026-07-28`) reference servers (`ara-mcp-workbench`) with zero `ara-core` dependencies and zero Ara shims.

Optional provider, MCP, and telemetry extras live in `[project.optional-dependencies]` of `ara-core/pyproject.toml` (`chatgpt`, `x`, `claude`, `google-ai`, `mcp`, `telemetry`, `all`), never in core `dependencies`.

## Directory-Level Orientation Map

- **`ara-core/src/ara/`**
  - Leaf modules (outside `ara.core`, lazy-safe): `settings.py`, `fs_utils.py`, `git_utils.py`, `state_paths.py`, `trust.py`, `plugin_config.py`, `packages.py`, `themes.py`, `perf.py`, `perf_summary.py`, `client_perf.py`.
  - `cli/` — Typer + Rich CLI (`app.py`, `pkg.py`, `sessions.py`, `perf.py`, `evals.py`).
  - `telemetry/` — Redacted `0600` JSONL logging, OTel GenAI tracing/metrics, and pure ASGI middleware (`logging.py`, `otel.py`, `middleware.py`).
  - `main.py`, `agent_spec.py` & `agents/` — Dynamic YAML loader (`ara.yaml`, `py.yaml`, `review.yaml`).
  - `core/` — UI-free runtime & server:
    - `protocol.py` — Shared AG-UI / A2UI / Canvas wire constants (mirrored in `ara-web/src/lib/protocol.ts`).
    - `session.py` — Thin `AraRuntime` facade delegating to collaborators in `core/runtime/` (`types.py`, `delegate.py`, `reload.py`, `host.py`, `turn.py`, `turn_state.py`, `runs.py`, `capabilities.py`, `queue.py`, `session_ops.py`, `thread_ops.py`, `canvas_service.py`, `canvas_tools.py`, `surface_actions.py`, `template_service.py`, `journal.py`, `commands.py`, `ask_user.py`, `model_select.py`, `profiles.py`, `recovery.py`, `agui.py`, `builtin_extension.py`).
    - `sessions.py` & `session_transforms.py` — Atomic JSONL session persistence, message repair, turn forks, and AG-UI snapshots.
    - `server.py` & `http/` — Starlette AG-UI SSE server composed from route modules (`routes_agui.py`, `routes_sessions.py`, `routes_threads.py`, `routes_canvas.py`, `routes_extensions.py`, `routes_projects.py`, `routes_runtime.py`), `common.py`, `middleware.py`, `models.py`, and `web_shell.py`.
    - `hub.py` & `projects.py` — Multi-project registry, Chats/Scratch workspace, and lazy reverse-proxied child worker hub (`/p/{project_id}/*`) with idle spin-down.
    - `canvas/` (`models.py`, `state.py`, `surfaces.py`, `layout.py`, `lifecycle.py`, `payloads.py`, `templates_apply.py`) + `canvas_{bindings,presence,templates}.py` — Multi-page Canvas state, templates, MCP co-driving, and co-presence.
    - `a2ui/` (`builders.py`, `validation.py`, `events.py`, `canvas_capability.py`, `instructions.py`, `legacy.py`) + `a2ui_{catalog,docs}.py`, `surface_runtime.py` — Official A2UI v1.0 catalog builders, validators, sandboxed handlers, and model tools.
    - `plugins/` (`contract.py`, `lifespan.py`, `generation.py`, `loader.py`, `registry.py`) — Core `Extension`/`Host` contract and refcounted generation lifecycle.
    - `mcp_{config,connection,plugin,toolset}.py`, `context_{store,routes}.py`, `assets.py`, `attachments.py`, `headless.py`, `evals.py`, `evals_laminar.py`.
  - `providers/` — Lazy registry (`__init__.py`), shared helpers (`_common.py`, `_http.py`, `_storage.py`, `_mcp_bridge.py`, `_bridged_model.py`), and subscription providers (`chatgpt/`, `x/`, `claude/`, `google_ai/`).
  - `_shims/` — Quarantined compatibility adapters (`main/` for Harness YAML specs, `mcp/` for MCP 2.0 client extensions).
- **`ara-tui/src/ara/tui/`** — `app.py` (thin Textual shell), `*_controller.py`, `state.py`, `canvas_state.py`, `commands.py`, `customizations.py`, `transport/` (`local.py`, `http.py`, `sse.py`, `protocol.py`), and `widgets/` (including `widgets/a2ui/`).
- **`ara-web/src/`** — `App.svelte` (shell), `components/` (focused Svelte 5 components), `styles/` (`tokens.css`, `base.css`, `components.css`, `overlays.css`, `mobile.css`), and `lib/`:
  - `lib/protocol.ts` & `lib/protocol/` — Typed wire contract matching `ara-core/src/ara/core/protocol.py`.
  - `lib/api/` — Domain HTTP/SSE clients (`http.ts`, `streams.ts`, `sessions.ts`, `projects.ts`, `canvas.ts`, `context.ts`, `extensions.ts`).
  - `lib/stores/` — `workbench.svelte.ts` (thin facade) + focused store/command modules (`thread.svelte.ts`, `reducer.ts`, `canvasReducer.ts`, `wireHistory.ts`, `threadRegistry.svelte.ts`, `threadTriage.svelte.ts`, `stage.svelte.ts`, `runCommands.ts`, `canvasCommands.ts`, etc.).
  - `lib/a2ui/` — A2UI v1.0 expansion, expressions, JSON pointers, operations, and action dispatch.
  - `lib/threadLifecycle.ts` — Pure sidebar sectioning, row status, snooze, and auto-settle rules.
- **`ara-mcp/src/ara/mcp/`** — Pure FastMCP 4 reference server (`workbench.py`, `store.py`).
- **`benchmarks/`**, **`verification/`**, **`docs/`** — Offline regression benchmarks, TLA+ / TLC models + sync checker, and user guides (`docs/extensions.md`, `docs/performance.md`).

## Hard Invariants

1. **Keep `ara-core` UI-framework-free:** Never add `textual` to `ara-core/pyproject.toml` or import `textual`/`ara.tui` from `ara-core/src/ara/core/`. All runtime ↔ UI traffic crosses AG-UI 1.0 / A2UI events.
2. **Keep subscription and API-key providers strictly separated:**
   - Custom provider `name` / `Model.system` must remain `chatgpt`, `x`, `claude`, `google-ai` so telemetry and billing never mix with `openai`, `xai`, `anthropic`, `google`.
   - `claude` unconditionally masks `ANTHROPIC_API_KEY=""` and `ANTHROPIC_AUTH_TOKEN=""` via `sdk_env()`; `google-ai` unconditionally strips `GEMINI_API_KEY`/`GOOGLE_API_KEY` from `agy acp` subprocesses. Never mutate parent `os.environ`.
   - Resolve `context_window` via `lookup_context_window()` in custom provider `model_profile()` methods.
3. **Preserve Code Mode & read-only YAML contracts:**
   - `Shell.default_timeout` must stay `<= 270`; keep `SetToolMetadata(tools=["shell"], fold_into_code_mode=True)` so `shell` folds into `run_code`.
   - Tag only side-effect-free tools (`read_file`, `list_files`, `grep`, `file_info`, etc.) with `read_only: true` for `speculate: declared`; never tag mutating or costly tools.
   - Never tag core tools `searchable: true` (hides them from `ToolSearch`), and never add `DeduplicateFileReads` alongside `CodeMode(tools: all)` (it only inspects top-level `run_code` calls).
   - Hard read-only agents (`review.yaml`) must omit `Shell` (or sandbox it); `defer_loading: true` hides tools, not `__aenter__` (which is why `_shims/main/cdp_browser.py` defers Chrome startup).
4. **Preserve queue-suspended tool ownership in `FastMCPToolBridge`:** Never execute Ara tools directly inside Claude Code or Antigravity; always yield `ToolCallPart` to Pydantic AI and resume the suspended FastMCP handler on `ToolReturnPart`.
5. **Keep CLI startup fast & leaf modules lazy:**
   - Never import `pydantic_ai`, `pydantic_ai_harness`, `textual`, `ag_ui`, `a2ui`, `starlette`, `uvicorn`, `httpx2`, `opentelemetry`, `claude_agent_sdk`, `acp`, `fastmcp`, `fastmcp_tasks`, `fastmcp_events`, or `ara.core` eagerly in: `cli/`, `settings.py`, `telemetry/`, `perf.py`, `perf_summary.py`, `client_perf.py`, `trust.py`, `plugin_config.py`, `packages.py`, `themes.py`, `fs_utils.py`, `git_utils.py`, `state_paths.py`, `_shims/__init__.py`, `_shims/mcp/__init__.py`, `mcp/__init__.py`, `providers/__init__.py`, or `providers/_common.py`.
   - Keep those leaf modules outside `ara.core` (`ara/core/__init__.py` eagerly loads `a2ui` and `plugins`). Guard optional imports with clear `uv sync --extra <name>` errors.
6. **Sanctioned protocols only:** Never spoof client identity or fingerprint headers to bypass server-side checks.
7. **Quarantine shims & keep `ara-mcp` shim-free:**
   - Place Harness/MCP compatibility adapters under `ara-core/src/ara/_shims/{main,mcp}/` (one module per upstream gap). Keep `ara-mcp/` 100% pure FastMCP 4 / MCP 2.0 with zero `ara-core` deps or shims.
   - Tag every shim (quarantined or provider-local) with `SHIM(<upstream>):` + `Remove when:` so `make shims` stays a live retirement index.
8. **Library standardization:**
   - CLI: `typer` + `rich` (no `argparse`, no `pydantic-settings` `CliApp`).
   - HTTP: `httpx2` via `ara.providers._http` (no legacy `httpx`, `requests`, `urllib`, or `aiohttp`).
   - Config: `pydantic-settings` in `ara/settings.py` (layered `~/.config/ara/config.toml` + `.ara.toml` + `.env` + env vars; never scatter raw `os.getenv`).
   - Data / FS / Git: `pydantic` (`BaseModel` / `TypeAdapter` / `pydantic_core`) over `dataclasses.asdict` + stdlib `json`; reuse `ara.fs_utils` and `ara.git_utils`.
9. **Modularity, Boundaries & Anti-Spaghetti Guardrails:**
   - **Size caps & downward-only ratchet** (enforced by `make hygiene` / `scripts/hygiene-check.py` + `scripts/hygiene-ratchet.json`): **<= 650 lines** for Python/TS modules, **<= 700 lines** for Svelte components, **<= 750 lines** for test files, plus **<= 120 lines** per Python function and **<= 6** Python nesting depth. Legacy exceptions live in `scripts/hygiene-ratchet.json` and may only shrink (CI rejects raised ceilings; run `python3 scripts/hygiene-check.py --update-ratchet` when a ratcheted entry drops by >50 lines or resolves).
   - **Extract instead of bloating facades:** add new collaborators, helpers, or components rather than piling methods onto `AraRuntime`, `WorkbenchStore`, `App.svelte`, or `AraTuiApp`. This applies equally to feature work **and** review/bugfix passes.
   - **Single source of truth for wire contracts:** define shared event names and payload schemas once in `ara-core/src/ara/core/protocol.py` and mirror them in `ara-web/src/lib/protocol.ts` (`lib/protocol/`).
   - **Respect encapsulation:** never introduce new cross-module private (`_...`) imports or untagged monkeypatches (grandfathered internal imports are ratcheted downward in `scripts/hygiene-ratchet.json`).
   - **Behavioral tests only:** never write source-scraping tests (`?raw`, `readFileSync`/`read_text` on `src/`), cross-test imports, or brittle prompt-prose locking tests.
   - **Reconcile formal verification on covered edits:** whenever edits touch files tracked by `.agents/skills/formal-verify-*`, follow `maintain-formal-verification-skill` and confirm `./verification/check-sync.sh` exits `0`.
   - **Verify before finishing:** run `make hygiene` and `make check`.

## Local Deployment (`ara-web.service`)

- Keep `ara-web.service` (`~/.config/systemd/user/ara-web.service`, `127.0.0.1:8000`, Tailscale Serve HTTPS `:443`) as the **single persistent service** on this machine. Stop any ephemeral test servers when done.
- **Default end-to-end delivery loop** (unless asked for draft/PR-only or explicitly told not to ship):
  1. Commit verified changes on the working branch.
  2. Merge / fast-forward into `main` and push to `origin/main`.
  3. Sync the primary `main` checkout (e.g. `/home/danballance/Code/ara`) with `origin/main`, run `uv sync --extra all` if lockfiles changed, run `npm --prefix ara-web run build` if `ara-web/` changed, restart `ara-web.service`, and verify health:

```bash
git fetch origin && git merge --ff-only origin/main
uv sync --extra all                      # if pyproject.toml / uv.lock changed
npm --prefix ara-web run build           # if ara-web/ changed
systemctl --user restart ara-web.service
systemctl --user is-active ara-web.service
curl -fsS http://127.0.0.1:8000/health
```

## Verification & Skills

| Command / Skill | Purpose |
|---|---|
| `make hygiene` | Static guardrails (`scripts/hygiene-check.py`: size caps, boundaries, test discipline) |
| `make check` | `svelte-check`, `vitest`, `ara-web` build, `pytest`, `git diff --check` |
| `make shims` | Live index of all `SHIM(<upstream>):` workarounds |
| `./verification/check-sync.sh` & `./verification/run-tla.sh` | Formal verification drift check & TLA+ / TLC model checking (`hub_workers`, `mcp_bridge`, `extension_reload`) |
| `./scripts/polish-gate.sh [--compare-t3] [--fail-on-vulns]` | Automated 5-stage polish gate (Deps/Shims -> Hygiene/Tests -> Formal -> Browser -> Perf) |
| `uv run --offline --no-sync python benchmarks/run.py` | Offline startup, YAML, session, SSE, web render & gzip bundle benchmarks |
| `.agents/skills/ara-polish-pipeline` | End-to-end 5-stage release/polish orchestration |
| `.agents/skills/ara-dependency-audit` / `ara-performance` | Dependency and shim audits, runtime and browser performance diagnosis with Laminar |
| `.agents/skills/formal-verify-{hub,bridge,extensions,invariants}` & `maintain-formal-verification-skill` | Lifecycle/property verification and reconciliation after covered edits |
| `.agents/skills/ui-qa-web` / `ui-qa-tui` / `ui-benchmark-t3` / `modern-web-guidance` | Real iOS Simulator + Playwright QA, TUI QA, T3 comparative UX benchmark, modern web patterns |
