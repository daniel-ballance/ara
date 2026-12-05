---
name: a2ui-visualizations
description: Design and compose rich A2UI v1.0 + Dynamic Canvas dashboards, charts, choropleth maps, tables, and Mermaid diagrams with progressive component discovery.
---

# A2UI Visualizations & Dashboard Craft

Use this guide when building rich visual explanations, data dashboards, maps, architecture diagrams, or interactive workspaces with Ara's A2UI v1.0 + Dynamic Canvas tools.

## 1. Choose the Right Interaction Surface

- **Blocking mid-turn clarification:** Call `ask_user` (pauses the turn and cleans up automatically). Never use inline A2UI to pause and wait for an answer.
- **One-off visual answer or post-turn action card (`target="inline"`):** Quick KPI summary, single comparison chart, diagram, or next-step action buttons that belong at this spot in chat. Frozen once rendered.
- **Living or multi-view workspace (`target="canvas"`):** Dashboards, maps, sortable tables, multi-tab analyses, interactive calculators, or anything you will update across turns via `update_surface`. Set `size="wide"` for maps, tables, and multi-column layouts; `size="compact"` for tight status/KPI tiles.

## 2. Progressive Component Discovery Workflow

Never guess extended component props or inspect Ara's source code for schemas—everything you need is in the discovery tools:
1. Call `search_ui_components(query="...")` (or pass `category` in `data`, `charts`, `geo`, `diagrams`, `layout`, `content`, `inputs`) to pick the best components for the task.
2. Call `describe_ui_components(names=[...])` for the exact components you plan to use to get live server-validated prop schemas, exact `variant` enums, notes, and a golden JSON example.
3. Render with `render_surface(...)` using **snake_case / alphanumeric component IDs (NO hyphens `-`**; `surface_id` may use hyphens). Keep surrounding chat prose to 1–3 concise sentences highlighting the takeaway—don't repeat numbers already displayed on the surface.
4. When attaching `handler_code`, verify each action branch in one step with read-only `test_surface_action(surface_id, action, state=...)` (no shell scripts needed).

## 3. Visual Selection Matrix

| Situation | Best Component | Why |
| :--- | :--- | :--- |
| Headline numbers (2–4 stats) | `Row` of `Metric` | Crisp `tabular-nums`, optional delta badge & sparkline |
| Goal / threshold / two-way or part-to-whole split (e.g. 270 EV, budget, quota) | `SegmentedBar` | Shows proportion + vertical `threshold` marker cleanly |
| Ranked comparison or long labels | `Chart(chartType="horizontalBar")` | Avoids rotated/clipped axis labels |
| Time series or trend | `Chart(chartType="line")` or `"area"` | Clear progression over time |
| Part-of-whole (<=6 categories) | `Chart(chartType="donut")` or `SegmentedBar` | Never use pie/donut for >6 slices—use `horizontalBar` or `Table` instead |
| Regional / election / country data | `GeoMap(scope="us-states" \| "world")` | Instant geographic pattern recognition with hover tooltips |
| Detailed breakdown / filterable rows | `Table` (`sortable: true`, `format: "bar"`) | Lets the user sort, search, and scan exact numbers |
| Architecture, flows, state machines, ER, sequences | `Diagram` (Mermaid) | Cleaner and faster to read than bulleted prose |
| Code snippets or diffs | `CodeBlock` | Syntax highlighted with copy button |

## 4. Dashboard Composition Patterns

- **Never wrap `root` in a `Card`:** The host already frames every inline surface and Canvas tile. Start `root` with `Column` (or `Tabs` inside `Column`), and reserve `Card` for distinct sibling sub-panels inside a `Row`.
- **Don't duplicate the surface `title`:** The host renders `title` in the card/tile header; start `root` directly with your KPI strip or hero visual.
- **Canonical executive/analytical Canvas layout (`size="wide"`):**
  1. Top `Row` of 2–4 `Metric` tiles (or a `SegmentedBar` hero bar for threshold races).
  2. `Tabs` separating distinct views (e.g. **Map / Overview**, **Charts / Trends**, **Full Table**, **Methodology**).
  3. Interactive `ChoicePicker` / `Slider` bound to `data_model` paths (`{"@path": "/..."}`) when the user should filter or explore scenarios, or a `Modal` for concise "How it works" methodology notes.
- **Color discipline:**
  - Use semantic colors for meaningful categories (e.g. party colors on election maps, `positive`/`negative` tones on deltas) and let the host palette style neutral series.
  - For `GeoMap`, use `mode="categorical"` with explicit `categories` for discrete winners/groups, `mode="sequential"` for intensity (population, revenue, density), and `mode="diverging"` for +/- swings around a midpoint.
  - For `GeoMap(scope="us-states")`, use standard 2-letter USPS codes (`"PA"`, `"CA"`, `"DC"`).
- **Mermaid safety in `Diagram`:** Always quote node labels containing parentheses, brackets, or punctuation (e.g. `A["Worker (async)"]`) and avoid HTML tags inside labels.
- **Clean visual restraint (no emoji clutter):** Avoid spraying raw Unicode emoji (`🗳️`, `🛂`, `🔴`, `🤷`, `✨`) into headings, quiz options, button labels, or `Metric` labels—rely on clean typography, `tone`, `color`, and A2UI `Icon` components instead.
- **Formatting & component contracts (avoid common gotchas):**
  - `Table` `format: "percent"` and `Chart` `valueFormat: "percent"` append `%` directly (`49.8` → `49.8%`; do **not** pass `0.498`).
  - `ChoicePicker` `value` always binds a list of selected option values (`[]` initially, `["trump"]` even when `variant="mutuallyExclusive"`).
  - `Text` `variant` only accepts `"body"` or `"caption"` (use Markdown `##` / `###` inside `text` for headings). `Button` `variant` only accepts `"default"`, `"primary"`, or `"borderless"`.
  - For sibling portrait/profile cards, pass matching `Image` `variant: "smallFeature"` (or `"avatar"`) + `fit: "cover"` so different source aspect ratios align cleanly.
- **Interactive quizzes & forms:** Group each question in its own `Card` (or group multi-step sections under `Tabs`), use `ChoicePicker` with concise, scannable option text, put the primary submit `Button` directly after the questions, and gate the result panel with `Show(when={"@path": "/scored"}, child="result_card")`. Drive live `Metric` tiles and `SegmentedBar` (`segments: {"@path": "/segments"}`) inside the results panel directly from `data_model` rather than plain text blocks.

## 5. Interactive Action Modes (Never Burn an LLM Turn for Deterministic UI Logic!)

Do **not** route resets, toggles, scoring, filtering, or calculators back to yourself as prompts—and do **not** create `.ara/plugins/*.py` extensions (which require `/trust`) unless you genuinely need disk, DB, or network side effects. Instead, pick the right action tier right inside `render_surface`:

1. **Client-side declarative state (`functionCall`, 0 ms, 0 LLM tokens, works offline):**
   - `{"@call": "resetData", "args": {}}` — resets the entire `data_model` (or `paths: ["/answers", "/scored"]`) back to initial defaults.
   - `{"@call": "setData", "args": {"path": "/step", "value": 2}}`
   - `{"@call": "toggleData", "args": {"path": "/showDetails"}}`
   - `{"@call": "mergeData", "args": {"values": {"scored": False, "notice": ""}}}`
   - `{"@call": "batch", "args": {"calls": [...]}}` — run up to 16 client calls in one click.
   - Pair with `Show(when=..., child=..., fallback=...)` and `eq`/`neq`/`not`/`and`/`or` to show/hide sections purely from `data_model`.

2. **Surface-scoped sandboxed Python (`handler_code` on `render_surface` / `update_surface`, ~5 ms, 0 `/trust`):**
   - Pass a pure-Python string defining `def handle_action(action, state, context):` (runs in Pydantic Monty with zero I/O or external calls).
   - **Live form state is automatic:** the client automatically sends the user's current `data_model` as `state` on every button click—you do **not** need to copy form bindings into `action.event.context`.
   - **Dry-run verification:** call read-only `test_surface_action(surface_id, action, state=...)` right after `render_surface` to test all branches (`score`, `reset`, `explain`, error paths) and validate returned updates without mutating the Canvas.
   - Return shape controls the exact execution mode per button:
     - **Code only (0 LLM tokens):** `return {"data_model": next_state, "message": "Scored!"}` (also supports optional `components`, `remove_component_ids`, `title`).
     - **Code + Prompt (updates UI immediately, then wakes you with computed context):** `return {"data_model": next_state, "message": "Scored — asking Ara for deeper analysis...", "prompt": f"User scored {score}/5; explain Q3."}`
     - **Prompt only (fall through to normal agent turn):** `return None`

```python
handler_code = """
KEY = {"q1": "a", "q2": "b"}

def handle_action(action, state, context):
    if action == "score":
        ans = state.get("answers", {})
        hits = sum(1 for k, v in KEY.items() if ans.get(k) == [v])
        return {
            "data_model": {**state, "scored": True, "scoreText": f"{hits}/{len(KEY)}"},
            "message": f"Scored {hits}/{len(KEY)}",
        }
    if action == "explain":
        return {
            "data_model": {**state, "explaining": True},
            "prompt": f"Explain the user's quiz answers: {state.get('answers')}",
        }
    return None  # prompt-only fallback for any other action
"""
```

3. **Prompt-only (`event` with no `handler_code`, or `return None`):**
   - Use only when clicking the button genuinely requires LLM reasoning, web research, or workspace tool calls.
