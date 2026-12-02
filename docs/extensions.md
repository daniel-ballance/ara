# Ara Architecture: Core Plugins vs. Interface Customizations

Ara enforces one clean architectural line: **`ara-core` speaks protocol; interfaces render protocol.**

```text
  ara-core (src/ara/core/)                   Interfaces (src/ara/tui/, future ara-web, …)
  ────────────────────────────               ────────────────────────────────────────────
  • Pydantic AI Agent + Harness              • Consume AG-UI 1.0 (in-process or HTTP SSE)
  • Core Plugins (.ara/plugins/*.py)         • Render A2UI surfaces natively
  • Prompt Templates (.ara/prompts/*.md)     • Render structured StatusChips in footer/bar
  • Emits AG-UI + A2UI + StatusChips         • Own interface Customizations (.ara/tui/)
  • ZERO UI-framework imports                • Own themes, keybindings & custom widgets
```

- **Plugins** extend **`ara-core`** and work identically in `ara tui`, `ara serve`, headless runs, and any future web UI.
- **Customizations** personalize a **specific interface** (e.g., Textual themes or custom Textual A2UI widgets for `ara-tui`) and never leak into `ara-core`.

---

## 1. Core Plugins (`.ara/plugins/*.py` & `~/.ara/plugins/*.py`)

A core plugin subclasses `AraPlugin` from `ara.core` and never imports Textual, Rich, or React. It communicates with *any* connected interface exclusively via protocol data:

- `capabilities()` — Pydantic AI `AbstractCapability` instances (tools, hooks, instructions, MCP toolsets)
- `commands()` — slash commands executed in `ara-core` (streamed over AG-UI both locally and via `ara serve`)
- `status_chips()` — structured `StatusChip(id, label, tone)` badges rendered natively by each interface
- Live **A2UI** surfaces — via `ctx.emit_surface(...)` / `ctx.patch_surface(...)`

```python
# .ara/plugins/checks.py  (100% UI-framework-free!)
from __future__ import annotations

from ara.core import AraPlugin, PluginContext, SlashCommand, StatusChip


class ChecksPlugin(AraPlugin):
    name = "checks"
    description = "Run workspace checks with live A2UI progress & status chip."

    def __init__(self) -> None:
        self._chip = StatusChip(id="checks", label="checks idle", tone="muted")

    def commands(self) -> list[SlashCommand]:
        return [SlashCommand("/checks", "Show workspace check status", self.run_checks)]

    def status_chips(self) -> list[StatusChip]:
        return [self._chip]

    async def run_checks(self, ctx: PluginContext, arg: str) -> None:
        self._chip = StatusChip(id="checks", label="✓ 34/34", tone="success")
        await ctx.emit_surface(
            "checks-live",
            title="Workspace Checks",
            components=[
                {"type": "progress", "label": "pytest", "value": 34, "total": 34},
                {
                    "type": "checklist",
                    "items": [
                        {"label": "AG-UI 1.0 reducer", "done": True},
                        {"label": "InProcess + HTTP SSE server", "done": True},
                        {"label": "Core plugins & TUI customizations", "done": True},
                    ],
                },
                {"type": "sparkline", "label": "test duration", "values": [14, 11, 16, 9, 8, 6, 5]},
                {"type": "choice", "options": [{"label": "Re-run suite", "value": "rerun"}]},
            ],
        )
        await ctx.publish_status()
```

### Zero-Code Prompt Templates (`.ara/prompts/*.md`)

Drop a markdown file in `.ara/prompts/` or `~/.ara/prompts/` to get a reusable `/<filename> [args]` slash command:

```markdown
---
description: Review current git diff for bugs and simplifications
---
Inspect the current git diff and report only concrete bugs or high-impact simplifications.
{{args}}
```

### Live A2UI from Any Tool or Capability

`ara-core` attaches `A2UICapability` automatically, giving models `render_surface` and `patch_surface` tools. Any custom tool or capability can also emit live surfaces directly:

```python
from pydantic_ai import RunContext
from ara.core import emit_surface, patch_surface

async def deploy(ctx: RunContext[None], env: str) -> str:
    await emit_surface(
        ctx,
        "deploy-1",
        title=f"Deploy → {env}",
        components=[{"type": "progress", "label": "steps", "value": 1, "total": 3}],
    )
    await patch_surface(
        ctx,
        "deploy-1",
        [{"op": "replace", "path": "/components/0/value", "value": 3}],
    )
    return "Deployed"
```

---

## 2. TUI Customizations (`.ara/tui/` & `~/.ara/tui/`)

Interface-specific styling and custom widgets live separately under `.ara/tui/` and are loaded *only* by `ara-tui`:

### Custom A2UI Widget Renderers (`.ara/tui/*.py`)

```python
# .ara/tui/widgets.py
from rich.text import Text
from textual.widgets import Static


def render_sparkline(comp: dict) -> Static:
    bars = "▁▂▃▄▅▆▇█"
    vals = [float(v) for v in comp.get("values") or []]
    hi = max(vals) if vals else 1.0
    glyphs = "".join(bars[min(7, int((v / (hi or 1.0)) * 7))] for v in vals)
    return Static(Text(f"{comp.get('label', 'trend')}  {glyphs}", style="dim"))


A2UI_COMPONENTS = {
    "sparkline": render_sparkline,
}
```

If an interface doesn't define a custom renderer for `sparkline`, A2UI degrades gracefully to a structured JSON fallback — core plugins never break.

### Custom Themes (`.ara/tui/themes/*.toml`)

```toml
# .ara/tui/themes/slate.toml
name = "slate"
dark = true
background = "#0d1117"
surface = "#161b22"
panel = "#21262d"
foreground = "#e6edf3"
primary = "#79c0ff"
accent = "#e3b341"
success = "#56d364"
warning = "#e3b341"
error = "#f85149"
```

Switch live inside `ara tui` with `/theme slate`, or hot-reload both core plugins and TUI customizations in-place with `/reload`.

---

## 3. Running Local vs. Client/Server (`ara serve`)

```bash
# Single-process local TUI (embeds ara-core in-process)
uv run ara tui

# Client/server split over AG-UI 1.0 HTTP SSE
uv run ara serve --port 8000
uv run ara tui --url http://127.0.0.1:8000/ag-ui
```
