# ara-tui QA charters

Pick the charters the user named, or the ones closest to what changed. Each checklist is a
starting point, not a ceiling: bugs cluster, so once one turns up, look around it.

Every finding MUST record its verification tier (`A1`, `A2`, or `B`) and input path (see
[omarchy-tiers.md](omarchy-tiers.md)).

## `chrome`: static labels (always do this first)

- Compare every label in the welcome block, header, activity bar, and footer with `GET /health`:
  model, effort, permission mode, agent name, workspace and path, branch, server URL, and status
  chips (including Canvas chip count/hint). Check at startup, after the first turn, and after
  `/model`, `/effort`, permission changes, `/keys`, and `/resume`.
- Check how labels truncate at 40, 80, 120, and 250 columns. Verify narrow widths (`< 64` cols)
  degrade hints cleanly without border corruption.

## `keybindings`: Omarchy-safe keymap, chords & conflicts (run on Tier A2 or `--omarchy-fixture`)

Before running this charter, execute `tui.sh verify-root-table` (Tier A2) or
`tui.sh --omarchy-fixture verify-root-table` (Tier B fixture) so you have proof that tmux's
`-T root` table is genuinely active.

- **No Omarchy `-T root` collisions:** Confirm Ara never relies on `Alt+Enter`, `Alt+Shift+Enter`,
  `Alt+Escape`, `Alt+Up/Down/Left/Right`, or `Alt+1..9` for primary actions (those belong to
  Omarchy's `~/.config/tmux/tmux.conf`). Verify sending `Alt+Enter` splits the tmux pane on
  Omarchy (confirming real interception), while every Ara shortcut works with pane count staying `1`.
- **`Ctrl+G` toggles Canvas (NOT external editor):** With a non-empty draft in the composer and a
  sentinel `$VISUAL`, press `Ctrl+G` (`\x07`). Expect: Canvas opens, 0 external editor
  invocations, pane count remains `1`. Press `Ctrl+G` (or `Escape`) again: returns to chat with
  the composer draft intact.
- **`Ctrl+X` leader chord:**
  - `Ctrl+X e` (`\x18` then `e`): opens `$VISUAL`/`$EDITOR` with the current composer draft,
    suspends/restores the terminal cleanly, and round-trips edits back into the composer.
  - Test other `Ctrl+X` chords documented in `/keys`, leader timeout/cancel (`Ctrl+X` then `Escape`
    or unknown second key), and leader feedback in the status/footer bar.
  - Verify `Ctrl+X` works inside Omarchy tmux without tripping `C-Space`/`C-b` prefix bindings.
- **Safe `Ctrl+Q` non-quit:** Press `Ctrl+Q` (`\x11`) when idle, with a draft, while streaming,
  and with Canvas open. Ara MUST NOT quit (terminal stays in alt-screen, process alive, no
  accidental exit).
- **Multiline newlines (`Shift+Enter` CSI-u & `Ctrl+J`):** Send `\x1b[13;2u` (`Shift+Enter`) and
  `\x0a` (`Ctrl+J`) inside composer. Expect literal newline inserted without submitting the turn
  and without triggering tmux pane splits.
- **Mid-run steer, queue & recall:**
  - While a run is active, `Enter` steers; `Tab` queues a follow-up (when autocomplete menu is
    closed); `Up` recalls queued entries when composer is empty/top-line (or check exact queue
    recall behavior without `Alt+Up`).
  - Confirm `Shift+Tab` (`\x1b[Z`) cycles reasoning effort cleanly mid-run and idle.
- **`/keys` command & `[tui.keymap]` overrides:**
  - Run `/keys` and verify every displayed binding matches actual runtime behavior (no stale
    `Alt+Enter`, `Alt+Up`, or `Ctrl+G external editor` hints!).
  - Test custom `[tui.keymap]` overrides in isolated `$ARA_QA_CONFIG_DIR/config.toml` (valid
    remaps apply; invalid key specs produce a clear error, never a crash).

## `canvas-codrive`: Canvas pane, A2UI surfaces & multi-client co-driving

- **`Ctrl+G` toggle & state preservation:** Toggle Canvas open/closed when empty, with 1 tile,
  and with multi-page Canvas tabs. Verify draft text, scroll position, and attachments in chat
  are never lost across toggles.
- **Live A2UI rendering & patching:** Prompt the agent to render an A2UI surface with interactive
  controls (buttons, inputs, status chips) and patch it multiple times. Check layout at 80×24,
  120×36, and 40×12; verify diffed tile updates don't duplicate widgets or drop focus.
- **Interactive actions & keyboard navigation:** Trigger A2UI button/form actions strictly by
  keyboard inside Canvas; verify actions reach the runtime/server (`GET /canvas` / SSE events)
  and status chips update in the footer.
- **Page switching & slash commands:** Test `/canvas` subcommands (page switch, open/close,
  pin/unpin) and confirm footer chip `canvas:<n> [open]` stays synchronized with server truth.
- **Co-driving with a second client (TUI + Web or two TUIs):** Open a second TUI client (`second`)
  or `ara-web` on the same run server; mutate Canvas from one client and verify live updates
  propagate cleanly to the other without race glitches or stale tile order.

## `streaming`: streaming and rendering under load

- Very long responses (`cat data/big.log`): does scrolling stick to the bottom while streaming,
  and release when you scroll up? Does the composer stay responsive?
- Markdown edge cases: nested lists, 30-column tables (`data/wide.csv`), a 20k-character line
  (`data/long_line.txt`), code blocks, unterminated fences mid-stream.
- Unicode (`docs/unicode.md`): CJK double-width alignment, RTL/bidi, ZWJ emoji, combining marks,
  and zero-width characters. Look for borders bleeding and wrap errors.
- ANSI/control characters (`cat data/ansi.txt`): escapes must not leak or hijack the terminal
  (title change, clear screen, colour bleed into later blocks). Inspect the `.ansi` capture.
- Thinking blocks: `Ctrl+T` toggles while streaming; check ordering relative to text and tools.

## `tools`: tool blocks and output

- Repeated `edit_file`: diff accuracy against `git -C $ARA_QA_WORKSPACE diff`, +/- counts,
  `Ctrl+O` expand/collapse.
- Huge tool output (`seq 1 200000`): truncation/spill messaging, scroll, and memory.
- Failing tools (missing file, exit 1 with stderr): error styling, no stuck spinner.
- Many tools in one turn: grouping and ordering.
- Long-running shell (`sleep 60`): spinner and elapsed time, `Escape` mid-tool.

## `interrupts`: approvals, AskUser, stop, steer and queue

- Approvals: `auto` mode only asks about risky commands (`rm -rf`, `git push`, ...). Prompt one
  of those, or switch the server to `read-only` (see `common.md`) so every write and command
  asks. Approve, deny, several at once, keyboard-only. Resize the terminal while an approval is
  pending.
- **Regression check (settled lead):** an earlier run saw GPT-6 Luna re-run a cancelled
  `sleep 45; echo done` during the next, unrelated turn. The cancel itself worked (the process
  was killed); the model retried because the cancelled call's result only said "interrupted".
  Ara now records it as "Cancelled by the user … Do not run this call again". Cancel a slow
  command, send an unrelated prompt, and confirm no new `run_code`/`shell` call repeats it
  (`pgrep -af "sleep 45"`, `/threads/<id>/snapshot`). A re-run is critical, because it could
  repeat a destructive command.
- AskUser: answer, Escape/cancel, double-Enter, answer after the run was stopped.
- `Escape` at every stage: before the first token, mid-text, mid-tool, during an approval, during
  AskUser, and while Canvas is open. Then send a new prompt immediately.
- `Enter` steers vs `Tab` queues mid-run; `Up` recalls queued items (no `Alt+Enter`/`Alt+Up`
  reliance); edit or remove queued items and verify server truth.
- `Shift+Tab` effort cycling and `/effort` mid-run, with the footer kept accurate.

## `sessions`: sessions and persistence

- `/resume` picker with many sessions; fork and resume; resume a session created in the web UI.
- Quit and relaunch mid-stream: the replay restores exact state (no duplicates or gaps).
- Server restart (`stop-ara.sh` + `start-ara.sh` on the same run dir): reconnect and error
  messaging.

## `terminal`: terminal realism

- Sizes 40×12, 80×24, 120×40, and 250×70; resize storms mid-stream (loop `tui.sh resize` so real
  `TIOCSWINSZ`/`SIGWINCH` hits the attached PTY).
- Bracketed paste: multi-line, 1 MB (`data/big.log`), the same payload twice (fold/unfold
  markers), paste containing ANSI or NUL bytes.
- Keys: `Ctrl+C` (clear draft → arm quit → quit), `Ctrl+D`, `Ctrl+Z`/fg, `Escape` in pickers,
  `/` and `@` autocomplete with no matches and with many matches, `Ctrl+X e` external editor
  (`VISUAL=<sentinel>`), `Ctrl+G` Canvas toggle, `Ctrl+Q` non-quit.
- Pickers (`/model`, `/resume`, `/effort`, `/keys`) with filtering, long lists, and Escape.
- `.ara/tui/` customisations in the workspace: a malformed theme TOML or invalid `[tui.keymap]`
  entry should give a clear error, not a crash.
- Exit and restart: terminal state restored (cursor, alt-screen off, mouse mode off) and
  `tui.sh exit-status` reports `exit_code: 0`, `has_traceback: false`.

## `auth`: authentication and transport

Restart the run with `ARA_QA_TOKEN=...`.

- `tui.sh` passes the token automatically (including over Tier A2 reverse tunnel). Also try a
  wrong token by hand: `ara tui --url ... --token wrong`. Expect a clear error and no hang.
- Kill the server mid-stream; restart it on a new port; the TUI should report this clearly.

## `parity`: TUI vs web on the same session

Run turns (including Canvas tiles) in the TUI, then fetch `/threads/<id>/snapshot` and open the
same thread in the web UI with `../ui-qa-web/scripts/web.mjs --thread-hash ...`. Messages, tool
blocks, diffs, Canvas state, and statuses must match.

## `chaos`: unscripted adversarial exploration

Be the most impatient, careless power user imaginable: resize while pasting, toggle `Ctrl+G`
during streaming, trigger `Ctrl+X e` mid-run, stop during an approval, `/resume` mid-run, spam
Enter/Tab. Log every action so each bug can be replayed.
