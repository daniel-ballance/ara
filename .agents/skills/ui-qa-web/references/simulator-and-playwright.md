# Simulator, PWA, and Playwright Recipes (`ui-qa-web`)

Detailed command recipes and platform quirks referenced from [../SKILL.md](../SKILL.md).

## Tier A: Real iOS Simulators (`sim-host.sh`, `sim-tunnel.sh`, `agent-device`)

### Helper scripts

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

### `agent-device` command loop

Call T3 `device_list` to get `hostId` and the target simulator's UDID (`id`), then call T3 `device_open(hostId, deviceId)`. Use the returned `agent-device` path (`AD=...`) for every UI action and screenshot (never use `simctl`/`ssh` to drive UI).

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

Always call T3 `device_close` with `shutdown=true` before opening another simulator.

### Add to Home Screen / standalone PWA flow (iOS 27 Safari)

Because `sim-tunnel.sh` exposes Ara at `http://localhost:<port>` (a secure context), Safari's Add to Home Screen flow and Web App manifest (`/manifest.webmanifest`, `display: standalone`) work on the simulator:

```bash
# 1. Start on the Ara home screen in Safari
$AD open com.apple.mobilesafari "$SIM_URL/"
$AD press 'role=button label="Page Menu"' --settle
$AD press 'label="Share"' --settle

# 2. iOS 27 quirk: the Share Sheet runs inside ShareSheet.RemoteContainerView, whose AX bounding
#    rects are reported in sheet-local coordinates (shifted UP by the sheet's top Y).
#    Tapping `label="View More"` or `label="Add to Home Screen"` directly taps ABOVE the sheet
#    and dismisses it! Take an annotated screenshot and tap by visual coordinates:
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

**Verified limit on iOS 27.2 Simulator (Xcode 27.2):** steps 1–3 complete cleanly and create a valid fullscreen WebClip (`Ara`, `http://localhost:<port>/`, `FullScreen: true`) on SpringBoard. On step 4, tapping `Ara` launches `com.apple.webapp` hosting `_SFWebAppServiceViewController` in `com.apple.SafariViewService`, which on iOS 27.2 Simulator currently invalidates its XPC connection and renders a blank white screen (verified on iPhone 17); in addition, `$AD snapshot -i` fails against `com.apple.SafariViewService` with `regular iOS snapshot presentation requires a valid viewport` (use screenshots + coordinate taps whenever `SafariViewService` hosts a surface). Always test step 4 on your target runtime in case a newer Xcode/iOS Simulator runtime resolves it; if it still renders blank, record that exact simulator limitation in `REPORT.md`.

### Simulator quirks & hard-won facts

- **Cold runner build:** the first `open <bundle> <url>`, `wait`, or `snapshot` after a fresh boot compiles/launches the XCTest runner (1–3 min) and can time out once on readiness. Retry the command; subsequent commands take ~1–3 s.
- **Open Safari first, then URL:** always run `$AD open com.apple.mobilesafari` before `$AD open com.apple.mobilesafari "$SIM_URL/..."`. Add a changing query param (`?v=2`, `?v=3`) when you need Safari to reload instead of reusing the tab.
- **Refs expire on every state change:** `@eN` refs go stale after any mutation, rotation, fold, or reload. Prefer durable selectors (`label="Open projects and threads"`, `role=text-view editable=true`, `role=button label="Done"`) or re-run `$AD snapshot -i`.
- **Flag hygiene:** `--settle` works only on `press`, `click`, `fill`, `longpress`, `hover`, `scroll`, and `back` — never on `open`, `snapshot`, `close`, or `type`. Rotation is `orientation`, not `rotate`.
- **Keyboard dismissal on iOS:** `$AD keyboard dismiss` returns `keyboard_dismiss_unavailable` on iOS. Dismiss via `$AD press 'role=button label="Done"' --settle` (Safari's accessory toolbar checkmark/Done button), an app dismissal control, or `$AD gesture pan` down from scrollable content, then verify with `$AD keyboard status`.
- **iPhone Duo specifics:** outer display is `466×678` pt (`@3x`), inner display is `669×951` pt (`@3x`), and Safari's toolbar sits at the **side** on the outer screen and in inner landscape. Refuse `portrait-upside-down` on Duo; re-snapshot after every `fold` or `orientation`.
- **Offline on iOS Simulator:** `$AD settings airplane on` and `$AD settings wifi off` override only the status bar on iOS Simulators — they do **not** disable localhost networking. To test real offline on a private (non-shared) run, stop your run's tunnel with `sim-tunnel.sh stop "$RUN"` (and restart with `sim-tunnel.sh start "$RUN"`), or pair with Playwright `--offline-after`.
- **Measuring JS metrics without a web inspector (caveated technique):** iOS 27 Safari shrinks `window.innerHeight` alongside `visualViewport.height` when the keyboard opens, which is invisible to Playwright emulation. Normally, infer geometry from screenshots (`--pixel-density 2` / `--screen-mask black`) and `snapshot -i`. If you truly need exact live numbers (`visualViewport.height`, `visualViewport.offsetTop`, `window.innerHeight`, `documentElement.clientHeight`, element `getBoundingClientRect()`) on a **private** QA server (NEVER on a shared server where other agents are testing), you may temporarily inject a tiny read-only `<div id="qa-probe" aria-live="off">` readout into the **built** `ara-web/dist/index.html` ONLY — **never** edit `ara-web/src/` or any tracked source file — read its text back via `$AD snapshot`, and **immediately remove it** by rebuilding `ara-web` (`(cd "$REPO/ara-web" && npm run build)`) before continuing or writing the report.
- **Safari platform sanity-check oracle (T3 Code Web):** When an iOS Safari quirk looks ambiguous (e.g., `visualViewport` keyboard jump, dynamic bottom toolbar occlusion, pull-to-refresh, or iPhone Duo's side-mounted Safari toolbar), open **T3 Code Web** (`http://100.65.51.20:3773/`) in Safari on the *same* simulator to tell an **iOS 27 WebKit limitation** from an **Ara CSS/JS bug**. Never file subjective visual differences from T3 Code as `QA-<n>` defects—use `ui-benchmark-t3` for comparative UX/craft audits.

---

## Tier B: Playwright Matrix (`web.mjs` & `matrix.mjs`)

### `scripts/web.mjs`: one live scenario on one device

```bash
node $SKILL/scripts/web.mjs --list-devices
node $SKILL/scripts/web.mjs "$RUN" --label big-17e --device iphone-17e --orientation portrait \
  --prompt "Run 'cat data/big.log' with the shell, then summarise it in one line." --axe
# Interrupts: --cancel-after MS | --reload-after MS | --offline-after MS | --rotate-after MS
# Variants:   --viewport-mode screen | --color light | --reduced-motion | --engine chromium
# Revisit:    --thread-hash '<threadHash from a previous evidence/<label>.json>'
```

Writes `evidence/<label>.json`, screenshots (`loaded`, `mid-run`, `settled`, `before-<interrupt>`), and a trace. Automatically records console errors, page errors, failed requests, JS dialogs (XSS), horizontal overflow, controls pushed off-screen, composer out of view, CLS > 0.1, stuck runs, and axe serious/critical violations.

### `scripts/matrix.mjs`: full device matrix on an existing thread (zero Ara turns)

```bash
node $SKILL/scripts/matrix.mjs "$RUN" --label m-big --from big-17e --devices all --axe
# --devices iphone,iphone-pro,iphone-duo,ipad-mini,ipad,ipad-pro,desktop | ids | mobile
# --orientations portrait,landscape (default) | --viewport-mode safari|screen|both | --no-interactions
```

Records settled thread, scrolled bottom, mobile drawer open/close (Escape + focus return), command palette, simulated keyboard, rotation with drawer open, and iPhone Duo fold → unfold → landscape → refold. Writes `evidence/<label>/matrix.json` and `contact-sheet.png` (red border = problems). Always inspect the contact sheet and verify Apple-device hits on the matching Tier A iOS Simulator.

### Custom Playwright scenarios

For approvals, AskUser, multi-context, desktop keyboard-only, or stateful flows, write a script under `$RUN/`:

```js
import { openAra, sendPrompt, waitRunning, waitIdle, checkpoint, setOrientation, finish, closeBrowsers } from '<SKILL>/scripts/web.mjs';
const s = await openAra(RUN, { label: 'deny-on-desktop', device: 'desktop-1280', orientation: 'landscape' });
await sendPrompt(s, "Run `rm -rf build` in the shell.");
await s.page.getByRole('button', { name: /deny/i }).click();
await checkpoint(s, 'after-deny', { axe: true });
await waitIdle(s); await finish(s); await closeBrowsers();
```

Key selectors: composer `#ara-prompt-input`; active run stop button `"Stop generation"`; mobile drawer opener `"Open projects and threads"`; command palette `"Open command palette"`. Prefer role/label selectors and use `.tap()` on touch devices. A control unreachable by role or name is an a11y finding.
