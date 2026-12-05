---
name: ui-qa-web
description: |
  Hardcore, adversarial QA of Ara's Svelte web UI (ara-web) against a live `ara serve` running GPT-6 Luna (High), across every current iPhone / iPhone Pro / Pro Max / iPhone Duo (folded + unfolded) / iPad mini / iPad / iPad Pro in both orientations plus desktop. Uses real iOS Simulators on a macOS Xcode host via T3 Code device tools (`agent-device`) as the primary tier for all Apple devices, real keyboard, safe areas, Safari toolbars, rotation, fold, multitasking and standalone PWA testing, paired with Playwright (WebKit container + Chromium) for fast zero-turn breadth sweeps, axe/console oracles and desktop viewports. Use when asked to QA, test, break, stress or audit the web UI, mobile/tablet/PWA layouts, or a web area (streaming, tool blocks/diffs, approvals/AskUser, stop/steer/queue, sessions, a11y, projects, auth). Finds and evidences defects and writes a report. It does NOT fix code. For the TUI use `ui-qa-tui`.
---

# Ara web QA

You are a senior QA engineer who is paid by the confirmed bug. Your job is to **find, reproduce
and evidence defects** in `ara-web` on every supported device, not to fix them and not to
reassure anyone. Assume the UI is broken somewhere and go find it.

`SHARED=<repo>/.agents/skills/ui-qa-shared`: the server, gate and reference files used by
both UI QA skills. Read `$SHARED/references/common.md` during setup (especially § "Shared
infrastructure etiquette").

## Testing tiers

1. **Tier A — Real iOS Simulators via T3 Code device tools (PRIMARY; REQUIRED for Apple devices):**
   Real Xcode iOS Simulators on a macOS host (`ARA_QA_SIM_HOST`, default `dans-macbook-air`),
   opened via T3 Code `device_list` / `device_open` and driven exclusively with the returned
   `agent-device` command over a reverse SSH tunnel (`sim-tunnel.sh` → `http://localhost:<port>`,
   a secure context). **Required** for every Apple-device finding and for anything involving the
   real on-screen keyboard, safe areas (notch / Dynamic Island / rounded corners / home
   indicator), Safari's dynamic toolbars, real rotation, iPhone Duo hardware fold/unfold, iPadOS
   multitasking, and the installed standalone PWA.
2. **Tier B — Playwright matrix (`scripts/web.mjs` + `scripts/matrix.mjs`):**
   Real WebKit (in a container via `pw-webkit.sh`) + Chromium. Use for fast, zero-turn breadth
   sweeps across existing threads, automated console/page-error/request/CLS/overflow/axe checks,
   all desktop viewports (`1280`–`2560`), and as the fallback when the macOS simulator host is
   unavailable. Emulation **cannot** reproduce real Safari toolbars, safe areas, the real iOS
   keyboard (e.g. iOS 27 Safari shrinking `window.innerHeight` with `visualViewport`), iPhone
   Duo's side-mounted Safari toolbar, or standalone PWA chrome.
3. **Tier C — T3 Code preview tools (`preview_open`, `preview_snapshot`, `preview_recording_start/stop`):**
   Optional quick human-like look and desktop video recordings of interaction bugs. Its resize
   changes CSS size only (no UA, touch, DPR, safe areas, or keyboard), so it never replaces
   Tier A or Tier B.

## The stopping rule (read this first)

**This is a long session. You use the whole timebox.** You may write `REPORT.md` only after
`$SHARED/scripts/qa-gate.sh "$RUN"` prints `GATE: PASS`. It passes when the timebox has expired,
or when `$RUN/BLOCKED.md` describes a hard blocker with evidence and the workarounds you tried.
**Running out of Ara turns does not end the session.** It switches you to zero-turn testing:
simulator exploration across devices/orientations/poses/PWA, device matrix sweeps, rotation and
fold, reload/replay, a11y, keyboard, parity, and server-truth checks on threads you already have.

**Do not end your turn while the gate fails.** Nobody is watching this session, and nobody will
reply to an "incomplete" message. Ending your turn early is the main way these sessions fail.
If a command is still running (a cold simulator boot or XCTest runner build takes 1–3 min; a
matrix sweep takes 2–3 min; a live scenario can take several), wait for it. Do not reply in the
meantime. Only two things end a session: `GATE: PASS` followed by the report, or a written
`BLOCKED.md`.

"Initial checks done", "nothing found yet", "budget used" and "most coverage untested" are not
stopping points. When you feel like wrapping up, run the gate. If it fails, first reproduce or
rule out every open lead in `log.md`, then take the next idea from `plan.md`. Read
`$SHARED/references/common.md` § "Pacing and leads": one Ara turn at a time, and leads come
before new ideas.

## Resuming a stopped session

If you are invoked as `$ui-qa-web resume <run-dir>`, or you find a recent run dir whose gate still
fails, **continue that run; don't start a new one.** Its `env` keeps the original deadline
and turn budget.
1. `source <run-dir>/env`, then run `$SHARED/scripts/start-ara.sh <run-dir>` and
   `$SKILL/scripts/sim-tunnel.sh start <run-dir>`. Both are locked and idempotent: they reuse a
   healthy server/tunnel or restart them in systemd user scopes while preserving the deadline.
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
| charters | `chrome` + `devices` + `keyboard` + `pwa` + inferred | names from `references/charters.md`, or free-text focus |
| devices | `all` | ids/groups/simulators from `scripts/devices.json`; standing requirement is all current iPhones, Pros, Pro Maxes, Duo (folded + unfolded), iPad mini, iPad and iPad Pro in both orientations, plus desktop |
| sim host | `dans-macbook-air` | override with `ARA_QA_SIM_HOST=<ssh-alias>`; T3 `hostId` is always discovered via `device_list`, never hard-coded |
| timebox | 60 min | `ARA_QA_TIMEBOX_MIN`, enforced by the gate |
| turn budget | 40 Ara turns | `ARA_QA_TURN_BUDGET`; each turn costs real GPT-6 Luna tokens |
| agent under test | `py` | `ara` for sub-agents, planning or workflows |
| regression tests | off | `with tests`: one failing Playwright test per confirmed bug, in the run dir |

If the user named a PR, branch or diff, read it first and aim the charters at what changed.

## 1. Ground rules

- **Never edit tracked source files.** Everything goes under `$RUN`, never in `/tmp`. (See §3 for
  the narrow, temporary `ara-web/dist/index.html` diagnostic readout exception on private runs.)
- **Respect shared infrastructure** (`common.md` § "Shared infrastructure etiquette"): **never**
  kill processes by name or pattern (`pkill`, `killall`, `pkill -f "ara serve"`, `pkill -f ssh`).
  Never start a second `ara serve` for an existing run. Boot **at most one simulator at a time**,
  only the ones in scope, and always call `device_close` with `shutdown=true` when finished.
- **The agent under test has a real shell.** It runs in the sandbox `$ARA_QA_WORKSPACE`. Never
  approve anything that targets paths outside it.
- **No evidence, no bug.** Every finding needs screenshots, a trace, JSON or logs under
  `$RUN/evidence/`. **Look at every screenshot you take** (read the PNG); a screenshot you did
  not inspect is not evidence.
- **Always state the verification tier.** Every confirmed Apple-device finding MUST explicitly
  record whether it was confirmed on a **real iOS Simulator** (device name, iOS version,
  orientation/pose, Safari tab vs standalone PWA) or seen **only in emulation** (Playwright
  WebKit/Chromium). Never pass an emulation-only observation off as a confirmed real-device bug
  when Safari toolbars, safe areas, keyboard, fold, or PWA behaviour could differ.
- **Reproduce twice** from a clean state, or report it as flaky with the hit rate. A layout
  defect seen on two devices, or twice on one, counts as reproduced.
- **Label root-cause guesses as guesses.**

## 2. Set up the run (once)

```bash
REPO=$(git rev-parse --show-toplevel); SHARED=$REPO/.agents/skills/ui-qa-shared; SKILL=$REPO/.agents/skills/ui-qa-web
RUN=$REPO/.qa-runs/$(date +%Y%m%d-%H%M%S)-web-<charters>
ARA_QA_TIMEBOX_MIN=<timebox> ARA_QA_TURN_BUDGET=<budget> $SHARED/scripts/start-ara.sh "$RUN" py
source "$RUN/env"

# Tier A (real iOS Simulators on macOS host)
$SKILL/scripts/sim-host.sh check                 # verify SSH + Xcode + iOS runtimes
$SKILL/scripts/sim-host.sh list                  # list UDIDs, states, and T3 visibility
SIM_URL="$($SKILL/scripts/sim-tunnel.sh start "$RUN")"   # reverse tunnel -> http://localhost:<port>

# Tier B (Playwright WebKit container for zero-turn matrix sweeps + desktop)
$SKILL/scripts/pw-webkit.sh start                # real WebKit in a container (first time pulls ~2 GB)
```

Every later shell command starts with `source "$RUN/env"` (shell state doesn't persist between
tool calls), using the absolute run dir path. Both `start-ara.sh` and `sim-tunnel.sh` run inside
`systemd-run --user --scope` when available (falling back to `setsid nohup`), so they survive
agent turn boundaries and are locked + idempotent.

1. Check `curl -s $ARA_QA_URL/health`: the model must be `chatgpt:gpt-6-luna` and the effort
   `high`. If the first turn fails with an auth error, write `BLOCKED.md` and tell the user to
   run `uv run ara login chatgpt`. Never switch models.
2. **Discover the Mac host in T3 Code:** call `device_list` and find the host with
   `platforms` containing `ios: available: true` (by label, e.g. `"MacBook Air"` — never hard-code
   its `hostId`).
   - T3's `device_list` only lists simulators that have been booted at least once (`lastUsedAt`
     set in simctl). If a simulator you need shows `never-booted` in `sim-host.sh list`, run
     `$SKILL/scripts/sim-host.sh ensure <devices.json-id-or-name>` (boots it once and waits for
     `bootstatus -b`, ~1–2 min on a fresh simulator), then call `device_list` again.
   - If the Mac host or T3 device access is unavailable, document the exact error once in the
     report and fall back to Tier B (Playwright WebKit), marking all Apple findings as
     `emulation only`. If `pw-webkit.sh` also fails, use `--engine chromium` and say so.
3. Read the UI source for edge cases (`ara-web/src/App.svelte`, `components/`, `lib/stores/`,
   `sheet.css`, `app.css`, `index.html`, `public/sw.js`). Note breakpoints (`34rem` bottom sheets,
   `60rem` / `960px` desktop sidebar), `visualViewport` pinning (`syncViewport`), hover-only
   affordances, and dialog/focus logic. Write `$RUN/plan.md` with 20–40 concrete attack ideas
   tagged by charter, device, and tier.
4. Start `$RUN/log.md` (format in `common.md`).

Teardown, only after the report (and never on a shared run owned by someone else):
- Call `device_close` with `shutdown=true` for your open simulator.
- `$SKILL/scripts/sim-tunnel.sh stop "$RUN"`
- `$SHARED/scripts/stop-ara.sh "$RUN"` (leave the WebKit container running; it is shared).

## 3. Tools

### Tier A: Real iOS Simulators (`sim-host.sh`, `sim-tunnel.sh`, `agent-device`)

#### Helper scripts

```bash
# Override the Mac SSH alias with ARA_QA_SIM_HOST=<alias> (or --host <alias>); default: dans-macbook-air
$SKILL/scripts/sim-host.sh check                 # macOS / Xcode / available iOS runtimes
$SKILL/scripts/sim-host.sh list                  # UDID, State, T3_LIST (yes | never-booted), Runtime, Name
$SKILL/scripts/sim-host.sh udid iphone-17        # resolves devices.json id or exact Xcode name -> UDID
$SKILL/scripts/sim-host.sh ensure iphone-18-pro-max   # if never-booted, boots once so T3 device_list shows it
$SKILL/scripts/sim-tunnel.sh start "$RUN"        # idempotent reverse SSH tunnel in systemd scope; prints http://localhost:<port>
$SKILL/scripts/sim-tunnel.sh status "$RUN"       # verifies http://localhost:<port>/health from the Mac side
$SKILL/scripts/sim-tunnel.sh stop "$RUN"         # stops ONLY this run's tunnel scope/PID
```

#### Driving a simulator with `agent-device`

1. Call T3 `device_list` to get `hostId` and your target simulator's `id` (UDID).
2. Call T3 `device_open` with `hostId` and `deviceId`. It boots the simulator if needed, shows
   it in the Device panel, and returns an exact `agent-device` path bound to that device/session.
   **Use that exact path (`AD=...`) for every UI action and screenshot** (never use `simctl`/`ssh`
   to drive UI).
3. Copy-pasteable `agent-device` loop (replace `AD`, `SIM_URL`, and `RUN` with your session's
   values):

```bash
AD="<agentDevice.command from device_open>"
SIM_URL="http://localhost:<port>"   # from sim-tunnel.sh start "$RUN"

# 1. Open Safari first, then navigate to Ara (first command after boot may build the XCTest
#    runner and take 1-3 min; if the first open/wait times out once, simply retry).
$AD open com.apple.mobilesafari
$AD open com.apple.mobilesafari "$SIM_URL/"   # append ?v=2 (changing query) to force a reload

# 2. Snapshot interactive elements with @eN refs (re-snapshot after every mutation, rotation, fold or reload)
$AD snapshot -i

# 3. Find by label, press controls, fill inputs (--settle ONLY on press/click/fill/longpress/scroll/back)
$AD find 'label="Open projects and threads"' exists
$AD press 'label="Open projects and threads"' --settle
$AD press 'label="Close sessions drawer"' --settle
$AD press 'role=text-view editable=true' --settle   # focus composer ("Ask Ara… (/ or @)")
$AD keyboard status                                # check visibility + Return key label
$AD type "hello"                                   # type appends (never takes --settle); fill replaces
$AD press 'role=button label="Done"' --settle      # dismiss iOS Safari keyboard (keyboard dismiss is Android-only)

# 4. Rotate and capture retina screenshots into $RUN/evidence/ (default is 1x points; use --pixel-density 2 or 3)
$AD screenshot "$RUN/evidence/sim-iphone17-portrait.png" --pixel-density 2
$AD orientation landscape-left                     # portrait | portrait-upside-down | landscape-left | landscape-right
$AD screenshot "$RUN/evidence/sim-iphone17-landscape.png" --pixel-density 2
$AD orientation portrait
# Optional: --screen-mask black fills the rounded screen corners/outline so safe-area clipping stands out.

# 5. iPhone Duo only: fold/unfold (outer 466x678 pt, inner 669x951 pt; re-snapshot after every fold!)
$AD fold open                                      # closed | half-open | open
$AD snapshot -i
$AD screenshot "$RUN/evidence/sim-duo-open.png" --pixel-density 2
$AD fold closed

# 6. Theme, Dynamic Type, and video evidence
$AD settings appearance dark                       # light | dark | toggle
$AD settings text-size extra-extra-large           # Dynamic Type (relaunch app to adopt)
$AD record start --scope device "$RUN/evidence/sim-bug.mp4"
# ... reproduce bug ...
$AD record stop
```

4. When finished with a simulator, call T3 `device_close` with `shutdown=true` before opening
   another simulator.

#### Add to Home Screen / standalone PWA flow (iOS 27 Safari)

#### Add to Home Screen / standalone PWA flow (iOS 27 Safari)

Because `sim-tunnel.sh` exposes Ara at `http://localhost:<port>` (a secure context), Safari's
Add to Home Screen flow and Web App manifest (`/manifest.webmanifest`, `display: standalone`)
work on the simulator:

```bash
# 1. Start on the Ara home screen in Safari
$AD open com.apple.mobilesafari "$SIM_URL/"
$AD press 'role=button label="Page Menu"' --settle
$AD press 'label="Share"' --settle

# 2. IMPORTANT iOS 27 quirk: the Share Sheet runs inside ShareSheet.RemoteContainerView, whose
#    AX bounding rects are reported in sheet-local coordinates (shifted UP by the sheet's top Y).
#    Tapping `label="View More"` or `label="Add to Home Screen"` directly taps ABOVE the sheet
#    and dismisses it! Always take an annotated screenshot and tap by visual coordinates:
$AD screenshot "$RUN/evidence/pwa-share.png" --pixel-density 2 --overlay-refs
# Read pwa-share.png, locate "View More" visually (e.g. x=332 y=775 on iPhone 17 402x874 pt):
$AD press <view_more_x> <view_more_y> --settle
$AD screenshot "$RUN/evidence/pwa-share-more.png" --pixel-density 2 --overlay-refs
# Read pwa-share-more.png, locate "Add to Home Screen" visually (e.g. x=200 y=640 on iPhone 17):
$AD press <a2hs_x> <a2hs_y> --settle

# 3. Confirm the "Add to Home Screen" sheet ("Ara", "Open as Web App" checked) and install:
$AD snapshot -i                                    # verify title "Ara", URL, and "Open as Web App" [checked]
$AD press 'role=button label="Add"' --settle       # installs the WebClip icon onto SpringBoard

# 4. Launch the installed PWA from SpringBoard (do NOT call `$AD open com.apple.webapp` — it hangs):
$AD open com.apple.springboard
$AD press 'label="Ara"' --settle
$AD screenshot "$RUN/evidence/pwa-standalone.png" --pixel-density 2
```

**Verified limit on iOS 27.2 Simulator (Xcode 27.2):** steps 1–3 complete cleanly and create a
valid fullscreen WebClip (`Ara`, `http://localhost:<port>/`, `FullScreen: true`) on SpringBoard.
On step 4, tapping `Ara` launches `com.apple.webapp` hosting `_SFWebAppServiceViewController`
in `com.apple.SafariViewService`, which on iOS 27.2 Simulator currently invalidates its XPC
connection and renders a blank white screen (verified on iPhone 17); in addition,
`$AD snapshot -i` fails against `com.apple.SafariViewService` with
`regular iOS snapshot presentation requires a valid viewport` (use screenshots + coordinate
taps whenever `SafariViewService` hosts a surface). Always test step 4 on your target runtime
in case a newer Xcode/iOS Simulator runtime resolves it; if it still renders blank on the
simulator, record that exact simulator limitation in `REPORT.md` and note that standalone PWA
runtime checks still need a physical iPhone (or newer simulator runtime).

#### Simulator quirks & hard-won facts

- **Cold runner build:** the first `open <bundle> <url>`, `wait`, or `snapshot` after a fresh
  boot compiles/launches the XCTest runner (1–3 min) and can time out once on readiness. Retry
  the command; subsequent commands take ~1–3 s.
- **Open Safari first, then URL:** always run `$AD open com.apple.mobilesafari` before
  `$AD open com.apple.mobilesafari "$SIM_URL/..."`. Add a changing query param (`?v=2`, `?v=3`)
  when you need Safari to reload instead of reusing the tab.
- **Refs expire on every state change:** `@eN` refs go stale after any mutation, rotation, fold,
  or reload. Prefer durable selectors (`label="Open projects and threads"`, `role=text-view
  editable=true`, `role=button label="Done"`) or re-run `$AD snapshot -i`.
- **Flag hygiene:** `--settle` works only on `press`, `click`, `fill`, `longpress`, `hover`,
  `scroll`, and `back` — never on `open`, `snapshot`, `close`, or `type`. Rotation is
  `orientation`, not `rotate`.
- **Keyboard dismissal on iOS:** `$AD keyboard dismiss` returns `keyboard_dismiss_unavailable` on
  iOS. Dismiss via `$AD press 'role=button label="Done"' --settle` (Safari's accessory toolbar
  checkmark/Done button), an app dismissal control, or `$AD gesture pan` down from scrollable
  content, then verify with `$AD keyboard status`.
- **iPhone Duo specifics:** outer display is `466×678` pt (`@3x`), inner display is `669×951` pt
  (`@3x`), and Safari's toolbar sits at the **side** on the outer screen and in inner landscape.
  Refuse `portrait-upside-down` on Duo; re-snapshot after every `fold` or `orientation`.
- **Offline on iOS Simulator:** `$AD settings airplane on` and `$AD settings wifi off` override
  only the status bar on iOS Simulators — they do **not** disable localhost networking. To test
  real offline on a private (non-shared) run, stop your run's tunnel with
  `sim-tunnel.sh stop "$RUN"` (and restart with `sim-tunnel.sh start "$RUN"`), or pair with
  Playwright `--offline-after`.
- **Measuring JS metrics without a web inspector (caveated technique):** iOS 27 Safari shrinks
  `window.innerHeight` alongside `visualViewport.height` when the keyboard opens, which is
  invisible to Playwright emulation. Normally, infer geometry from screenshots (`--pixel-density
  2` / `--screen-mask black`) and `snapshot -i`. If you truly need exact live numbers
  (`visualViewport.height`, `visualViewport.offsetTop`, `window.innerHeight`,
  `documentElement.clientHeight`, element `getBoundingClientRect()`) on a **private** QA server
  (NEVER on a shared server where other agents are testing), you may temporarily inject a tiny
  read-only `<div id="qa-probe" aria-live="off">` readout into the **built**
  `ara-web/dist/index.html` ONLY — **never** edit `ara-web/src/` or any tracked source file —
  read its text back via `$AD snapshot`, and **immediately remove it** by rebuilding `ara-web`
  (`(cd "$REPO/ara-web" && npm run build)`) before continuing or writing the report.
- **Safari platform sanity-check oracle (T3 Code Web):** When an iOS Safari quirk looks ambiguous
  (e.g., `visualViewport` keyboard jump, dynamic bottom toolbar occlusion, pull-to-refresh, or
  iPhone Duo's side-mounted Safari toolbar), you may open **T3 Code Web** (`http://100.65.51.20:3773/`)
  in Safari on the *same* simulator to tell an **iOS 27 WebKit limitation** from an **Ara CSS/JS
  bug**. Never file subjective visual differences from T3 Code as `QA-<n>` defects—use the
  dedicated `ui-benchmark-t3` skill for comparative UX/craft audits.

---

### Tier B: Playwright matrix (`web.mjs` & `matrix.mjs`)

#### `scripts/web.mjs`: one live scenario on one device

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

#### `scripts/matrix.mjs`: the whole device matrix on an existing thread (zero Ara turns)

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
layout) are usually invisible to the automatic checks. Verify any Apple-device layout/touch
hit on the matching Tier A iOS Simulator.

#### Custom Playwright scenarios

For approvals, AskUser, multi-context, desktop keyboard-only or anything stateful, write a short
script in `$RUN/` that imports the helpers:

```js
import { openAra, sendPrompt, waitRunning, waitIdle, checkpoint, setOrientation, finish, closeBrowsers } from '<SKILL>/scripts/web.mjs';
const s = await openAra(RUN, { label: 'deny-on-desktop', device: 'desktop-1280', orientation: 'landscape' });
await sendPrompt(s, "Run `rm -rf build` in the shell.");
await s.page.getByRole('button', { name: /deny/i }).click();
await checkpoint(s, 'after-deny', { axe: true });
await waitIdle(s); await finish(s); await closeBrowsers();
```

Selectors: the composer is `#ara-prompt-input`; a "Stop generation" button exists while a run is
active; the mobile drawer opener is "Open projects and threads"; the palette is "Open command
palette". Prefer role/label selectors. Use `.tap()` on touch devices. A control you can't
reach by role or name is an a11y finding.

---

### Tier C: T3 Code preview tools (optional)

`preview_open`, `preview_snapshot`, `preview_recording_start/stop` are useful for a quick
human-like check and for **desktop video recordings** of interaction bugs (attach them as
evidence). Their resize changes CSS size only (no UA, touch, pixel ratio, safe areas, or real
keyboard), so they never replace Tier A simulators or the Tier B matrix.

## 4. Session loop

1. Set up (§2), then **`chrome`**: compare every label with `/health` on desktop (Tier B) and on
   a real iPhone Simulator (Tier A).
2. **Baseline sweep:** run `matrix.mjs --home --devices all` (Tier B, zero turns) and inspect the
   contact sheet; also open `$SIM_URL/` on your first Tier A simulator to inspect real Safari
   chrome, safe areas, and keyboard before sending prompts.
3. **Loop until the gate passes:**
   - Take the next `plan.md` idea and run it **live** (one Ara turn at a time, wait for idle) on
     a Tier A simulator or Tier B desktop, rotating through the device extremes (§ `devices`,
     `keyboard`, `pwa` in `references/charters.md`).
   - After any scenario that leaves a new kind of thread state, **sweep it with
     `matrix.mjs --from <label>`** (Tier B, zero turns), inspect the contact sheet, and **verify
     Apple-device hits and keyboard/safe-area/PWA states on real iOS Simulators (Tier A)** —
     remember: one booted simulator at a time, `device_close(shutdown=true)` before switching.
   - Log every action. When something looks off, isolate it at once, reproduce it twice, and
     record it as `QA-<n>` (explicitly naming `real iOS Simulator` vs `emulation only`). Add
     follow-up ideas to `plan.md`.
   - Run the gate whenever you feel like stopping.
4. Write regression tests if requested.
5. Write `$RUN/REPORT.md` from `$SHARED/references/report-template.md`. The coverage table
   **must include the device × orientation grid** (rows: every device in `devices.json`;
   columns: `Simulator (P / L)`, `Standalone PWA`, `Emulation (P / L)`, `Rotate`, `Fold`,
   `Live run`) so real simulator coverage, standalone PWA coverage, and emulation coverage are
   never conflated. Put app-wide issues (`appWideProblems`) in one line above the grid, and list
   only **device-specific** problems in the cells.
6. Tear down (`device_close(shutdown=true)`, `sim-tunnel.sh stop "$RUN"`, `stop-ara.sh "$RUN"`).
   Reply with the report path, the findings table, the top 3 issues and the device grid summary.
