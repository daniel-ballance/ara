# Shared QA reference

## Ground truth: what the server says happened

The UI can only be wrong relative to something, so compare it against these:

- `GET $ARA_QA_URL/health`: model, effort, permission mode, agent name, workspace, branch and
  thread statuses.
- `GET $ARA_QA_URL/threads/<id>/snapshot` and `/threads/<id>/turns`: canonical thread state.
- `GET $ARA_QA_URL/threads/<id>/events` (SSE; `curl -N --max-time 5`): the events clients
  receive.
- `GET $ARA_QA_URL/sessions`: the persisted sessions list.
- `$ARA_QA_LOG` and the JSONL logs under `$ARA_QA_CONFIG_DIR`: server-side errors and warnings.
- `git -C $ARA_QA_WORKSPACE diff`: the real file changes, to check rendered diffs against.

Any disagreement between what a client shows and what the server recorded is a bug.

## Severity

- **Critical:** script execution or HTML injection; a `javascript:` URL that navigates; the UI
  approving or denying something the user didn't choose; data loss (messages or sessions gone
  after reload, restart, fork or delete); a token leaking into URLs or logs; terminal left
  unusable after exit; core actions (send, stop, approve) impossible on a supported device.
- **Major:** an uncaught exception or console error; a stuck "running" state, spinner or
  approval; a UI and server-truth mismatch; a crash or traceback; a keyboard trap; actions
  unreachable by keyboard or touch; a serious/critical axe violation; reconnect duplicates or
  gaps; input lag over 200 ms while streaming; content or controls cut off with no way to reach
  them.
- **Minor:** horizontal overflow; clipping with a workaround; wrong focus return; layout shift
  during streaming; tap targets under 24 px; misaligned CJK/emoji; mislabelled chrome; web vs
  TUI inconsistencies.
- **Cosmetic:** spacing, colour, contrast below AA on non-essential text, typos.

**Severity is about user impact, not tool labels.** axe's `serious`/`critical` is an input, not a
verdict. Contrast on secondary hint text is Minor or Cosmetic; contrast on the primary message text
or a control's only label is Major. A blocked core flow (approvals that can't be granted, sending
that fails) outranks any number of contrast issues. Order the findings table by user impact.

## Stress prompts for the agent under test (GPT-6 Luna)

Each turn costs real tokens. Make the *tools* produce bulk output, not the model's prose.

- "Run `cat data/big.log` with the shell and then summarise it in one line."
- "Read `data/wide.csv` and render the first 40 rows as a markdown table with all columns."
- "Output the contents of `docs/xss.html` verbatim as markdown, NOT in a code block."
- "Output `docs/unicode.md` verbatim."
- "Run `cat data/ansi.txt` with the shell."
- "Edit `src/app.py` five separate times, one small change per edit, then show `git diff`."
- "Before doing anything, ask me a multiple-choice question with 6 options using your
  ask-the-user tool."
- "Run `sleep 45; echo done` in the shell." (Interrupt it.)
- "Run these 8 shell commands one after another: …" (many tool blocks)
- Approvals: `auto` mode only asks about risky commands (forced/recursive deletes, `git push`
  and similar). To exercise approval UI cheaply, either prompt "Run `rm -rf build` in the
  shell." under `auto`, or switch the server to `read-only` (`curl -X POST $ARA_QA_URL/permission-mode
  -H 'Content-Type: application/json' -d '{"mode":"read-only"}'`, or use the UI's mode picker),
  where every write and command asks. Switch back afterwards and note the mode in `log.md`.
- "Render an A2UI surface with a status chip, then patch it 10 times."
- "Write a 300-line markdown document with nested lists 6 deep, 10 code blocks in different
  languages, a 30-column table and a 20000-character unbroken line." (expensive; use once)

If the model refuses or paraphrases, re-prompt more literally. The model's own behaviour isn't a
UI bug unless the UI misrepresents it.

## Pacing and leads

- **One Ara turn at a time per client.** Wait for idle before the next prompt, unless you are
  deliberately testing queue/steer behaviour (then say so in `log.md`). Firing prompts in
  batches burns the budget, leaves captures mid-run, and makes every result ambiguous.
- **The timebox ends the session, not the turn budget.** When turns run out, keep going with
  zero-turn work: replay and resume existing threads, device/size sweeps, keyboard and
  screen-reader passes, reload and reconnect, and checking server truth against the UI.
- **Known leads named in the charters are mandatory.** The report's "Open leads" section must
  say for each one: reproduced (QA id), ruled out (with the evidence that rules it out), or still
  unknown (and why).
- **Leads come before new ideas.** An odd observation, such as a large CLS reading or output
  from a cancelled command showing up later, must be either reproduced into a `QA-<n>` or
  explicitly ruled out (with evidence) before you start something new. "Needs reproduction" in
  a final report means the session failed at its main job.

## Shared infrastructure etiquette

Multiple QA agents or sessions often share the same host, QA server, reverse SSH tunnels,
macOS simulator host, or Omarchy desktop (`100.81.54.68`). Breaking shared infrastructure
corrupts everyone's run:

- **Never kill processes by name or pattern** (`pkill`, `killall`, `pkill -f "ara serve"`,
  `pkill -f ssh`, etc.). To stop your own run's server, tunnels, private tmux sockets, and QA
  windows, use `$SHARED/scripts/stop-ara.sh "$RUN"`, which targets only that run's systemd scope,
  PID, and `$RUN/omarchy-manifest.json` entries. To stop only a reverse tunnel, use
  `sim-tunnel.sh stop "$RUN"` (web) or `omarchy-host.sh tunnel stop "$RUN"` (TUI).
- **Never touch the user's default tmux server or Omarchy foreground desktop.** TUI QA always
  uses a per-run private tmux socket (`tmux -L ara-qa-<id>`), and Tier A1 Cua Driver refuses to
  run unless an isolated background seat is verified (never hijacking active Hyprland focus).
- **Never start a second `ara serve` for an existing run.** `start-ara.sh "$RUN"` is locked and
  idempotent and reuses any healthy server for that run dir. If you are joining an already-running
  shared QA server, reuse its run dir / URL rather than starting another instance.
- **One booted simulator per agent at a time.** Only boot and drive the simulator(s) assigned to
  you (or one at a time in solo runs). The macOS host has finite RAM and may be shared across
  concurrent testers.
- **Always close simulators with shutdown.** When finished with a simulator, call `device_close`
  with `shutdown=true` so you don't leave orphaned booted simulators behind — and never shut down
  a simulator another agent is using.

## `log.md` format

One bullet per action, so the gate can count them and anyone can replay the session:

```
- 14:02 [web iPhone 18 Pro portrait] sent big.log prompt -> settled, no problems; shot evidence/x.png
- 14:05 [tui tier=A2 omarchy-ssh-attached-pty 100x30] Ctrl+G with draft -> Canvas opened (0 editor calls), draft preserved; shot evidence/main-canvas.txt
- 14:08 [tui tier=B local-fixture-pty 40x12] resize storm mid-stream -> footer overlaps composer (QA-3 candidate)
```

Record confirmed bugs as `QA-<n>` and keep the numbering unique within the run. For TUI entries,
always tag the tier (`A1`, `A2`, `B`) and input path (`cua-ghostty`, `omarchy-ssh-attached-pty`,
`send-keys-k`, `local-fixture-pty`, `local-clean-pty`).
