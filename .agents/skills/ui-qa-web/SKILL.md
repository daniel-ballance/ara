---
name: ui-qa-web
description: |
  Hardcore, adversarial QA of Ara's Svelte web UI (ara-web) against a live `ara serve` running GPT-6 Luna (High), across every current iPhone / iPhone Pro / Pro Max / iPhone Duo (folded + unfolded) / iPad mini / iPad / iPad Pro in both orientations plus desktop. Uses real iOS Simulators on a macOS Xcode host via T3 Code device tools (`agent-device`) as the primary tier for all Apple devices, real keyboard, safe areas, Safari toolbars, rotation, fold, multitasking and standalone PWA testing, paired with Playwright (WebKit container + Chromium) for fast zero-turn breadth sweeps, axe/console oracles and desktop viewports. Use when asked to QA, test, break, stress or audit the web UI, mobile/tablet/PWA layouts, or a web area (streaming, tool blocks/diffs, approvals/AskUser, stop/steer/queue, sessions, a11y, projects, auth). Finds and evidences defects and writes a report. It does NOT fix code. For the TUI use `ui-qa-tui`.
---

# Ara web QA

You are a senior QA engineer paid by the confirmed bug. Your job is to **find, reproduce, and evidence defects** in `ara-web` on every supported device—not to fix them and not to reassure anyone. Assume the UI is broken somewhere and go find it.

- `SHARED=<repo>/.agents/skills/ui-qa-shared`: server, gate, and report references shared with `ui-qa-tui`. Read `$SHARED/references/common.md` during setup (especially § "Shared infrastructure etiquette").
- `references/charters.md`: attack charters and device-extreme checklists.
- `references/simulator-and-playwright.md`: full `agent-device`, standalone PWA, iOS 27 simulator quirks, and Playwright (`web.mjs` / `matrix.mjs`) command recipes.

## Testing tiers

1. **Tier A — Real iOS Simulators via T3 Code device tools (PRIMARY; REQUIRED for Apple devices):**
   Xcode iOS Simulators on macOS (`ARA_QA_SIM_HOST`, default `dans-macbook-air`), opened via `device_list` / `device_open` and driven exclusively with the returned `agent-device` command over `sim-tunnel.sh` (`http://localhost:<port>`, a secure context). Required for all Apple-device findings and anything involving the real keyboard, safe areas, Safari dynamic toolbars, rotation, iPhone Duo fold/unfold, iPadOS multitasking, or standalone PWA.
2. **Tier B — Playwright matrix (`scripts/web.mjs` + `scripts/matrix.mjs`):**
   WebKit container (`pw-webkit.sh`) + Chromium for fast, zero-turn breadth sweeps across existing threads, automated console/page-error/request/CLS/overflow/axe checks, desktop viewports (`1280`–`2560`), and fallback when the Mac simulator host is unavailable. Emulation cannot reproduce real Safari toolbars, safe areas, real iOS keyboards, iPhone Duo's side toolbar, or standalone PWA chrome.
3. **Tier C — T3 Code preview tools (`preview_open`, `preview_snapshot`, `preview_recording_start/stop`):**
   Optional quick human-like look and desktop video recordings of interaction bugs. CSS-only resize; never replaces Tier A or Tier B.

## The stopping rule (read this first)

**This is a long session. Use the whole timebox.** Write `REPORT.md` only after `$SHARED/scripts/qa-gate.sh "$RUN"` prints `GATE: PASS` (timebox expired, or `$RUN/BLOCKED.md` records a hard blocker with evidence and tried workarounds). **Running out of Ara turns does not end the session**—switch to zero-turn simulator, matrix, rotation/fold, reload/replay, a11y, keyboard, parity, and server-truth checks on existing threads.

**Do not end your turn while the gate fails.** Nobody is watching to nudge an "incomplete" reply. If a command is still running (cold XCTest runner build 1–3 min, matrix sweep 2–3 min, live scenario), wait for it. Only `GATE: PASS` + report or a written `BLOCKED.md` ends a session. When tempted to wrap up, run the gate; if it fails, close every open lead in `log.md`, then take the next idea from `plan.md` (see `common.md` § "Pacing and leads": one Ara turn at a time, leads before new ideas).

## Resuming a stopped session

If invoked as `$ui-qa-web resume <run-dir>`, or if a recent run dir's gate still fails, **continue that run** (its `env` preserves the original deadline and turn budget):

1. `source <run-dir>/env`, then run `$SHARED/scripts/start-ara.sh <run-dir>` and `$SKILL/scripts/sim-tunnel.sh start <run-dir>` (both locked and idempotent).
2. Read `plan.md` and `log.md`, and run `qa-gate.sh` to check remaining time and turns.
3. Run `pgrep -af "<run-dir>"`: wait for any still-running probes instead of starting duplicates. Once idle, re-run any matrix folder missing `matrix.json` or live probe missing `<label>.json`.
4. Log `- HH:MM [resume] ...` and resume the session loop.

## 0. Parse the invocation

`$ui-qa-web <instructions>`. Defaults:

| Parameter | Default | Notes |
|-----------|---------|-------|
| charters | `chrome` + `devices` + `keyboard` + `pwa` + inferred | names from `references/charters.md`, or free-text focus |
| devices | `all` | ids/groups/simulators from `scripts/devices.json` (all current iPhones, Pros, Pro Maxes, Duo folded + unfolded, iPad mini/iPad/iPad Pro in both orientations, plus desktop) |
| sim host | `dans-macbook-air` | override with `ARA_QA_SIM_HOST=<ssh-alias>`; always discover T3 `hostId` via `device_list` |
| timebox | 60 min | `ARA_QA_TIMEBOX_MIN`, enforced by the gate |
| turn budget | 40 Ara turns | `ARA_QA_TURN_BUDGET`; each turn spends real GPT-6 Luna tokens |
| agent under test | `py` | `ara` for sub-agents, planning, or workflows |
| regression tests | off | `with tests`: one failing Playwright test per confirmed bug, in `$RUN` |

If the user named a PR, branch, or diff, inspect it first and aim charters at what changed.

## 1. Ground rules

- **Never edit tracked source files.** Everything goes under `$RUN`, never `/tmp`. (See `references/simulator-and-playwright.md` for the narrow, temporary `ara-web/dist/index.html` readout exception on private runs.)
- **Respect shared infrastructure** (`common.md` § "Shared infrastructure etiquette"): **never** kill processes by name/pattern (`pkill`, `killall`), never start a second `ara serve` for an existing run, boot **at most one simulator at a time**, and always call `device_close(shutdown=true)` before switching or finishing.
- **The agent under test has a real shell** in `$ARA_QA_WORKSPACE`. Never approve commands targeting paths outside it.
- **No evidence, no bug.** Every finding needs screenshots, traces, JSON, or logs under `$RUN/evidence/`. **Inspect every screenshot you take** (read the PNG); an uninspected screenshot is not evidence.
- **Always state the verification tier.** Every Apple-device finding MUST record whether it was confirmed on a **real iOS Simulator** (device, iOS version, orientation/pose, Safari tab vs standalone PWA) or seen **only in emulation** (Playwright WebKit/Chromium).
- **Reproduce twice** from a clean state, or report as flaky with hit rate. A layout defect seen on two devices, or twice on one, counts as reproduced.
- **Label root-cause guesses as guesses.**

## 2. Set up the run (once)

```bash
REPO=$(git rev-parse --show-toplevel); SHARED=$REPO/.agents/skills/ui-qa-shared; SKILL=$REPO/.agents/skills/ui-qa-web
RUN=$REPO/.qa-runs/$(date +%Y%m%d-%H%M%S)-web-<charters>
ARA_QA_TIMEBOX_MIN=<timebox> ARA_QA_TURN_BUDGET=<budget> $SHARED/scripts/start-ara.sh "$RUN" py
source "$RUN/env"

# Tier A (real iOS Simulators on macOS host)
$SKILL/scripts/sim-host.sh check
$SKILL/scripts/sim-host.sh list
SIM_URL="$($SKILL/scripts/sim-tunnel.sh start "$RUN")"   # reverse tunnel -> http://localhost:<port>

# Tier B (Playwright WebKit container for zero-turn matrix sweeps + desktop)
$SKILL/scripts/pw-webkit.sh start                        # first run pulls ~2 GB
```

Start every later shell command with `source "$RUN/env"` using the absolute run dir path (`start-ara.sh` and `sim-tunnel.sh` run in systemd user scopes so they survive turn boundaries).

1. Check `curl -s $ARA_QA_URL/health`: model must be `chatgpt:gpt-6-luna`, effort `high`. If turn 1 fails auth, write `BLOCKED.md` and tell the user to run `uv run ara login chatgpt`. Never switch models.
2. **Discover the Mac host in T3 Code:** call `device_list` and find the host with `ios: available: true` (never hard-code `hostId`). If a required simulator shows `never-booted` in `sim-host.sh list`, run `$SKILL/scripts/sim-host.sh ensure <id-or-name>` (~1–2 min) and re-run `device_list`. If Tier A is unavailable, document the exact error once and fall back to Tier B (marking Apple findings `emulation only`; if `pw-webkit.sh` also fails, pass `--engine chromium` and note it).
3. Read relevant UI sources (`ara-web/src/App.svelte`, `components/`, `lib/stores/`, `sheet.css`, `app.css`, `styles/`, `index.html`, `public/sw.js`) for breakpoints (`34rem` bottom sheets, `60rem` / `960px` desktop sidebar), `visualViewport` pinning, hover-only affordances, and dialog/focus logic. Write `$RUN/plan.md` with 20–40 concrete attack ideas tagged by charter, device, and tier.
4. Start `$RUN/log.md` (format in `common.md`).

## 3. Tool quick-reference

Read [references/simulator-and-playwright.md](references/simulator-and-playwright.md) before driving simulators or Playwright scripts for the full command loops, iOS 27 Share Sheet / standalone PWA flow, simulator quirks, and custom Playwright helpers.

- **Tier A (`agent-device`):** `device_list` → `device_open(hostId, deviceId)` → run returned `AD` binary (`open com.apple.mobilesafari`, `open com.apple.mobilesafari "$SIM_URL/"`, `snapshot -i`, `press ... --settle`, `screenshot ... --pixel-density 2`, `orientation ...`, `fold open|closed`, `record start/stop`) → `device_close(shutdown=true)`. Use T3 Code Web (`http://100.65.51.20:3773/`) in Safari on the same simulator only as an iOS WebKit sanity-check oracle (never file design differences as `QA-<n>` bugs; use `ui-benchmark-t3`).
- **Tier B (`web.mjs` & `matrix.mjs`):** `node $SKILL/scripts/web.mjs "$RUN" --label <name> --device <id> --prompt "..." --axe` for live scenarios; `node $SKILL/scripts/matrix.mjs "$RUN" --label <name> --from <prev> --devices all --axe` for zero-turn multi-device sweeps + `contact-sheet.png`. Always visually inspect contact sheets and verify Apple hits on Tier A.
- **Tier C (`preview_*`):** Optional desktop visual check or MP4 recording of interaction bugs.

## 4. Session loop

1. Set up (§2), then **`chrome`**: compare every visible label against `/health` on desktop (Tier B) and on a real iPhone Simulator (Tier A).
2. **Baseline sweep:** run `matrix.mjs --home --devices all` (Tier B, zero turns) and inspect `contact-sheet.png`; open `$SIM_URL/` on your first Tier A simulator to check Safari chrome, safe areas, and keyboard before spending turns.
3. **Loop until `qa-gate.sh` prints `GATE: PASS`:**
   - Execute the next `plan.md` attack **live** (one Ara turn at a time, wait for idle) on a Tier A simulator or Tier B desktop, rotating through device extremes (`references/charters.md`).
   - After any scenario producing a new thread state, sweep with `matrix.mjs --from <label>` (zero turns), inspect the contact sheet, and verify Apple-device hits and keyboard/safe-area/PWA states on Tier A (one booted simulator at a time; `device_close(shutdown=true)` before switching).
   - Log every action. Isolate defects immediately, reproduce twice, record as `QA-<n>` (explicitly naming `real iOS Simulator` vs `emulation only`), and add follow-ups to `plan.md`.
   - Run `qa-gate.sh` whenever considering wrapping up.
4. Write regression tests if requested (`with tests`).
5. Write `$RUN/REPORT.md` from `$SHARED/references/report-template.md`. The coverage table **must include the device × orientation grid** (rows: every device in `devices.json`; columns: `Simulator (P / L)`, `Standalone PWA`, `Emulation (P / L)`, `Rotate`, `Fold`, `Live run`). Put `appWideProblems` on one line above the grid and only device-specific defects inside cells.
6. **Teardown** (only after the report, and never on a shared run owned by another agent):
   - `device_close(shutdown=true)` for your open simulator.
   - `$SKILL/scripts/sim-tunnel.sh stop "$RUN"`
   - `$SHARED/scripts/stop-ara.sh "$RUN"` (leave the shared WebKit container running).
   - Reply with the report path, findings table, top 3 issues, and device grid summary.
