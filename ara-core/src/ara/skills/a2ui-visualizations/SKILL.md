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

Never guess extended component props from memory:
1. Call `search_ui_components(query="...")` (or pass `category` in `data`, `charts`, `geo`, `diagrams`, `layout`, `content`, `inputs`) to pick the best components for the task.
2. Call `describe_ui_components(names=[...])` for the exact components you plan to use to get live server-validated prop schemas and a golden JSON example.
3. Render with `render_surface(...)`. Keep surrounding chat prose to 1–3 concise sentences highlighting the takeaway—don't repeat numbers already displayed on the surface.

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
- **Interactive quizzes & forms:** Group each question in its own `Card` (or group multi-step sections under `Tabs`), use `ChoicePicker` with concise, scannable option text, put the primary submit `Button` directly after the questions, and don't show a blank result panel before the user submits (reveal or update it after scoring).
