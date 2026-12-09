# Ara Extensions, Packages, Themes & Interface Customizations

Ara uses a clean, UI-framework-free extension architecture built directly on the Pydantic AI toolchain (`pydantic_ai.capabilities.Capability`, `Hooks`, `pydantic_ai_harness.Skills.combine()`, `pydantic`, and `uv` overlays).

## Architecture Overview

| Layer | Location | Runs In | Trust Gate (Project-Local) |
|---|---|---|---|
| **Core Extensions** | `.ara/plugins/*.py`, `~/.ara/plugins/*.py`, `ara.plugins` entry points | `ara-core` (UI-free) | Required (`ara trust` / `/trust`) |
| **MCP Servers** | `.mcp.json`, `~/.config/ara/mcp.json` | `ara-core` (`AraMCPPlugin`) | Required (`ara trust` or MCP trust) |
| **Prompt Templates** | `.ara/prompts/*.md`, `~/.ara/prompts/*.md`, package `prompts/` | `ara-core` | Ungated (explicit `/name`) |
| **Canvas Templates** | `.ara/canvases/*.{yaml,yml,json}`, `~/.ara/canvases/`, package `canvases/` | `ara-core` (`ara-web` & `ara-tui`) | Ungated (validated A2UI + Monty sandbox) |
| **Agent Specs** | `.ara/agents/*.yaml`, `~/.ara/agents/*.yaml`, package `agents/` | `ara-core` | Required (built-ins `ara`, `py`, `review` never shadowable) |
| **Skills** | `.ara/skills/`, `~/.ara/skills/`, package `skills/` | `ara-core` (`Skills.combine`) | Package skills skipped on hard read-only specs |
| **Unified Themes** | `.ara/themes/*.toml`, `~/.ara/themes/*.toml`, package `themes/` | `ara-tui` & `ara-web` | Ungated (strict slug & hex regex; built-ins reserved) |
| **TUI Customizations** | `.ara/tui/*.{py,tcss}`, `~/.ara/tui/`, `ara.tui` entry points | `ara-tui` only | Required |
| **Web Customizations** | `.ara/web/*.{css,js,mjs}`, `~/.ara/web/`, package `web/` | `ara-web` only | Required |

Precedence for non-built-in resources is always **workspace `.ara/` > user `~/.ara/` > installed packages**. Built-in agents (`ara`, `py`, `review`) and built-in themes (`ara`, `t3-slate`, `omarchy`, `paper`) can never be shadowed.

---

## Core Extensions (`ara.core`)

Drop a `.py` file into `.ara/plugins/` (trusted workspace) or `~/.ara/plugins/` (user) exporting `ext = Extension(...)`, `create_extension() -> Extension`, or a single `AbstractCapability` subclass. Identity is the file stem (loose) or entry-point name (package).

```python
from __future__ import annotations

from pydantic import BaseModel
from pydantic_ai import RunContext
from ara.core import ActionEvent, Extension, Host, StatusChip, ui


class ChecksConfig(BaseModel):
    command: str = "uv run pytest -q"


ext = Extension(description="Workspace checks", config=ChecksConfig)


@ext.lifespan
async def lifespan(host: Host[ChecksConfig]):
    yield {"passed": 0}


@ext.tool(metadata={"read_only": True})
async def check_status(ctx: RunContext[None]) -> str:
    host = ext.host(ctx)
    return f"passed={host.state['passed']} in {host.workspace_dir}"


@ext.command("/checks", "Run workspace checks")
async def run_checks(host: Host[ChecksConfig], arg: str) -> None:
    await host.surface(
        "summary",
        root=ui.Card(
            child=ui.Column(
                children=[
                    ui.Text(text="### Workspace Checks"),
                    ui.Text(text=ui.DataBinding(path="/summary")),
                    ui.Button(
                        child=ui.Text(text="Re-run"),
                        variant="primary",
                        action=ui.Action(
                            event=ui.ActionEvent(name="rerun", user_message="Re-run workspace checks")
                        ),
                    ),
                ]
            )
        ),
        data_model={"summary": "pytest: 10/10 passed"},
    )


@ext.action("rerun")
async def rerun(host: Host[ChecksConfig], event: ActionEvent) -> None:
    await host.notify(f"Re-running checks for {event.local_id} ({event.name})...")


@ext.status
def status_chips(host: Host[ChecksConfig]) -> list[StatusChip]:
    return [StatusChip(id="checks", label=f"checks:{host.state['passed']}", tone="success")]
```

### `Host` Contract
- `host.project_dir` — project root (for config, trust, `.ara/`, `.mcp.json`).
- `host.workspace_dir` — active thread's git worktree when present, else `project_dir`.
- `host.thread_id` — invoking turn/command/action thread ID.
- `host.config` — validated Pydantic model loaded from `[plugins.<name>]` in `~/.config/ara/config.toml` (layered with trusted `<project>/.ara.toml`).
- `host.state` — value yielded by `@ext.lifespan`.
- `host.surface(local_id, *, root, components, data_model, send_data_model, title, target="inline"|"canvas", size="compact"|"normal"|"wide", replace, reveal_hint="none"|"auto"|"user", thread_id)` — builds, validates against official Google A2UI v1.0 Basic Catalog (`a2ui-core`), and emits a spoof-proof `<plugin>:<local_id>` surface (`:` is rejected in `local_id` and in model surface tools). Pass `target="canvas"` for live updatable dashboards/status panels (inline cards are content-immutable once rendered).
- `host.update_components(local_id, ...)`, `host.update_data_model(local_id, path=..., value=...)`, `host.delete_surface(local_id)` (alias `host.remove_surface(local_id)`), `host.apply_canvas_template(name, *, data=..., mode=..., tile_ids=..., reveal_hint=..., thread_id=...)`, `host.notify(text, level=...)`, `host.refresh_status()`, `host.ask_user(request)`, `host.send_prompt(text)`, `host.request_reload()`.

### Refcounted Hot Reload & Direct Actions
- Active turns, commands, and actions hold a refcount lease on their `PluginGeneration`. Calling `/reload` or `host.request_reload()` starts only new/changed lifespans, atomically swaps the current generation for future turns, and tears down retired lifespans once in-flight work drains. Unchanged extensions (including live MCP connections) are reused warmly.
- Clicking a button on a plugin-owned `<plugin>:<local>` A2UI v1.0 surface dispatches a canonical v1.0 `{"version": "1.0", "action": {...}}` envelope directly via `POST /a2ui/action` (0 LLM tokens), verified against the current generation (stale surfaces return `409 Conflict`).

---

## Packages & `uv` Overlay (`ara pkg`)

Packages are standard Python distributions using top-level module names (never under `ara.*`):

```toml
[project.entry-points."ara.plugins"]
checks = "ara_checks:ext"

[project.entry-points."ara.tui"]
checks = "ara_checks.tui"

[project.entry-points."ara.resources"]
checks = "ara_checks"
```

Manage packages in Ara's isolated user-level `uv` overlay (`~/.config/ara/overlay/`):

```bash
ara pkg install ./my-ara-pkg -e
ara pkg list [--json]
ara pkg check [path] [--json]
ara pkg enable <name> [--workspace]
ara pkg disable <name> [--workspace]
ara pkg update [name]
ara pkg remove <name>
```

- Host packages are constrained/excluded so overlay packages never duplicate host wheels.
- Set `ARA_NO_OVERLAY=1` (or `no_overlay = true` in `~/.config/ara/config.toml`) to disable overlay activation.
- Disabled extensions (`enabled = false` in `[plugins.<name>]`) are **never imported**.

---

## Workspace Trust (`ara trust`)

Project-local code (`.ara/plugins/*.py`, `.mcp.json`, `.ara/agents/*.yaml`, `.ara.toml` `[plugins.*]`, `.ara/tui/*.{py,tcss}`, `.ara/web/*.{css,js}`) is gated by operator-owned workspace trust (`~/.config/ara/trusted_workspaces.json`):

```bash
ara trust [path]
ara trust [path] --revoke
```

Workspace `.ara.toml` and `.env` can never self-trust a repository or override `ARA_TRUST_*`, `ARA_CONFIG_DIR`, `ARA_SERVER_TOKEN`, `PYTHONPATH`, or `UV_*`.

---

## Unified Themes (`.ara/themes/*.toml`)

A single TOML file styles both `ara-tui` and `ara-web`, and supports **both dark and light modes** via `[dark]` and `[light]` palette tables:

```toml
name = "atom-one"
label = "Atom One"

[dark]
background = "#282c34"
surface = "#21252b"
panel = "#2c313a"
foreground = "#abb2bf"
primary = "#61afef"
accent = "#528bff"
accent_ink = "#ffffff"
success = "#98c379"
warning = "#e5c07b"
error = "#e06c75"

[light]
background = "#fafafa"
surface = "#f0f0f1"
panel = "#e5e5e6"
foreground = "#383a42"
primary = "#4078f2"
accent = "#526fff"
accent_ink = "#ffffff"
success = "#50a14f"
warning = "#c18401"
error = "#e45649"
```

- **Dual-mode (`[dark]` + `[light]`):** `ara-web` compiles one preset using CSS `light-dark(...)` so the System / Light / Dark switch flips seamlessly between both palettes. `ara-tui` registers `<slug>-dark` and `<slug>-light` (and `/theme <slug>` resolves automatically).
- **Single-mode:** Defining only `[dark]`, only `[light]`, or legacy flat top-level color fields with `dark = true|false` is also supported.
- **Allowed palette keys:** `background`, `surface`, `panel`, `foreground`, `primary`, `secondary`, `accent`, `accent_ink`, `success`, `warning`, `error`, `code_bg`.
- Every slug (`^[a-z0-9][a-z0-9-]{0,47}$`) and hex color (`#RGB`, `#RRGGBB`, `#RRGGBBAA`) is strictly validated before compiling to Textual `Theme` and Web `@layer presets` CSS.

---

## Canvas Templates (`.ara/canvases/*.yaml`)

Canvas Templates are reusable, declarative multi-tile A2UI v1.0 boards spanning the full spectrum from **soup-to-nuts canned pages** (layout + components + pre-filled data + optional Monty-sandboxed `handler_code`) to **data-parameterized boards** hydrated by the agent or by a trusted Core Extension (`host.apply_canvas_template(...)`), as well as **saved dynamic Canvases** exported right from a live session.

- **Locations & precedence:** workspace `.ara/canvases/*.{yaml,yml,json}` > user `~/.ara/canvases/` > installed `ara.resources` packages' `canvases/`.
- **Zero trust required:** Declarative templates contain no host-executable Python; optional `handler_code` executes strictly inside Ara's Monty sandbox, and every tile is validated against the A2UI v1.0 / Ara Extended catalog.
- **How to open or save:**
  - **Web UI:** Click **Templates** (or its `+` icon to open on a new page) or **Save** (all pages or current page) in the Canvas header, manage pages in the horizontal page bar (`+ Page`, rename, reorder, close, move tiles between pages), or launch ready-out-of-box templates from the Command Palette (`Cmd/Ctrl+K`).
  - **Slash commands (Web & TUI):** `/canvas templates`, `/canvas open <name> [--new-page|--append|--replace]`, `/canvas save <name> [--user] [--no-data] [--overwrite]`, `/canvas pages`, `/canvas page <id|new|rename|rm>`.
  - **Agent tools:** `search_canvas_templates`, `describe_canvas_template`, `apply_canvas_template` (`replace` / `append` / `new_page`), `save_canvas_template` (omitted on read-only agents), plus `page_id` / `page_title` on `render_surface` / `promote_surface` and `manage_canvas_pages`.
  - **Multi-page templates:** Replace top-level `tiles: [...]` with `pages: [{ id: overview, title: Overview, tiles: [...] }, { id: details, title: Details, tiles: [...] }]` to ship a complete multi-page mini-app out of the can.
  - **Core Extensions:** `await host.apply_canvas_template("deploy-status", data={"status": "green"}, mode="new_page")` mounts the template's tiles under `<plugin>:<tile_id>` bound to the extension's `@ext.action(...)` handlers.
  - **Validation:** `ara pkg check` validates discovered `.ara/canvases/*.yaml` files alongside extensions and themes.

```yaml
version: 1
name: roi-calc
title: ROI Calculator
description: Interactive soup-to-nuts sizing calculator.
tags: [finance, calculator]
default_mode: replace
tiles:
  - id: summary
    title: Summary
    size: wide
    components:
      - id: root
        component: Column
        children: [headline, bump_btn]
      - id: headline
        component: Text
        text: { "@path": "/headline" }
      - id: bump_label
        component: Text
        text: "Increment"
      - id: bump_btn
        component: Button
        child: bump_label
        action:
          event: { name: bump }
    data_model:
      headline: "Ready out of the box"
      count: 1
    handler_code: |
      def handle_action(action, state, context):
          if action == "bump":
              nxt = dict(state)
              nxt["count"] = int(nxt.get("count", 0)) + 1
              nxt["headline"] = f"Count: {nxt['count']}"
              return {"data_model": nxt}
          return None
```

### MCP-Bound Co-Driving Canvases & Canvas-First App Mode
Tiles can bind canonical A2UI `Button` event names 1:1 to active MCP tools via `tool_bindings`:
- **Shared verbs (0 LLM tokens on human click):** Clicking a bound button invokes the active MCP connection directly (`AraMCPPlugin`), populates `result_path` / `loading_path` / `error_path` (with optional Monty `on_result_action`), and triggers `refresh_on` read-only tiles.
- **Live agent mirroring:** When the agent invokes that same MCP tool, `ara-core` mirrors `input_map` args and results onto the bound tile and emits `CUSTOM("ara.canvas.activity")` so users watch the agent drive live (with a **Follow** toggle in `CanvasStage`).
- **Safe defaults:** Read-only bindings (`readOnlyHint=True`) run immediately and can auto-hydrate via `on_load: true`. Destructive bindings (`destructiveHint=True`) and mutating bindings on ad-hoc model tiles always prompt an explicit confirmation modal showing the exact MCP tool and arguments.
- **Co-presence:** `POST /threads/{id}/canvas/presence` syncs active page/focus and `PATCH /threads/{id}/surfaces/{instance_id}/data` syncs debounced leaf-path drafts without clobbering concurrent agent updates.
- **Canvas-first shell:** Set `[web]` in `.ara.toml` (`layout = "canvas-first"`, `default_canvas = "workbench-console"`, `follow_agent = true`) or open `/?layout=canvas-first&canvas=workbench-console` to boot directly into a multi-page Canvas with a collapsible Copilot rail. See `.ara/canvases/workbench-console.yaml` for a complete multi-page reference app.

---

## Interface Customizations

### `ara-tui` (`.ara/tui/*.{py,tcss}`)
Modules may export `A2UI_COMPONENTS` (cannot override `button`), optional `A2UI_COMPONENT_SPECS` (declarative JSON Schema prop definitions advertised to `ara-core` for automatic LLM discovery without writing a core plugin), `THEMES`, `CSS`, `KEYBINDINGS`, and `setup(app) -> dispose?`. `/reload` cleanly disposes old hooks, unbinds custom keys, removes deleted `.tcss` sources, unregisters deleted themes, and re-advertises TUI UI capabilities to `ara-core`.

### `ara-web` (`.ara/web/*.{css,js,mjs}`)
Served Bearer-authenticated from `GET /customizations` and `GET /ext/{asset_id}` (content-hashed, `Cache-Control: no-store`). CSS is wrapped safely inside `@layer customizations`; single-file ESM modules export `activate(api)` or a `default` function returning an optional dispose callback (or export `deactivate()`). Component renderers may return a cleanup function or `{ update?(nextComp), destroy?() }`, and may pass an optional 3rd `spec` object (`{ description, category, props, required, keywords, notes, example }`) to `api.registerComponent(...)` so `ara-core` discovers and validates the component dynamically via `PUT /ui/capabilities`:

```js
export function activate(api) {
  api.registerComponent('Sparkline', (el, comp) => {
    const render = (c) => {
      el.textContent = `Spark: ${(c.values || []).join(', ')}`;
    };
    render(comp);
    return { update: render, destroy: () => { el.innerHTML = ''; } };
  }, {
    description: 'Inline sparkline value strip.',
    category: 'data',
    props: { values: { type: 'array', items: { type: 'number' } } },
    required: ['values'],
  });
  api.registerCommand('/ping-web', {
    description: 'Show a toast',
    run: (arg) => api.toast(`Pong ${arg}`),
  });
  const unsub = api.onEvent((ev) => console.debug(ev.type));
  return () => unsub();
}
```
