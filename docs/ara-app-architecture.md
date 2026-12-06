# `ara-app` — Agent-Native Operational Console Architecture & Battle-Test Blueprint (v2)

> **Status:** Refined Architecture RFC (`docs/ara-app-exploration`, incorporating systems/security and frontend/DX reviews)
> **Scope:** Base `Ara App` desktop console construct (`ara-core` + `ara-ui` + `ara-app` Electron shell) co-developed and battle-tested against a live, open-source **`NetBox` + `Kestra`** Docker Compose lab.

---

## 1. Thesis & Core Principles

`ara-app` is an Electron-based **agent-native operational console** expressed through Ara’s existing AG-UI 1.0, A2UI v1.0, FastMCP 4 (MCP 2.0), and Canvas co-driving primitives.

Operational consoles are about **situational awareness, structured state, high-density triage, and guarded action**. Chat is not the home screen; it is an on-demand co-driver wired into a deterministic console.

### Four Load-Bearing Principles

1. **Console for the Service, Not Owner of the Service**
   - `ara-app` does not reinvent backend services or multi-tenant IAM. **FastMCP 4 servers act as Dual-Consumer BFFs (Backend-for-Frontend)** in front of upstream APIs — abstracting raw REST/GraphQL/streaming/pagination mechanics into clean, typed, annotated domain verbs consumed identically by **both** deterministic human UI controls and agents.
   - Starting **single-operator, local-first** lets the operator authenticate directly to upstream services with their own credentials. Upstream services enforce real RBAC and record the operator’s real identity automatically.
   - Because `ara-app` composes multiple MCP BFFs side by side, **cross-service correlation and workflows** become native rather than bolted on.

2. **Platform-First, Proof-Driven**
   - We build the base `Ara App` construct so opinionated verticals live downstream as declarative packs rather than hardcoded Electron chrome — **validated bottom-up by concrete observable proofs**, not built as an abstract platform first.
   - The first unproven claim is **Speed-2 → Speed-1 Crystallization** (saving a live cross-service investigation as a reusable 0-token module that still refreshes when upstream data changes and the LLM is disabled). That proof drives every downstream decision.

3. **Three Speeds of Execution + Real Crystallization**
   - **Speed 0 — Instant Local UI (`<16ms`, 0 LLM tokens):** Navigation, keyboard grid focus/selection, client-side A2UI actions (`setData`, `Show`), and sandboxed Monty handlers.
   - **Speed 1 — Direct MCP Operations (deterministic, 0 LLM tokens):** Server-paginated grids, record hydration, versioned read-only **Query Recipes**, schema-generated action forms, visibility-gated `subscribe_on` refreshes, and pinned confirmations (`auto_wake` disabled on human-initiated deterministic runs).
   - **Speed 2 — Agentic Synthesis & Live Co-Driving:** Novel questions, cross-system joins, root-cause diagnosis, and ad-hoc Investigation tabs via `CodeMode` + `readOnlyHint` speculation + subagents, with non-destructive activity overlays on bound tiles.
   - **Speed 2 → Speed 1 Crystallization:** An investigation backed by a **versioned read-only Query Recipe** promotes cleanly into a live 0-token Module (**Save Live Module**); arbitrary ad-hoc `CodeMode` pages remain eligible for **Save Snapshot**.

4. **Strict Non-Goals (MVP)**
   - No multi-user collaborative SaaS RBAC/IAM layer.
   - No embedding Python inside Electron’s process (Electron attaches to or supervises `ara serve` over loopback HTTP/SSE).
   - No wrapping `ara-web`’s mobile-first chat PWA shell (`App.svelte`, iOS `visualViewport`, swipe drawers) in Electron.
   - No autonomous write execution (`guarded_auto`) or unpinned background triage loops in the initial milestone.

---

## 2. Battle-Test Lab: `NetBox` + `Kestra` ("Infra Ops Desk")

### Why This Pairing

Both **NetBox** (infrastructure CMDB / IPAM / DCIM source of truth) and **Kestra** (declarative workflow & job orchestrator) are **100% Apache 2.0**, zero paywalls, headless Docker Compose, inspectable source code, and form a natural **System of Record ↔ System of Action** loop:

- **NetBox (`netbox-community/netbox`, Python/Django):** Boots pre-populated via official `netbox-demo-data` SQL dumps (plus minimal deterministic test fixtures for Phase 0) — sites, racks, devices, interfaces, cables, IPv4/IPv6 prefixes, tenants, contacts, REST + Strawberry GraphQL APIs, and an ordered, authenticated **Change Log** (used as our reliable cursor-polled change feed — no container-to-host webhook receiver required in Phase 1).
- **Kestra (`kestra-io/kestra`, Java/OpenAPI):** Boots in 2 containers (`kestra` + `postgres`), executes real workflows against NetBox’s live API, exposes **per-flow-revision typed input JSON schemas**, streams execution states and logs over **native SSE**, and provides **`Pause` tasks** for real human-in-the-loop approval gates resumed via API.

### Lab Architecture

```mermaid
flowchart LR
  subgraph Desktop["Operator Desktop"]
    App["ara-app (Electron Shell + ara-ui)"]
    Daemon["ara serve (Local Daemon / ProjectHub)"]
    App <-->|"AG-UI SSE + REST + Narrow Preload IPC"| Daemon
  end

  subgraph BFFs["Dual-Consumer FastMCP 4 BFFs (in-tree ara-mcp/)"]
    McpNB["ara-mcp-netbox (REST/GraphQL + ChangeLog Cursor)"]
    McpK["ara-mcp-kestra (REST + SSE Stream Bridge)"]
    Daemon <-->|"stdio + per-server env + SEP-2663/3415"| McpNB
    Daemon <-->|"stdio + per-server env + SEP-2663/3415"| McpK
  end

  subgraph Lab["Docker Compose Battle-Test Lab (docker/infra-ops/)"]
    NB["NetBox v4 (:8080) + Postgres + Valkey"]
    K["Kestra OSS (:8081) + Postgres"]
    McpNB <-->|"REST + GraphQL + ChangeLog Cursor Poll"| NB
    McpK <-->|"REST + SSE Execution/Log Streams"| K
    K <-->|"Live Ops API Calls"| NB
  end
```

*(Port note: `ara serve` uses `:8000` and the repo’s Laminar Docker stack in `docker/laminar/compose.yml` uses `:8001` / `:5667`, so `docker/infra-ops/compose.yml` binds NetBox on `:8080` and Kestra on `:8081` with a matching `scripts/infra-ops-docker.sh` helper.)*

### Dual-Consumer MCP BFF Surfaces

Each server follows `ara-mcp/src/ara/mcp/workbench.py` conventions (pure FastMCP 4, typed Pydantic inputs/outputs, `ToolAnnotations`, SEP-2663 Tasks, SEP-3415 Push Events, bundled `SkillCatalogProvider`, zero Ara shims). **Important policy boundary:** BFFs never use `ctx.elicit` for security confirmations — confirmation and dry-run enforcement are host policy owned by `ara-core`.

#### A. `ara-mcp-netbox`
- **Read tools (`readOnlyHint=True`, capped at `limit <= 200` with field projection to stay well under payload budgets):**
  - `list_sites(region?, status?, query?, limit, offset)` → includes canonical `site_id`, `slug`, tenant/contact summary, and non-double-counted top-level IPv4 prefix utilization.
  - `list_devices(site_id?, role?, status?, tenant_id?, query?, sort?, limit, offset)` → server-paginated `{ items, total, next_offset }`.
  - `get_device_detail(device_id)` → hydrated record combining metadata, interfaces, primary IPs, connected cables/neighbors, and journal entries.
  - `list_prefixes(site_id?, status?, min_utilization_pct?, limit, offset)` → explicit aggregate/child prefix utilization without double-counting nested prefixes.
  - `list_contacts(tenant_id?, site_id?)` → structured tenant/site owner contact lookup.
  - `list_changelog(after_id?, object_type?, limit)` → ordered cursor-based change stream.
- **Guarded write tools (with executor-owned `dry_run` preview returning a verifiable `plan_digest`):**
  - `preview_device_status_change(device_ids, status, journal_note?)` (`readOnlyHint=True`) → resolves exact target devices, attached IPs, tenant owners, and returns `{ affected_count, items, warnings, plan_digest }`.
  - `apply_device_status_change(device_ids, status, plan_digest, journal_note?)` (`destructiveHint=True`) → recomputes `plan_digest` against current NetBox state and **fails closed** on drift.
- **SEP-3415 Push Events (driven by authenticated Change Log cursor poll, never missed across reconnects):**
  - `netbox.record.changed` (carrying `{ object_type, object_id, site_id, changelog_id }` — treated as invalidation signals for debounced `refresh`, never raw state patches).

#### B. `ara-mcp-kestra`
- **Read tools (`readOnlyHint=True`, `limit <= 200`):**
  - `list_flows(namespace?, query?)` → flow ID, current revision, triggers, latest state.
  - `get_flow_revision_schema(namespace, flow_id, revision?)` → returns exact pinned `revision` + normalized JSON Schema for that flow’s typed inputs (used by `ActionForm` instead of a generic opaque `inputs` dict).
  - `list_executions(namespace?, flow_id?, site_id?, state?, since?, limit, offset)` → executions carry immutable NetBox `site_id` labels/inputs for reliable cross-service joins.
  - `get_execution_detail(execution_id)` → task runs, DAG structure, outputs, paused-task details.
  - `get_execution_logs(execution_id, task_id?, level?, cursor?)` → cursor-paginated backfill.
- **Guarded execution & task tools:**
  - `preview_flow_run(namespace, flow_id, revision, inputs)` (`readOnlyHint=True`) → validates inputs against the pinned flow revision and returns `{ revision, resolved_inputs, plan_digest }`.
  - `run_flow(namespace, flow_id, revision, inputs, plan_digest)` (`task=True`) → streams Kestra SSE state changes via `ctx.report_progress`, emits `kestra.execution.state` / `kestra.execution.paused` on state transitions.
  - `resume_execution(execution_id, approve=True, inputs?)` (`destructiveHint=True`) → resumes a paused run (the real blast-radius gate after pre-flight checks).
  - `kill_execution(execution_id)` (`destructiveHint=True`).
- **SEP-3415 Push Events (bridged from Kestra SSE):**
  - `kestra.execution.state`, `kestra.execution.paused`, `kestra.execution.log_batch` (batched at `200 lines / 100ms / 32 KiB` with `(execution_id, first_seq, last_seq)`).

---

## 3. Core Flows & The Crystallization Mechanism

### Flow B (Milestone 1 — Proved First): Cross-Service Investigation → Save Live Module
1. Operator asks in the Interact Bar / Copilot:
   > *"Which sites are above 75% IPv4 utilization, had failing health-check flows in the last 24h, and who owns those tenants?"*
2. Agent runs a **versioned read-only Query Recipe** (or constructs and executes one during the investigation):
   - **Sources:** Qualified read-only MCP calls (`netbox:list_sites`, `netbox:list_prefixes`, `netbox:list_contacts`, `kestra:list_executions`) with typed parameters (`min_util_pct: 75`, `lookback_hours: 24`) and explicit pagination caps.
   - **Execution:** `ara-core` executes the permitted read tools once per refresh with a single sampled `as_of` timestamp, feeds bounded results into a **pure, bounded Monty transformation** producing stable-keyed joined rows + explicit per-source health metadata (if Kestra is unavailable, tiles surface `source_error` + last-complete age — never silently displaying *"0 failures"*).
   - **Projection:** Multiple tiles (`SegmentedBar`, `DataGrid`/`Table`, summary `Metric`s) project from that single recipe result — no duplicate RPC storms, and no `GeoMap` lat/lon pin plotting required (current `A2UIGeoMap.svelte` is country/US-state choropleth only).
3. Operator clicks **Save Live Module** (enabled whenever all tile datasets come from replayable Query Recipes or single-tool read bindings; arbitrary `CodeMode` pages still offer **Save Snapshot**):
   - Saves recipe + parameters + output schema + template with `authored_by: "model"` provenance, **excluding** live tenant data and credentials.
4. **Hard Acceptance Test:** Close the investigation, start a fresh `ara` runtime with upstream NetBox/Kestra reachable and a **model provider that raises an error on any LLM invocation**, mutate upstream data (update a tenant contact, add a failing execution on page 2, advance the clock so an old failure expires), reopen the saved module, and verify all three upstream changes render accurately with **0 LLM calls**.

### Flow A (Milestone 2): Select → Inspect → Guarded Paused Action → Live Refresh
1. Operator opens the **Devices** module (`master-detail` shell layout, `0 tokens`).
2. Filters `DataGrid` (`site=us-east`, `status=active`, server-paginated) and clicks a row → navigates to stable record route `env/lab/module/devices/record/<id>` (independent of `@page/selection`, so Back and copied links always work) and hydrates `RecordView` via `on_change` (canceling superseded in-flight reads and stamping results with `input_digest`).
3. Checks 6 devices (tracked by explicit immutable `device_ids` in per-window `PageState`) and clicks a declared A2UI bulk `Button` (**Decommission Selected** — satisfying `execution.py:122` button-admission without custom-component bypasses).
4. `ActionForm` renders inputs from `kestra:get_flow_revision_schema` for `ops.decommission-devices-gated` (pinned `revision`), pre-filled with the 6 `device_ids`.
5. Clicking **Preview** calls `preview_flow_run` (distinct read-only preview verb) → returns `plan_digest` pinned into `ConfirmationStore` (bound to `(scope_kind, scope_id, env, flow_revision, canonical_args, plan_digest)`).
6. Operator confirms → `kestra:run_flow` runs as an MCP Task (`auto_wake=False` on human deterministic runs so completion never silently spends LLM tokens).
7. Kestra runs pre-flight checks against NetBox and hits its **`Pause` task** → emits `kestra.execution.paused` → Ops Inbox item enters `needs_approval` + Electron OS notification fires once (`ara://` deep link navigates to the approval view for human review, never auto-executes).
8. Operator reviews pre-flight output and clicks **Approve & Resume** → Kestra transitions NetBox devices → NetBox Change Log cursor emits `netbox.record.changed` → debounced visibility-gated `subscribe_on: refresh` updates the Devices `DataGrid` automatically. **Total LLM tokens: 0.**

*(Flow C — automated background drift triage via `spawn_case` — is intentionally deferred to Phase 4 until a pinned/durable event owner exists outside idle-draining Hub workers.)*

---

## 4. Exact Architectural Delta Across the Monorepo

### 4.1 `ara-core` Delta (Security, Concurrency & State Ownership)

All new behavior lives in focused collaborator modules (never bloating `AraRuntime` in `session.py`), keeping `ThreadSurfaceState` v1 completely untouched and preserving `ara-core/tests/test_import_boundaries.py` (any new leaf/CLI/package discovery helpers must keep `pydantic_ai`, `fastmcp`, `a2ui`, `starlette`, `httpx2`, and `ara.core` strictly lazy):

#### 1. Composition Over Mutation: `ModuleSurfaceState` vs. `ThreadSurfaceState`
Do **not** generalize `ThreadSurfaceState` in place — `thread_id` is tightly coupled to turn checkpoints, forks, undo, single-agent mirroring, and MCP task-tile emission. Instead:
- **`ThreadSurfaceState` (unchanged):** Owns chat threads and scoped Investigation Tabs (keeps checkpoints, forks, archive, undo).
- **`ModuleSurfaceState` (new collaborator, sharing only pure surface/layout validation):**
  - **Immutable structure at runtime (`owner_kind="module"`):** Components, `tool_bindings`, `recipes`, and `handler_code` derive solely from the template + digest. Agents can **never** mutate or delete module tiles. Template digest updates rebuild structure, retain valid page state, and clear confirmations for that scope.
  - **Tool results are an ephemeral cache, never persisted to disk or the shared 4,000-record journal** (eliminates sidecar rewrite lock-hold and journal eviction storms). Rebuilt cleanly via `on_load` / Query Recipes.
  - **Per-window `PageState` keyed by `(module_id, view_id)`:** Holds `/selection` (bounded to 500 IDs or `{ all_matching, filter_digest, except[] }`), `/activeRecord`, `/filters`, and `/agent/*` proposals — bounded at **16 KiB / depth 4 / 256-char scalars**, with monotonic `page_rev` and delta delivery (`rev == local + 1`, else resync). Keeping `view_id` per window guarantees Monitor 2 never mutates Monitor 1’s selection!
  - **Single writer per role + non-destructive mirroring:** `/selection` and `/activeRecord` are user-only. Agent mirroring onto persistent module tiles emits **ephemeral `ara.canvas.activity` overlays only** (carrying `actorId`) — agents write data/inputs only into their own Case Investigation canvas, eliminating multi-agent filter thrash while preserving Follow mode.
  - **Scoped presence:** `CanvasPresenceStore` injects `[User Canvas view]` (including selection/filter summary) **only into the foreground attached Case**, never into background cases.
  - **`ConfirmationScope` gains `scope_kind` (`"thread" | "module"`) + `view_id` + `plan_digest`** (plus `page_rev` / input digest).

#### 2. Query Recipes (`ara-core/src/ara/core/recipes/`)
- Declarative, versioned read-only query definitions (`RecipeSpec`: typed `inputs_schema`, list of permitted `readOnlyHint=True` MCP calls with paging caps, bounded pure Monty `transform_code`, `output_schema`, `authored_by` provenance).
- Single fetch per module refresh (single `as_of`), bounded out-of-band result cache (`2 MiB / entry`, `32 MiB LRU / scope`) so large paginated/joined projections never hit the 128 KiB `SurfaceRecord` ceiling (`surfaces.py:325`) or 96 KiB direct-result truncation (`args.py:65`) — tile `data_model` holds bounded projected slices + totals + source health flags.

#### 3. Bounded Reactive Graph & Push Subscriptions (`subscribe_on`)
- **Strict Depth-1 Acyclic Rule:** `result_path`, `loading_path`, and `error_path` are strictly tile-local; tool outcomes and Monty handlers **never** write `PageState`; automatic runs never schedule further automatic runs.
- **`on_change` (e.g., `@page/activeRecord` → `RecordView`):** Supersedes and cancels any in-flight read; stamps responses with `input_digest` and discards mismatched arrivals (zero stale flashes).
- **Non-blocking MCP push ingest:** `_MCPState.on_push_event()` becomes strictly O(1) — enqueues to a bounded mailbox so `MCPEventSubscriber._run_loop` never stalls the stdio pipe.
- **Visibility-gated `subscribe_on` (`mode: "refresh"` only in MVP; `mode: "patch"` cut):**
  - Refcounted by `(server, event, arguments)` with BFF-side argument filtering.
  - Trailing debounce `250ms`, max-wait `1s`, max 1 start/sec per binding and 8 starts/sec per scope.
  - Refreshes only tiles on pages with an active presence lease; marks unseen pages dirty for immediate refresh on focus.
- **Transient `LogStream` ring (outside `CanvasCommit`):** Cursor-backed in-memory ring (`2,000 lines / 512 KiB`) per execution, emitting explicit gap markers on overflow so clients backfill via `get_execution_logs(cursor)` without touching `data_model`, disk, or the journal.

#### 4. Security, Trust & `autonomy_mode` Enforcement
- **Enforce at the MCP chokepoint (`PersistentMCPToolset.call_tool` in `mcp_toolset.py`), NOT agent YAML swapping:** `capabilities.py:102` drops all extensions in `read-only` mode, so swapping to an `observe_agent` YAML would strip NetBox/Kestra read tools too. Filtering definitions and gating execution inside `PersistentMCPToolset.call_tool` covers `CodeMode` and all subagents uniformly, re-reading mode at admission.
- **Declarative `tool_policy` in `ara-core`:** Because MCP `ToolAnnotations` are static and self-declared (cannot express conditional destructiveness or `upsert_flow_yaml` + `run_flow` RCE), `ara-core` evaluates a host-side `tool_policy` (tool + argument matchers, defaulting to confirm).
- **Ship `observe` and `assist` only in MVP (`guarded_auto` cut):** Third-party text in NetBox journals/device names or Kestra logs entering agent context + autonomous writes is a complete prompt-injection exploit chain.
- **Tamper-resistant autonomy & trust:** App-mode agents receive **no `Shell`** and **no write access to `.ara/`**. Environment autonomy bindings live in the hub registry (outside the workspace), with manifest rules acting strictly as a ceiling.
- **`@page/*` taint tracking:** Track last-writer per `PageState` path. Any mutating binding whose inputs resolve through a model-written path always requires explicit human confirmation.
- **Dry-run TOCTOU closure:** Preview verbs are distinct read-only tools (or executor-owned flags never mappable via `input_map` / `static_args` / event context). Previews return a `plan_digest` pinned into canonical args; the BFF recomputes and fails closed on upstream drift before mutating.
- **Human vs. Agent token separation:** Never pass `ARA_SERVER_TOKEN` or upstream credentials in worker `os.environ`. Pass worker tokens via fd/stdin; construct child envs from an explicit allowlist; deliver upstream MCP secrets **only** to their specific MCP child via `env=cfg.env` (`mcp_connection.py:211`), bound to `(app, env, connection, command_digest)` with re-consent on command digest change, and re-injected by Hub after wake before any MCP connect.
- **Electron Linux `safeStorage` guard:** Verify `safeStorage.getSelectedStorageBackend()` on Linux — refuse plaintext (`basic_text`) fallback and offer an explicit session-only in-memory credential mode instead.

#### 5. Formal Verification Before Phase 2 Ships
Extend `verification/` TLA+ models (adding multi-scope constants) and Hypothesis / fast-check property suites, keeping `./verification/check-sync.sh` green:
- **TLA+ invariants:** `ScopeIsolation`, `PreviewBoundExecution` (args match modulo preview flag + `plan_digest`), `NoTaintedSilentWrite`, `NoAutomaticCascade` (automatic runs read-only, depth 1), `SubscriptionLifecycle` (zero orphans on tile removal/reload/close; zero delivery to retired generation; max 1 running + 1 pending), `ObserveNeverMutates` (mode downgrade binds next admission), and `SecretsInjectedBeforeConnect`.
- **Property tests:** `PageState` bounds/monotonic `page_rev`/delta convergence under dupes & reordering, coalescer boundedness + trailing refresh guarantee, `LogStream` ring bounds + exact gap ranges, `ThreadSurfaceState` v1 backward-compatible round-trip.

---

### 4.2 `ara-ui` Extraction & Operational Catalog Boundary

#### Minimal, Clean Extraction Seam
Recent `ara-web` performance work (`fd53b82`) already split several of the exact boundaries needed for extraction — separating pure JSON-pointer diffing (`canvasDiff.ts`) from `canvasCoDrive.ts`, isolating URL query overrides in `canvasLayoutOverrides.ts`, separating always-loaded projection calls (`api/canvasSync.ts`) from lazy Canvas mutations (`api/canvas.ts`), putting the Canvas co-driving runtime behind a lazy `CanvasRuntimeHandle`, splitting icons into eager (`icons.ts`) vs. lazy (`iconsLazy.ts`), and adding duck-typed `canvasKeyboard.ts` + `canvasFocus.ts`.

Extract a private source-only JS workspace package **`ara-ui/`** anchored at `A2UISurface.svelte` with explicit subpath exports that **preserve `ara-web`’s eager-vs-lazy chunk split** (so extracting `ara-ui` never pulls lazy Canvas runtime or icon tables back into `ara-web`’s cold entry bundle):
- `ara-ui/protocol` — canonical literal protocol constants (single mirror checked by `scripts/hygiene-check.py:451`).
- `ara-ui/a2ui` — pure A2UI v1.0 evaluation, JSON pointers, client actions.
- `ara-ui/canvas-core` — always-loaded `canvasReducer`, `canvasDiff`, `api/canvasSync` (leaving web-specific `canvasLayoutOverrides.ts`, `sessionStorage`-backed `canvasPresence.svelte.ts`, and transcript state in `reducer.ts` with `ara-web`).
- `ara-ui/canvas-runtime` — lazy co-driving chunk (`canvasCoDrive`, `canvasKeyboard`, `canvasFocus`, draft/projection helpers).
- `ara-ui/render` — `A2UISurface.svelte`, `A2UINode.svelte`, core A2UI visualizers (preserving dynamic imports and `icons` vs. `icons-lazy` split; `svelte` as a peer dependency).
- `ara-ui/tokens.css` — pure CSS semantic custom properties only (splitting out `html`/`body` resets and iOS root font rules back into `ara-web`).

**Atomic verification updates required in the same commit as extraction:** `scripts/hygiene-check.py` (paths + protocol mirror), `verification/check-sync.sh` (allowlist), `Makefile` (rebuild sources & stamp), `.github/workflows/ci.yml`, `knip` entry points, and gzip bundle-budget verification (ensuring desktop-only operational components are **never** emitted into `ara-web/dist/`).

#### Operational Component Boundary (Svelte Owns Behavior, A2UI Owns Small Contract)
Follow the pattern established by `ara-core/src/ara/core/a2ui/extended_components.py` (extracted out of `a2ui_catalog.py` in `dd6c37c`): place operational component schemas in a dedicated sibling module (`ara-core/src/ara/core/a2ui/operational_components.py`) advertised via an optional client capability (clean Table/summary fallback in `ara-web` / `ara-tui`):
- **`DataGrid` (build first):** Small declarative contract (`rowKey`, columns + named trusted formatters, server sort/filter fields, page cursor, selection mode). Svelte owns WAI-ARIA keyboard navigation, focus restoration across refreshes, scroll position, and explicit ID checkboxes. Bulk actions submit via a real declared A2UI `Button` (respecting `execution.py:122`); row click navigates to a stable record route.
- **`RecordView`:** Svelte detail panel composed from named sections driven by the route `(env, module, record_id)` — independent of `@page/selection`.
- **`ActionForm`:** Auto-generates simple typed fields from the selected **flow revision’s** JSON schema (`get_flow_revision_schema`); complex multi-step or dependent-picker wizards live in named Svelte components.
- **`Layout`:** Ship `dashboard` and `master-detail` shell layouts only; host owns split widths, routes, and focus restoration.
- **`LogStream`:** Cursor-backed transient Svelte viewer backed by the core in-memory ring (deferred until live log tailing is needed).

---

### 4.3 `ara-app` (Thin Electron Shell) & JS Tooling

#### Electron Process & Security Model
- **Start thin (single window attached to `ara serve`):** Reuse `ProjectHub`’s existing worker spawn/health/drain lifecycle. When standalone distribution needs a bundled supervisor later, Electron main owns only the daemon it spawned, verifies runtime compatibility, and bounds restarts.
- **Strict privilege boundary (`contextIsolation: true`, `sandbox: true`):** Keep broad bearer tokens and OS keychain (`safeStorage`) access strictly in Electron main. Expose a narrow, environment-scoped transport through preload so renderer code — and especially any `.ara/web/*.js` customizations — never holds raw bearer tokens or desktop privileges.
- **Tear-out windows (Phase 4):** Each window is an independent view over authoritative daemon state synced via the existing journal cursor (`runtime_id`, sequence cursor, duplicate suppression, gap recovery). Committed results & job states converge across windows; focus, filters, active record, and unsubmitted selection stay per-window (`view_id`).
- **Command UX:** Start with an in-window `Cmd/Ctrl+K` Interact Omnibar; defer global OS hotkeys and third-party `<webview>` embeds (`McpAppPayload`) to Phase 4.

#### Package Manager Verdict (`bun` vs. `pnpm` vs. `npm`)
- **Not `bun`:** Unanimous rejection from both reviews — `bun` is not installed on this host (`node 26.13.1`, `npm 11.20.0`, `pnpm 12.18.0` are), Electron main and Vitest run on Node anyway, and Bun is the least-trodden path with `electron-builder` workspaces.
- **Open choice for Phase 3 (`npm` vs. `pnpm` — zero blocker for Phases 0–2):**
  - **`pnpm` workspaces (recommended for Phase 3):** Already installed (`12.18`), guarantees a **single Svelte 5 runtime** across `ara-ui`/`ara-web`/`ara-app` (preventing broken runes/context), catches phantom dependencies for `knip`, gives clean `--filter` Electron quarantine in CI (`ELECTRON_SKIP_BINARY_DOWNLOAD=1`), and works cleanly with `electron-builder` when `electron-vite` bundles main/preload/renderer with empty runtime `dependencies`.
  - **`npm` workspaces (lowest-churn alternative):** Keeps `ara-web/package-lock.json` and existing `Makefile`/CI/`AGENTS.md` commands unchanged, with zero lockfile migration until workspace friction is empirically felt.
- **Electron build stack:** `electron-vite` (`6.x`, compatible with Vite 8 + Svelte 5) + `electron-builder`, gated by launching an **unpacked production build** outside the checkout and exercising preload + a lazy Svelte component.

---

## 5. Five Observable-Proof Phases (Reordered Roadmap)

Instead of building horizontal platform layers upfront, each phase is gated by a concrete end-to-end proof:

| Phase | Scope & Deliverable | Concrete Exit Proof |
|---|---|---|
| **Phase 0 — Live Correlation Lab** | `docker/infra-ops/compose.yml` + `scripts/infra-ops-docker.sh` (`NetBox` on `:8080` + `Kestra` on `:8081`, seeded with 2 sites, tenant contact, prefixes, and 1 failing Kestra audit flow carrying immutable `site_id`) + minimal read-only `ara-mcp-netbox` & `ara-mcp-kestra` in-tree | One-command lab boot; operator independently verifies joined cross-service records across NetBox and Kestra via existing `ara`. |
| **Phase 1 — Flow B: Save & Reopen Live Module** | Versioned read-only **Query Recipe** + bounded pure Monty join + **Save Live Module** (vs. Save Snapshot) running inside an existing Thread Canvas | Save cross-service view → close thread → mutate upstream NetBox contact, add page-2 Kestra failure, advance clock → reopen in fresh runtime with **model disabled** → all 3 updates render live (0 tokens). |
| **Phase 2 — Guard One Action + Module State** | **2a:** `ModuleSurfaceState` (`owner_kind="module"`), per-view `PageState`, `DataGrid` + `RecordView` + `on_change` (`input_digest` + cancellation), revision-scoped `ActionForm`, NetBox Change Log cursor poll + visibility-gated `subscribe_on: refresh`. **2b:** `PersistentMCPToolset` `observe`/`assist` + `tool_policy`, `plan_digest` dry-run confirmation, `auto_wake=False` on deterministic runs, Kestra `Pause` → Approve & Resume, plus TLA+ & Hypothesis proofs | Select 6 devices → preview explicit IDs → confirm once → Kestra pauses → approve & resume → grid refreshes live (0 tokens). Passes changed-selection, duplicate-submit, reconnect-during-pause, and `check-sync.sh` / TLA+ checks. |
| **Phase 3 — `ara-ui` + Thin Electron Shell** | Extract narrow `ara-ui` workspace package (updating hygiene, formal sync, CI, Makefile, bundle budget atomically); ship single packaged Electron window attached to `ara serve` (bearer in main, narrow preload, Linux `safeStorage` check, in-window `Cmd/Ctrl+K`, `dashboard` + `master-detail` layouts) | `ara-web` passes full `make check` with zero bundle regression; unpacked production `ara-app` binary launches outside checkout and passes Flow A + Flow B end-to-end. |
| **Phase 4 — Multi-Window & Deferred Expansion** | Tear-out windows (`view_id` isolation + journal cursor convergence), `ara://` deep links, `LogStream` transient ring, `AuditLedger` (outside workspace, intent-before-exec), `ara.apps` packaging, multi-environment switcher, pinned-worker durable event owner for background triage (Flow C), `McpAppPayload` `<webview>`, and 3rd-service proof (e.g., Fleet `osquery`) | Two windows on the same module survive disconnect/reconnect, converge on committed data, and keep independent selections/focus; 3rd service plugs in with zero Electron shell changes. |

---

## 6. Deferred / Explicitly Cut Until Proven Needed

To keep Phases 0–3 fast and sharp, the following are explicitly deferred out of MVP:
- `subscribe_on` `mode: "patch"` (state regression risk on at-least-once replay)
- Monty `when` expressions (replace with declarative `match` when event routing returns)
- Autonomous `spawn_case` / Flow C background triage (requires pinned Hub worker / durable event owner + mandatory `case_key`, rate limits, and causality loop guards)
- `guarded_auto` autonomy mode (prompt-injection risk on untrusted third-party data)
- NetBox HTTP webhook receiver (replaced by authenticated Change Log cursor poll)
- `ara.apps` / `ara pkg` distribution packaging before one real vertical works end-to-end
- Multi-environment switcher, 10k-row DOM virtual scroll, Interact `pattern` DSL, `GeoMap` lat/lon pin plotting, global OS hotkey, and `McpAppPayload` embeds
