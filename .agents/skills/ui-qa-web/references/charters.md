# ara-web QA charters

Pick the charters the user named, or the ones closest to what changed. `chrome` and `devices`
run in every session. Each checklist is a starting point, not a ceiling: bugs cluster.

The device ids used below come from `scripts/devices.json` (`node scripts/web.mjs --list-devices`).

## `chrome`: static labels (always first)

- Compare every label in the header, sidebar, welcome, composer controls and status chips with
  `GET /health`: model, effort, permission mode, agent, workspace and path, branch, connection
  state. Check again after the first turn and after switching model, effort, mode or thread.
- Check how labels truncate on the narrowest device (`iphone-17e` portrait) and the widest
  (`desktop-2560`).

## `devices`: resolutions and orientations (always)

The user's required coverage is every current iPhone, iPhone Pro, iPhone Pro Max, iPhone Duo
(folded and unfolded), iPad mini, iPad and iPad Pro, in **both orientations**.

- Run `matrix.mjs` over `--devices all` after each scenario that leaves a new kind of thread
  state: a long markdown answer, tool blocks with diffs, a failed tool, a pending approval, a
  cancelled run, an A2UI surface. It costs no Ara turns.
- **Breakpoint crossings:** ara-web switches layout at 60rem (960px). iPad portrait (756–1032) vs
  landscape (1158–1376) and Duo unfolded portrait vs landscape cross it. Check that the drawer,
  sidebar, files drawer and dialogs survive rotation in both directions with state intact
  (scroll position, draft text, open approval, open AskUser).
- **Fold/unfold (iPhone Duo):** the matrix's `fold` cell switches folded → unfolded →
  landscape → folded on the same page. Check that draft text, scroll position and open
  dialogs survive. Because the unfolded size is unverified, both candidates (`669x951` and
  `626x890`) are in the matrix.
- **On-screen keyboard:** the matrix's `keyboard` step shrinks the viewport by an approximate
  keyboard height with the composer focused. The composer, its send/stop buttons and an open
  slash/`@` popover must stay visible.
- **Live runs on devices:** the matrix only replays. Also run some *live* scenarios
  (`web.mjs --device ...`) on the extremes: `iphone-17e` portrait, `iphone-18-pro-max`
  landscape, `iphone-duo-folded`, `iphone-duo-unfolded` landscape, `ipad-mini` portrait,
  `ipad-pro-13` landscape. Include streaming, cancel, and `--rotate-after` mid-stream.
- **Touch:** with `hasTouch`, check hover-only affordances (copy buttons and tool expanders
  that only appear on hover), long-press and double-tap behaviour, and tap targets
  (`smallTargets` in the matrix JSON; judge each against WCAG 2.5.8, including its spacing
  exception).
- **Safari viewport modes:** the default is Safari's visible viewport (toolbars shown) where
  known. Run at least one sweep with `--viewport-mode screen` (full screen / minimal UI).

## `streaming`: streaming and rendering under load

- Very long responses (`cat data/big.log`): does scrolling stick to the bottom while streaming,
  and release when you scroll up? Measure input lag while streaming (type in the composer).
- Markdown edge cases: nested lists, a 30-column table (`data/wide.csv`), a 20k-character line,
  10 code languages, unterminated fences mid-stream, raw HTML, `<details>`.
- **Sanitisation:** render `docs/xss.html` as markdown and `[x](javascript:alert(1))` links. Any
  `dialog` event, script execution or `javascript:` navigation is **critical**.
- Unicode (`docs/unicode.md`): bidi, ZWJ emoji, combining marks, zero-width characters.
- Thinking blocks: expand and collapse while streaming.
- CLS during streaming. `layout-shift` problems above 0.1 must be reproduced, not left as
  "observations".

## `tools`: tool blocks and diffs

- Repeated edits: diff accuracy against `git -C $ARA_QA_WORKSPACE diff`, highlighting, +/-
  counts, copy-diff output (read the clipboard via `page.evaluate(() => navigator.clipboard.readText())`
  after granting `clipboard-read`), collapse state across re-render.
- Huge output (`seq 1 200000`): truncation/spill messaging, scroll, memory and copy.
- Failing tools: error styling, no stuck spinner.
- Many tools in one turn: WorkGroup grouping and ordering.
- Deep path (`deep/...`): truncation, plus a way to see the full path (tooltip, or on touch
  devices, which have no hover).

## `interrupts`: approvals, AskUser, stop, steer and queue

- Approvals: `auto` only asks about risky commands. Use `rm -rf build` or switch to `read-only`
  (`common.md`). Approve, deny, several at once, keyboard-only, after reload, and on phone
  portrait with the keyboard open.
- AskUser: answer, cancel, double-tap, answer from a second context while the first is open,
  answer after the run was stopped.
- Stop (`--cancel-after`) at every stage: before the first token, mid-text, mid-tool, during
  an approval, during AskUser. Then send a new prompt immediately.
- **Regression check (settled lead):** the model once re-ran a cancelled `sleep 45; echo done`
  on the next, unrelated turn. Ara now records cancelled calls as "Cancelled by the user … Do
  not run this call again". Cancel a slow command, send an unrelated prompt, and confirm no new
  tool call repeats it (`/threads/<id>/turns`, `pgrep -af "sleep 45"`). A re-run is critical.
- Steer vs queue mid-run; edit and delete queued prompts; check the order is honoured.

## `sessions`: threads and persistence

- Reload mid-stream (`--reload-after`): the replay journal must restore exact state.
- Fork, resume, rename and delete, including deleting the active thread while another context
  views it.
- Two contexts on one thread; two threads running at once; switching threads mid-stream.
- Server restart on the same run dir: reconnect and error messaging.
- Offline (`--offline-after`): SSE reconnect without duplicates or gaps.

## `a11y`: accessibility

- `--axe` on every major state, on desktop **and** on phone and tablet.
- Keyboard-only on desktop: everything reachable, visible focus, Escape closes only the top
  layer, focus returns to the opener.
- Screen reader semantics: live-region behaviour for streaming (no per-token announcements),
  headings, icon-button names, dialog labels.
- Light/dark, `--reduced-motion`, forced colours (`page.emulateMedia({ forcedColors: 'active' })`).

## `projects`: Hub and Scratch

- Add a project via the directory browser: valid dir, missing dir, a file, a dir with
  spaces/unicode, a duplicate. Switch projects mid-run. Use Scratch. Kill a hub child worker
  mid-run (`pgrep -f 'no-hub'`).

## `auth`

Restart with `ARA_QA_TOKEN=...`. Try no token, a wrong token, and a token changed
mid-session. The token must never appear in URLs, console output or toasts.

## `parity`: web vs TUI

Open a thread in both (`../ui-qa-tui/scripts/tui.sh` with `/resume`). Messages, tool blocks,
diffs and statuses must match each other and `/threads/<id>/snapshot`.

## `chaos`

Rotate mid-approval, fold during streaming, reload during fork, double-tap send, switch thread
with the keyboard open. Log every action.
