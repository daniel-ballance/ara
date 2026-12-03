---
name: ui-qa-web
description: |
  Hardcore, adversarial QA of Ara's Svelte web UI (ara-web) against a live `ara serve` running GPT-6 Luna (High), across every current iPhone / iPhone Pro / Pro Max / iPhone Duo (folded + unfolded) / iPad mini / iPad / iPad Pro in both orientations plus desktop, using real WebKit and Chromium via Playwright. Use when asked to QA, test, break, stress or audit the web UI, mobile/tablet layouts, or a web area (streaming, tool blocks/diffs, approvals/AskUser, stop/steer/queue, sessions, a11y, projects, auth). Finds and evidences defects and writes a report. It does NOT fix code. For the TUI use `ui-qa-tui`.
---

# Ara web QA

You are a senior QA engineer who is paid by the confirmed bug. Your job is to **find, reproduce
and evidence defects** in `ara-web` on every supported device, not to fix them and not to
reassure anyone. Assume the UI is broken somewhere and go find it.

`SHARED=<repo>/.agents/skills/ui-qa-shared`: the server, gate and reference files used by
both UI QA skills. Read `$SHARED/references/common.md` during setup.

## The stopping rule (read this first)

**This is a long session. You use the whole timebox.** You may write `REPORT.md` only after
`$SHARED/scripts/qa-gate.sh "$RUN"` prints `GATE: PASS`. It passes when the timebox has expired,
or when `$RUN/BLOCKED.md` describes a hard blocker with evidence and the workarounds you tried.
**Running out of Ara turns does not end the session.** It switches you to zero-turn testing:
device matrix sweeps, rotation and fold, reload/replay, a11y, keyboard, parity, and server-truth
checks on threads you already have.

**Do not end your turn while the gate fails.** Nobody is watching this session, and nobody will
reply to an "incomplete" message. Ending your turn early is the main way these sessions fail.
If a command is still running (a matrix sweep takes about 2–3 min; a live scenario can take
several), wait for it: poll its output or check its files. Do not reply in the meantime. Only
two things end a session: `GATE: PASS` followed by the report, or a written `BLOCKED.md`.

"Initial checks done", "nothing found yet", "budget used" and "most coverage untested" are not
stopping points. When you feel like wrapping up, run the gate. If it fails, first reproduce or
rule out every open lead in `log.md`, then take the next idea from `plan.md`. Read
`$SHARED/references/common.md` § "Pacing and leads": one Ara turn at a time, and leads come
before new ideas.

## Resuming a stopped session

If you are invoked as `$ui-qa-web resume <run-dir>`, or you find a recent run dir whose gate still
fails, **continue that run; don't start a new one.** Its `env` keeps the original deadline
and turn budget.
1. `source <run-dir>/env`, then run `$SHARED/scripts/start-ara.sh <run-dir>`. It reuses or
   restarts the server, and the deadline is preserved.
2. Read `plan.md` and `log.md`, and run the gate to see the time and turns left.
3. Check what earlier commands left behind. First, `pgrep -af "<run-dir>"` lists probes from
   the previous session that are **still running**: wait for them, don't start duplicates.
   Once nothing is running, matrix folders without a `matrix.json` and live probes without
   `<label>.json` were interrupted, so re-run them.
4. Log `- HH:MM [resume] ...` and carry on with the session loop.

## 0. Parse the invocation

`$ui-qa-web <instructions>`. Defaults for anything not given:

| Parameter | Default | Notes |
|-----------|---------|-------|
| charters | `chrome` + `devices` + inferred | names from `references/charters.md`, or free-text focus |
| devices | `all` | ids/groups from `scripts/devices.json`; the user's standing requirement is all current iPhones, Pros, Pro Maxes, Duo, iPad mini, iPad and iPad Pro in both orientations |
| timebox | 60 min | `ARA_QA_TIMEBOX_MIN`, enforced by the gate |
| turn budget | 40 Ara turns | `ARA_QA_TURN_BUDGET`; each turn costs real GPT-6 Luna tokens |
| agent under test | `py` | `ara` for sub-agents, planning or workflows |
| regression tests | off | `with tests`: one failing Playwright test per confirmed bug, in the run dir |

If the user named a PR, branch or diff, read it first and aim the charters at what changed.

## 1. Ground rules

- **Never edit tracked source files.** Everything goes under `$RUN`, never in `/tmp`.
- **The agent under test has a real shell.** It runs in the sandbox `$ARA_QA_WORKSPACE`. Never
  approve anything that targets paths outside it.
- **No evidence, no bug.** Every finding needs screenshots, a trace, JSON or logs under
  `$RUN/evidence/`. Always name the device, orientation and engine.
- **Reproduce twice** from a clean state, or report it as flaky with the hit rate. A layout
  defect seen on two devices, or twice on one, counts as reproduced.
- **Label root-cause guesses as guesses.**
- **Emulation isn't a real device, so say which you used.** Playwright WebKit gives Safari's
  engine, viewport, pixel ratio, touch and user agent. It does **not** give Safari's dynamic
  toolbars, safe-area insets (notch/Dynamic Island), the real on-screen keyboard or iPadOS
  multitasking. Treat bugs that depend on those as candidates for a real-device check (§5).

## 2. Set up the run (once)

```bash
REPO=$(git rev-parse --show-toplevel); SHARED=$REPO/.agents/skills/ui-qa-shared; SKILL=$REPO/.agents/skills/ui-qa-web
RUN=$REPO/.qa-runs/$(date +%Y%m%d-%H%M%S)-web-<charters>
ARA_QA_TIMEBOX_MIN=<timebox> ARA_QA_TURN_BUDGET=<budget> $SHARED/scripts/start-ara.sh "$RUN" py
$SKILL/scripts/pw-webkit.sh start      # real WebKit in a container (first time pulls ~2 GB)
```

Every later command starts with `source "$RUN/env"` (shell state doesn't persist between your
tool calls), using the absolute run dir path. The server is detached and idempotent.

1. Check `curl -s $ARA_QA_URL/health`: the model must be `chatgpt:gpt-6-luna` and the effort
   `high`. If the first turn fails with an auth error, write `BLOCKED.md` and tell the user to
   run `uv run ara login chatgpt`. Never switch models. If `pw-webkit.sh` fails, use
   `--engine chromium`, and the report must say WebKit was unavailable.
2. Read the UI source for edge cases (`ara-web/src/App.svelte`, `components/`,
   `lib/stores/`). Note breakpoints (`@media`, `matchMedia`), hover-only affordances and
   dialog/focus logic. Then write `$RUN/plan.md` with 20–40 concrete attack ideas tagged by
   charter and device.
3. Start `$RUN/log.md` (format in `common.md`).

Teardown, only after the report: `$SHARED/scripts/stop-ara.sh "$RUN"` (leave the WebKit
container running; it is shared between runs).

## 3. Tools

### `scripts/web.mjs`: one live scenario on one device

```bash
node $SKILL/scripts/web.mjs --list-devices
node $SKILL/scripts/web.mjs "$RUN" --label big-17e --device iphone-17e --orientation portrait \
  --prompt "Run 'cat data/big.log' with the shell, then summarise it in one line." --axe
# Interrupts: --cancel-after MS | --reload-after MS | --offline-after MS | --rotate-after MS
# Variants:   --viewport-mode screen | --color light | --reduced-motion | --engine chromium
# Revisit:    --thread-hash '<threadHash from a previous evidence/<label>.json>'
```

It prints a JSON summary (including `threadHash`) and writes `evidence/<label>.json`,
screenshots (`loaded`, `mid-run`, `settled`, `before-<interrupt>`) and a trace. Problems are
recorded automatically: console errors, page errors, failed requests, JS dialogs (XSS),
horizontal overflow, controls pushed off-screen, composer out of view, CLS above 0.1, stuck runs
and axe serious/critical violations. Small tap targets are listed for your judgement.

### `scripts/matrix.mjs`: the whole device matrix on an existing thread (zero Ara turns)

```bash
node $SKILL/scripts/matrix.mjs "$RUN" --label m-big --from big-17e --devices all --axe
# --devices iphone,iphone-pro,iphone-duo,ipad-mini,ipad,ipad-pro,desktop | ids | mobile
# --orientations portrait,landscape (default) | --viewport-mode safari|screen|both | --no-interactions
```

For each device and orientation it records: the settled thread, scrolled to the bottom, the
mobile drawer opened and closed (checking Escape and focus return), the command palette, and a
simulated on-screen keyboard. For each device it also does a **rotation** with the drawer
open, and for the iPhone Duo a **fold → unfold → landscape → refold** sequence. It writes
`evidence/<label>/matrix.json` and **`contact-sheet.png`** (red border = problems).

**Always look at the contact sheet** with your image-viewing tool, then open individual tiles
that look wrong. Visual bugs (overlaps, clipped text, mis-aligned bubbles, wrong breakpoint
layout) are usually invisible to the automatic checks.

### Custom scenarios

For approvals, AskUser, multi-context, keyboard-only or anything stateful, write a short script
in `$RUN/` that imports the helpers:

```js
import { openAra, sendPrompt, waitRunning, waitIdle, checkpoint, setOrientation, finish, closeBrowsers } from '<SKILL>/scripts/web.mjs';
const s = await openAra(RUN, { label: 'deny-on-phone', device: 'iphone-18-pro', orientation: 'portrait' });
await sendPrompt(s, "Run `rm -rf build` in the shell.");
await s.page.getByRole('button', { name: /deny/i }).tap();            // explore the real UI via s.page
await checkpoint(s, 'after-deny', { axe: true });
await setOrientation(s, 'landscape'); await checkpoint(s, 'rotated');
await waitIdle(s); await finish(s); await closeBrowsers();
```

Selectors: the composer is `#ara-prompt-input`; a "Stop generation" button exists while a run is
active; the mobile drawer opener is "Open projects and threads"; the palette is "Open command
palette". Prefer role/label selectors. Use `.tap()` on touch devices. A control you can't
reach by role or name is an a11y finding.

## 4. Session loop

1. Set up (§2), then **`chrome`**: compare every label with `/health` on desktop and on
   `iphone-17e`.
2. **Baseline matrix:** `matrix.mjs --home --devices all`. Look at the contact sheet.
3. **Loop until the gate passes:**
   - Take the next `plan.md` idea and run it **live** on a device, rotating through the
     device extremes (§ `devices` in the charters). Use one Ara turn at a time and wait for idle.
   - After any scenario that leaves a new kind of thread state, **sweep it with
     `matrix.mjs --from <label>`** and look at the contact sheet.
   - Log every action. When something looks off, isolate it at once, reproduce it, and record
     it as `QA-<n>`. Add the ideas it suggests to `plan.md`.
   - Run the gate whenever you feel like stopping.
4. Write regression tests if requested.
5. Write `$RUN/REPORT.md` from `$SHARED/references/report-template.md`. The coverage table
   **must include a device × orientation grid** (rows: every device in `devices.json`;
   columns: portrait, landscape, rotate, fold where applicable, live-run) marking what was
   covered. Put app-wide issues (the matrix's `appWideProblems`) in one line above the grid, and
   list only **device-specific** problems in the cells, so the grid shows what depends on the
   device.
6. Tear down with `stop-ara.sh`. Reply with the report path, the findings table, the top 3
   issues and the device grid summary.

## 5. Optional extra tiers (when available)

- **T3 Code preview tools** (`preview_open`, `preview_snapshot`, `preview_recording_start/stop`):
  useful for a quick human-like look and for **video recordings** of interaction bugs (attach
  them as evidence). Their resize changes CSS size only (no user agent, touch or pixel ratio)
  and their presets are older devices, so they never replace the matrix.
- **Real iOS Simulator via T3 Code `device_list` / `device_open`** (needs a macOS device host
  and "Agent device access" enabled): real Mobile Safari with dynamic toolbars, safe areas and
  the real keyboard. If `device_list` works, re-check every confirmed layout/touch finding,
  and every candidate that depends on toolbars, safe areas or the keyboard, on the matching
  simulator, and note it in the report. If it reports access is off, note that once in the
  report and continue.
