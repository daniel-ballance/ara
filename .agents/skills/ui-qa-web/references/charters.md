# ara-web QA charters

Pick the charters the user named, or the ones closest to what changed. `chrome`, `devices`,
`keyboard`, and `pwa` (whenever mobile/Apple coverage is in scope) anchor every web session.
Each checklist is a starting point, not a ceiling: bugs cluster.

The device ids and exact Xcode simulator names come from `scripts/devices.json`
(`node scripts/web.mjs --list-devices`).

## `chrome`: static labels (always first)

- Compare every label in the header, sidebar, welcome, composer controls and status chips with
  `GET /health`: model, effort, permission mode, agent, workspace and path, branch, connection
  state. Check again after the first turn and after switching model, effort, mode or thread.
- Check how labels truncate on the narrowest device (`iphone-17e` portrait, 390×844) and the
  widest (`desktop-2560`).

## `devices`: resolutions, orientations, safe areas and fold (always)

The user's required coverage is every current iPhone, iPhone Pro, iPhone Pro Max, iPhone Duo
(folded and unfolded), iPad mini, iPad and iPad Pro, in **both orientations**, plus desktop.

- **Real iOS Simulator is REQUIRED for Apple devices.** Emulation (`matrix.mjs`) cannot reproduce
  Safari's dynamic toolbars, safe-area insets (notch / Dynamic Island / rounded corners / home
  indicator), the real iOS keyboard, iPhone Duo's hardware hinge and side-mounted Safari toolbar,
  iPadOS multitasking, or installed standalone PWA mode. Confirm every Apple-device finding on
  the matching simulator and record `simulator` vs `emulation only` in the report.
- **Zero-turn breadth sweep (`matrix.mjs`):** run `matrix.mjs` over `--devices all` after each
  scenario that leaves a new kind of thread state (long markdown, tool diffs, failed tool,
  pending approval, cancelled run, A2UI surface) to catch layout regressions, console/page
  errors, axe violations, and desktop breakpoints fast, then verify Apple-device hits on the
  simulator.
- **Breakpoint crossings:** `ara-web` switches menus/dialogs to bottom sheets below `34rem` and
  switches to the desktop sidebar at `60rem` (960px). iPad portrait (756–1032) vs landscape
  (1158–1376) and iPhone Duo folded (466×678) vs unfolded (669×951 portrait / 951×669 landscape)
  cross these boundaries. Rotate in place (`agent-device orientation portrait|landscape-left`)
  with a sheet, drawer, approval, AskUser card, or draft open; state (scroll position, draft
  text, open dialog) must survive cleanly in both directions. Also test **container-query
  squeezing on desktop** (e.g. Canvas split + sidebar narrowing `.workspace-column` below
  `34rem` on a `1440×900` viewport).
- **Fold / unfold (iPhone Duo simulator):** drive `agent-device fold closed|half-open|open` on
  the real `iPhone Duo` simulator (outer 466×678 pt, inner 669×951 pt; Safari toolbar sits at
  the side on the outer screen and in inner landscape). Re-snapshot after every fold — refs and
  coordinates die on a pose change. Verify draft text, scroll position, open sheets/drawers, and
  that no chrome collides with the side toolbar or hinge crease.
- **Safe areas and native feel (simulator):** check portrait and landscape on notched/Dynamic
  Island phones and iPads (`--screen-mask black` on screenshots exposes rounded corners). Watch
  for chrome clipped by the Dynamic Island, home indicator, or landscape side bars; whole-page
  rubber-banding; accidental pull-to-refresh; text-selection callouts on buttons/chrome;
  double-tap zoom; sticky `:hover` states; and tap targets below WCAG 2.5.8 (24×24 CSS px,
  judged with its spacing exception).
- **Live runs on devices:** run live scenarios on device extremes on real simulators (`iPhone 17e`
  or `iPhone 17` portrait, `iPhone 18 Pro Max` landscape, `iPhone Duo` closed & open,
  `iPad mini (A20 Pro)` portrait, `iPad Pro 13-inch (M5)` landscape) and desktop Chromium,
  including streaming, cancel, and mid-stream rotation/fold.
- **iPadOS multitasking (simulator):** test Slide Over / Split View / Stage Manager window
  widths if enabled on the iPad simulator, checking breakpoint transitions and sheet/popover
  behaviour.

## `keyboard`: real iOS on-screen keyboard and visual viewport (simulator required)

Playwright's viewport-shrink simulation does **not** reproduce iOS 27 Safari's keyboard
behaviour (on iOS 27 Safari, `window.innerHeight` shrinks alongside `visualViewport.height` when
the keyboard opens, which can break naive keyboard-detection heuristics). Test this on real iOS
Simulators across Safari tab **and** standalone PWA:

- **Contexts to test:** main composer (`Ask Ara…`), multi-line draft growth (6+ lines), slash
  (`/`) and file (`@`) autocomplete popovers while the keyboard is up, mobile drawer thread
  filter input, thread rename dialog/sheet, Add Project dialog, AskUser free-text input, and
  approval/settings sheets containing inputs.
- **Orientations and devices:** portrait and landscape on iPhone, iPhone Duo (closed and open),
  and iPad (full and floating/undocked keyboard if present).
- **What to verify:**
  - The focused field, send/stop button, and any open slash/`@` popover remain visible and
    unoccluded above the keyboard (no jumping off-screen, no overlapping behind the composer or
    Safari toolbar).
  - Dismissing the keyboard (via Hide Keyboard / Done key, tapping outside, or interactive
    scroll-pan dismissal) restores the shell height cleanly with no stuck blank gap, no residual
    `data-vv-pinned` offset, and no lost scroll position.
  - Rotating or folding while the keyboard is open leaves the layout and focused input intact.
  - Submitting with the keyboard Return/Send key works or inserts a newline consistently with
    mobile expectations (check `agent-device keyboard status` / `keyboard enter`).

## `pwa`: installed standalone Home Screen app (simulator required)

`ara-web` ships a web app manifest (`/manifest.webmanifest`, `display: standalone`), Apple
standalone metas (`viewport-fit=cover`, `apple-mobile-web-app-status-bar-style: black-translucent`),
and a network-first shell Service Worker (`/sw.js`). Because simulators reach `ara serve` at
`http://localhost:<port>` (a secure context), install and standalone mode work on real iOS
Simulators:

- **Install flow:** open `http://localhost:<port>/` in Mobile Safari on the simulator, open the
  Share sheet, choose **Add to Home Screen** (confirm title `Ara` and icon), and verify the web
  clip installs onto SpringBoard.
- **Standalone launch & safe areas:** open SpringBoard (`agent-device open com.apple.springboard`),
  launch the `Ara` Home Screen icon, and verify there is no Safari address/toolbar chrome, the
  status bar (`black-translucent`) doesn't overlap header controls, and `env(safe-area-inset-*)`
  keeps header, drawer, sheets, and composer clear of the Dynamic Island / notch, rounded corners,
  and home indicator in **both** portrait and landscape (and closed/open on iPhone Duo).
- **Keyboard in standalone mode:** standalone WebApps can differ from Safari tabs in
  `visualViewport` and `100dvh` handling. Re-test composer focus, multi-line typing, slash/`@`
  popovers, drawer filter input, and keyboard dismiss in standalone mode.
- **Navigation without browser chrome:** verify you can reach every screen (home, thread, drawer,
  changed files, diffs, settings, external links) and get back without Safari's Back/Forward
  buttons or pull-to-refresh getting stuck. External links must not trap the standalone window
  with no way back.
- **Lifecycle:** background the standalone app (`agent-device home`), reopen from SpringBoard or
  `app-switcher`, and cold-relaunch it. Verify active thread hash/state, theme, and SSE
  connection recover cleanly without duplicate messages or a blank white/dark flash.
- **Offline & reconnect:** verify `/sw.js` serves the cached shell when the server/tunnel drops
  and displays a clear disconnected/offline state rather than an unhandled crash; when
  connectivity returns, SSE reconnects without gaps or duplicates. Note: on iOS Simulators,
  `agent-device settings airplane on` / `settings wifi off` only override the status bar and do
  **not** cut localhost networking — test real offline by stopping a private run's tunnel
  (`sim-tunnel.sh stop "$RUN"` — never on a shared tunnel!) or complementing with Playwright
  `--offline-after`.
- **Update:** confirm reloading after a shell asset change picks up the new build (network-first
  `/sw.js`) without getting wedged on stale cached JS/CSS.

## `streaming`: streaming and rendering under load

- Very long responses (`cat data/big.log`): does scrolling stick to the bottom while streaming,
  and release when you scroll up? Measure input lag while streaming (type in the composer). Also
  inspect initial `scrollTop` immediately on thread hydration in WebKit (before programmatic
  scrolling), as WebKit hydration scroll timing differs from Chromium.
- Markdown edge cases: nested lists, a 30-column table (`data/wide.csv`), a 20k-character line,
  10 code languages, unterminated fences mid-stream, raw HTML, `<details>`.
- **Sanitisation:** render `docs/xss.html` as markdown and `[x](javascript:alert(1))` links. Any
  `dialog` event, script execution or `javascript:` navigation is **critical**.
- Unicode (`docs/unicode.md`): bidi, ZWJ emoji, combining marks, zero-width characters.
- Thinking blocks: expand and collapse while streaming.
- CLS during streaming. `layout-shift` problems above 0.1 must be reproduced, not left as
  "observations".

## `tools`: tool blocks and diffs

- Repeated edits: diff accuracy and +/- counts against `git -C $ARA_QA_WORKSPACE diff` and
  `git -C $ARA_QA_WORKSPACE diff --numstat`, highlighting, copy-diff output (read the clipboard
  via `page.evaluate(() => navigator.clipboard.readText())` after granting `clipboard-read`),
  collapse state across re-render.
- Huge output (`seq 1 200000`): truncation/spill messaging, scroll, memory and copy.
- Failing tools: error styling, no stuck spinner.
- Many tools in one turn: WorkGroup grouping and ordering.
- Deep path (`deep/...`): truncation, plus a way to see the full path (tooltip, or on touch
  devices, which have no hover).

## `interrupts`: approvals, AskUser, stop, steer and queue

- Approvals: `auto` only asks about risky commands. Use `rm -rf build` or switch to `read-only`
  (`common.md`). Approve, deny, several at once, keyboard-only, after reload, and on real iPhone
  portrait with the keyboard open.
- AskUser: answer, cancel, double-tap, answer from a second context while the first is open,
  answer after the run was stopped.
- Stop (`--cancel-after`) at every stage: before the first token, mid-text, mid-tool, during
  an approval, during AskUser. Then send a new prompt immediately.
- **Regression check (settled lead):** the model once re-ran a cancelled `sleep 45; echo done`
  on the next, unrelated turn. Ara now records cancelled calls as "Cancelled by the user … Do
  not run this call again". Cancel a slow command, send an unrelated prompt, and confirm no new
  tool call repeats it (`/threads/<id>/turns`, inspect processes scoped to `$ARA_QA_WORKSPACE`).
  A re-run is critical.
- Steer vs queue mid-run; edit and delete queued prompts; check the order is honoured.

## `sessions`: threads and persistence

- Reload mid-stream (`--reload-after`): the replay journal must restore exact state.
- Fork, resume, rename and delete, including deleting the active thread while another context
  views it.
- Two contexts on one thread; two threads running at once; switching threads mid-stream.
- Server restart on the same run dir (only on your own private run, never a shared server):
  reconnect and error messaging.
- Offline (`--offline-after`): SSE reconnect without duplicates or gaps.

## `a11y`: accessibility

- `--axe` on every major state, on desktop **and** on phone and tablet.
- Keyboard-only on desktop: everything reachable, visible focus, Escape closes only the top
  layer, focus returns to the opener.
- Screen reader / AX semantics: check both axe and real iOS accessibility tree (`agent-device
  snapshot -i` — every interactive control must have a meaningful label/role; missing labels or
  unhittable overlays are findings), plus live-region behaviour for streaming (no per-token
  announcements), headings, icon-button names, dialog labels.
- Light/dark (`agent-device settings appearance light|dark`), Dynamic Type (`agent-device
  settings text-size extra-extra-large`), `--reduced-motion`, forced colours
  (`page.emulateMedia({ forcedColors: 'active' })`).

## `projects`: Hub and Scratch

- Add a project via the directory browser: valid dir, missing dir, a file, a dir with
  spaces/unicode, a duplicate. Switch projects mid-run. Use Scratch. On a private (non-shared)
  run, kill **only** that run's specific hub child worker PID (inspect parent PID = `$ARA_QA_PID`
  via `ps --ppid "$ARA_QA_PID"`; never `pkill -f`) mid-run and check recovery.

## `auth`

Restart your own private run with `ARA_QA_TOKEN=...`. Try no token, a wrong token, and a token
changed mid-session. The token must never appear in URLs, console output or toasts.

## `parity`: web vs TUI

Open a thread in both (`../ui-qa-tui/scripts/tui.sh` with `/resume`). Messages, tool blocks,
diffs and statuses must match each other and `/threads/<id>/snapshot`.

## `chaos`

Rotate mid-approval, fold during streaming on iPhone Duo, reload during fork, double-tap send,
switch thread with the real iOS keyboard open. Log every action.
