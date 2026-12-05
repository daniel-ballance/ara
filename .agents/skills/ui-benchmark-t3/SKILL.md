---
name: ui-benchmark-t3
description: >-
  Run a zero-LLM comparative UX, ergonomics, and web-craft benchmark of ara-web side-by-side
  against T3 Code Web (Safari + Desktop) and T3 Code Native iOS (local iphonesimulator build)
  across iPhone, iPhone Duo (folded/unfolded), iPad Pro, and Desktop. Produces visual triplet
  contact sheets, objective viewport/chrome/tap/perf tables, and ADOPT/ADAPT/KEEP ARA/WEBKIT LIMIT
  recommendations. Never mixes subjective design critiques into ui-qa-web bug reports.
---

# Comparative UI Benchmark: Ara Web vs. T3 Code (Web & Native)

Use this skill during intentional UI polish sprints—**Stage 3b (Comparative UX & Craft)** of Ara's
overall polish pipeline (**Code Tests → Formal Verification → UI → Performance**). It pairs with
`ui-qa-web` (bug finding), `modern-web-guidance` (translating native wins into modern CSS/HTML),
and `ara-performance` (browser runtime performance).

## Role Separation (Important)

- **T3 Code Web (Safari & Desktop)** = **Apples-to-apples Web Platform Peer.**
  Same CSS/DOM/WebKit constraints: Safari dynamic toolbars, `visualViewport` keyboard resize,
  safe areas, drawers/dialogs, scroll physics, bundle size, and rendering performance.
- **T3 Code Native iOS (`com.local.t3code.sim`)** = **Mobile Ergonomics & Density Benchmark.**
  Great reference for mobile proportions (header height, single-line pill composer, filter pills,
  reading-viewport ratio, typography scale, touch ergonomics). **Never** try to fake UIKit Liquid
  Glass or native push-stack mechanics in DOM; filter every native win through
  `modern-web-guidance` to find the clean web-native equivalent.
- **Different from T3 Code ≠ a bug.** Do not file subjective differences as `QA-<n>` defects in
  `ui-qa-web`. Keep defect oracles strictly grounded in server truth and broken behaviour.

## Prerequisites & Setup

All Simulator plumbing reuses `ui-qa-web/scripts/`:

```bash
REPO=$(git rev-parse --show-toplevel)
QA_WEB=$REPO/.agents/skills/ui-qa-web
BENCH=$REPO/.agents/skills/ui-benchmark-t3
RUN=$REPO/.qa-runs/$(date +%Y%m%d-%H%M%S)-benchmark-t3
mkdir -p "$RUN/captures"

# 1. Verify Mac host, cached T3Code.app (159 MB standalone Release build), and target simulator
$QA_WEB/scripts/sim-host.sh check
$QA_WEB/scripts/sim-host.sh t3-status iphone-18-pro

# Install T3Code.app onto any simulator that does not have it yet (~1s):
$QA_WEB/scripts/sim-host.sh t3-install iphone-18-pro
$QA_WEB/scripts/sim-host.sh t3-install iphone-duo-folded
$QA_WEB/scripts/sim-host.sh t3-install ipad-pro-13

# Only when you explicitly want to pull a newer pingdotgg/t3code commit (~9 min):
# $QA_WEB/scripts/sim-host.sh t3-rebuild
```

### Target URLs
- **Ara Web:** Either the local persistent instance (`http://127.0.0.1:8000` exposed on the Mac via
  a temporary reverse SSH tunnel, or `sim-tunnel.sh start "$RUN"` for an isolated QA instance) —
  always use `http://localhost:<port>` on the simulator so secure-context web features work.
- **T3 Code Web:** The running T3 Code server on the tailnet (e.g. `http://100.65.51.20:3773/`),
  reachable directly from the MacBook Air.
- **T3 Code Native:** Bundle ID `com.local.t3code.sim` (persists Keychain pairing across reboots).

### Automated Pairing (Zero Manual Prompts)

When a simulator does not yet have T3 Code Web or Native paired, use `scripts/pair-t3.py` (which
calls `t3 pair --base-dir ~/.t3` locally and drives the simulator through the bound `agent-device`
command returned by T3 `device_open` without printing raw tokens):

```bash
AD="<agentDevice.command from device_open>"
python3 $BENCH/scripts/pair-t3.py --agent-device "$AD" --target safari --label "Benchmark Safari"
python3 $BENCH/scripts/pair-t3.py --agent-device "$AD" --target native --label "Benchmark Native"
```

## Canonical Capture Matrix (Zero LLM Turns)

Boot **one simulator at a time**, always call T3 `device_open`, drive UI exclusively through the
returned `agent-device` path, and call `device_close(shutdown=true)` before switching devices.

### Form Factors
1. **`iphone-18-pro` (portrait)** — baseline modern phone (`402×874 pt`)
2. **`iphone-duo` (folded `466×678 pt` + unfolded `669×951 pt`)** — narrow outer + compact tablet inner, side-mounted Safari toolbar
3. **`ipad-pro-13` (landscape `1376×1032 pt`)** — desktop/tablet split breakpoint (`>= 60rem`)
4. **`desktop-1440` (`1440×900`, Chromium)** — 2-column web-vs-web (`Ara Web` vs `T3 Code Web`) via Playwright

### Matched States to Capture Per Device
1. **`home`** — Empty / new thread welcome screen
2. **`sidebar`** — Thread list / mobile sidebar drawer (showing Working / Done / Settled sections)
3. **`thread`** — Active long thread with markdown, inline code, action row, and idle composer
4. **`keyboard`** — Active thread with **real iOS keyboard open** (composer focused)
5. **`settings`** — Settings modal / sheet / screen
6. **`diffs`** — Tool block / diff inspection view (when a thread with edits is available)

Capture simulator screenshots at `--pixel-density 2` (`$AD screenshot "$RUN/captures/<device>-<state>-<app>.png" --pixel-density 2`), and always inspect the rendered sheet with `read_file`.

## Composing Side-by-Side Sheets

Write `$RUN/manifest.json`:

```json
{
  "title": "Ara Web vs T3 Code Benchmark",
  "rows": [
    {
      "id": "iphone-18-pro-thread",
      "label": "iPhone 18 Pro · Active Thread (Portrait)",
      "columns": [
        { "app": "Ara Web (Safari)", "path": "captures/iphone-18-pro-thread-ara.png" },
        { "app": "T3 Code Web (Safari)", "path": "captures/iphone-18-pro-thread-t3web.png" },
        { "app": "T3 Code Native (iOS)", "path": "captures/iphone-18-pro-thread-t3native.png" }
      ]
    }
  ]
}
```

Render both the labeled PNG contact sheet and a self-contained HTML comparison board:

```bash
uv run $BENCH/scripts/compose-triplets.py \
  --manifest "$RUN/manifest.json" \
  --output-png "$RUN/comparison-sheet.png" \
  --output-html "$RUN/comparison.html"
```

## Objective Metrics to Record

Never rely on vibes alone. Measure and tabulate:

| Metric | How to capture |
|---|---|
| **Reading viewport % (idle)** | Vertical content px ÷ total screen height (measured from matched screenshots / DOM rects) |
| **Reading viewport % (keyboard open)** | Vertical content px remaining above composer + real iOS keyboard |
| **Header height (pt/px)** | Top chrome height below status bar / Dynamic Island |
| **Composer height (pt/px)** | Idle 1-line height vs multi-line growth |
| **Interaction economy (taps)** | Tap count from open thread → new thread, switch thread, settle/triage, switch model, settings |
| **Web-vs-Web perf (Playwright)** | Run `node .agents/skills/ui-qa-web/scripts/browser-perf.mjs --compare-t3` (cold FCP, transfer KB, DOM nodes, LoAF jank, drawer toggle latency) |

## Verdict Taxonomy & Output (`$RUN/BENCHMARK.md`)

Every comparative observation must receive one explicit verdict so polish sprints stay disciplined:

- **`ADOPT (Web-proven)`** — T3 Code Web already achieves this cleanly in CSS/DOM on WebKit; adopt directly into `ara-web`.
- **`ADAPT (Native-inspired)`** — T3 Code Native wins on mobile ergonomics/density; consult `modern-web-guidance` first and design a clean web-native equivalent (no fake UIKit chrome).
- **`KEEP ARA`** — Ara Web is already leaner, faster, clearer, or better tailored to Ara's own features (Canvas, A2UI, Scratch, pure PWA).
- **`WEBKIT LIMIT`** — Native-only OS/UIKit behaviour not worth fighting Mobile Safari over.

End every benchmark report with a ranked **Top 5 Polish Actions** table (action, verdict, target file(s) in `ara-web/src/`, expected metric/ergonomic gain, and verification check).
