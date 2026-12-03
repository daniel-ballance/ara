# ara-tui QA charters

Pick the charters the user named, or the ones closest to what changed. Each checklist is a
starting point, not a ceiling: bugs cluster, so once one turns up, look around it.

## `chrome`: static labels (always do this first)

- Compare every label in the welcome block, header and footer with `GET /health`: model,
  effort, permission mode, agent name, workspace and path, branch, server URL. Do it at
  startup, after the first turn, and after `/model`, `/effort`, permission changes and
  `/resume`.
- Check how labels truncate at 40, 80 and 250 columns.

## `streaming`: streaming and rendering under load

- Very long responses (`cat data/big.log`): does scrolling stick to the bottom while streaming,
  and release when you scroll up? Does the composer stay responsive?
- Markdown edge cases: nested lists, 30-column tables (`data/wide.csv`), a 20k-character line
  (`data/long_line.txt`), code blocks, unterminated fences mid-stream.
- Unicode (`docs/unicode.md`): CJK double-width alignment, RTL/bidi, ZWJ emoji, combining marks
  and zero-width characters. Look for borders bleeding and wrap errors.
- ANSI/control characters (`cat data/ansi.txt`): escapes must not leak or hijack the terminal
  (title change, clear screen, colour bleed into later blocks). Inspect the `.ansi` capture.
- Thinking blocks: `ctrl+t` toggles while streaming; check ordering relative to text and tools.

## `tools`: tool blocks and output

- Repeated `edit_file`: diff accuracy against `git -C $ARA_QA_WORKSPACE diff`, +/- counts,
  `ctrl+o` expand/collapse.
- Huge tool output (`seq 1 200000`): truncation/spill messaging, scroll and memory.
- Failing tools (missing file, exit 1 with stderr): error styling, no stuck spinner.
- Many tools in one turn: grouping and ordering.
- Long-running shell (`sleep 60`): spinner and elapsed time, `esc` mid-tool.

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
- `esc` at every stage: before the first token, mid-text, mid-tool, during an approval, during
  AskUser. Then send a new prompt immediately.
- Enter-steers vs Alt+Enter-queues mid-run; `Alt+↑` recall; edit or remove queued items.
- Shift+Tab effort cycling and `/effort` mid-run, with the footer kept accurate.

## `sessions`: sessions and persistence

- `/resume` picker with many sessions; fork and resume; resume a session created in the web UI.
- Quit and relaunch mid-stream: the replay restores exact state (no duplicates or gaps).
- Server restart (`stop-ara.sh` + `start-ara.sh` on the same run dir): reconnect and error
  messaging.

## `terminal`: terminal realism

- Sizes 40×12, 80×24, 120×40 and 250×70; resize storms mid-stream (loop `tui.sh resize`).
- Bracketed paste: multi-line, 1 MB (`data/big.log`), the same payload twice (fold/unfold
  markers), paste containing ANSI or NUL bytes.
- Keys: Ctrl-C (once, twice), Ctrl-D, Ctrl-Z/fg, Escape in pickers, `/` and `@` autocomplete
  with no matches and with many matches, Ctrl+G external editor (`EDITOR=true`).
- Pickers (`/model`, `/resume`, `/effort`) with filtering, long lists and Escape.
- `.ara/tui/` customisations in the workspace: a malformed theme TOML should give a clear error,
  not a crash.
- Exit and restart: terminal state restored (cursor, alt-screen, mouse mode). Check with a
  capture after exit.

## `auth`: authentication and transport

Restart the run with `ARA_QA_TOKEN=...`.

- `tui.sh` passes the token automatically. Also try a wrong token by hand:
  `ara tui --url ... --token wrong`. Expect a clear error and no hang.
- Kill the server mid-stream; restart it on a new port; the TUI should report this clearly.

## `parity`: TUI vs web on the same session

Run turns in the TUI, then fetch `/threads/<id>/snapshot` and open the same thread in the web
UI with `../ui-qa-web/scripts/web.mjs --thread-hash ...`. Messages, tool blocks, diffs and
statuses must match.

## `chaos`: unscripted adversarial exploration

Be the most impatient, careless power user imaginable: resize while pasting, stop during an
approval, `/resume` mid-run, spam Enter. Log every action so each bug can be replayed.
