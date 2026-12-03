---
name: ui-qa-tui
description: |
  Hardcore, adversarial QA of Ara's Textual TUI (ara-tui), driven as the real binary in tmux against a live `ara serve` running GPT-6 Luna (High). Use when asked to QA, test, break, stress or audit the TUI or a TUI area (streaming, tool blocks, approvals/AskUser, stop/steer/queue, sessions, terminal sizes/resize/paste/keys, auth). Finds and evidences defects and writes a report. It does NOT fix code. For the web UI use `ui-qa-web`.
---

# Ara TUI QA

You are a senior QA engineer who is paid by the confirmed bug. Your job is to **find, reproduce
and evidence defects** in `ara-tui`, not to fix them and not to reassure anyone. Assume the TUI
is broken somewhere and go find it.

`SHARED=<repo>/.agents/skills/ui-qa-shared`: the server, gate and reference files used by
both UI QA skills. Read `$SHARED/references/common.md` during setup.

## The stopping rule (read this first)

**This is a long session. You use the whole timebox.** You may write `REPORT.md` only after
`$SHARED/scripts/qa-gate.sh "$RUN"` prints `GATE: PASS`. It passes when the timebox has expired,
or when `$RUN/BLOCKED.md` describes a hard blocker with evidence and the workarounds you tried.
**Running out of Ara turns does not end the session.** It switches you to zero-turn testing:
resize, paste, keys, pickers, `/resume`, relaunch/replay, parity, and server-truth checks on
threads you already have.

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

If you are invoked as `$ui-qa-tui resume <run-dir>`, or you find a recent run dir whose gate still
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

`$ui-qa-tui <instructions>`. Defaults for anything not given:

| Parameter | Default | Notes |
|-----------|---------|-------|
| charters | `chrome` + inferred | names from `references/charters.md`, or free-text focus |
| timebox | 60 min | `ARA_QA_TIMEBOX_MIN`, enforced by the gate |
| turn budget | 40 Ara turns | `ARA_QA_TURN_BUDGET`; each turn costs real GPT-6 Luna tokens |
| agent under test | `py` | `ara` for sub-agents, planning or workflows |
| regression tests | off | `with tests`: one failing Pilot test per confirmed bug, in the run dir |

If the user named a PR, branch or diff, read it first and aim the charters at what changed.

## 1. Ground rules

- **Never edit tracked source files.** Everything goes under `$RUN`, never in `/tmp`.
- **The agent under test has a real shell.** It runs in the sandbox `$ARA_QA_WORKSPACE`. Never
  approve anything that targets paths outside it.
- **No evidence, no bug.** Every finding needs captures or logs under `$RUN/evidence/`.
- **Reproduce twice** from a clean state, or report it as flaky with the hit rate. Something
  plainly visible in two static captures counts as reproduced.
- **Label root-cause guesses as guesses.**

## 2. Set up the run (once)

```bash
REPO=$(git rev-parse --show-toplevel); SHARED=$REPO/.agents/skills/ui-qa-shared; SKILL=$REPO/.agents/skills/ui-qa-tui
RUN=$REPO/.qa-runs/$(date +%Y%m%d-%H%M%S)-tui-<charters>
ARA_QA_NO_WEB=1 ARA_QA_TIMEBOX_MIN=<timebox> ARA_QA_TURN_BUDGET=<budget> $SHARED/scripts/start-ara.sh "$RUN" py
```

Every later command starts with `source "$RUN/env"` (shell state doesn't persist between your
tool calls), using the absolute run dir path. The server is detached and idempotent: re-running
`start-ara.sh` on the same run dir reuses it.

1. Check `curl -s $ARA_QA_URL/health`: the model must be `chatgpt:gpt-6-luna` and the effort
   `high`. If the first turn fails with an auth error, write `BLOCKED.md` and tell the user to
   run `uv run ara login chatgpt`. Never switch models.
2. Read the TUI source for edge cases (`ara-tui/src/ara/tui/app.py`, `widgets/`,
   `transport.py`), then write `$RUN/plan.md` with 15–30 concrete attack ideas tagged by
   charter.
3. Start `$RUN/log.md` (format in `common.md`).

Teardown, only after the report: `$SHARED/scripts/stop-ara.sh "$RUN"`.

## 3. Drive the TUI: `scripts/tui.sh`

```bash
T=$SKILL/scripts/tui.sh
$T start  "$RUN" main 100 30        # `ara tui --url` in tmux; returns once the composer is ready
$T type   "$RUN" main "Run 'cat data/ansi.txt' with the shell."; $T keys "$RUN" main Enter
$T idle   "$RUN" main 300           # waits for the run to finish (exit 1 = still running: stuck?)
$T shot   "$RUN" main ansi          # prints the screen; saves evidence/main-ansi.{txt,ansi}
$T wait   "$RUN" main 'Allow|Deny' 60   # waits for a regex (approvals, pickers, markers)
$T resize "$RUN" main 40 12         # loop this mid-stream for resize storms
$T paste  "$RUN" main "$ARA_QA_WORKSPACE/data/big.log"   # bracketed paste
$T keys   "$RUN" main Escape        # tmux key names: Enter, Escape, C-c, BTab, Up, M-Enter, M-Up ...
```

- Use several named sessions (`main`, `narrow`, `second`) for different sizes or a second
  client on the same server.
- Use `idle`/`wait`, never sleeps. For mid-run interrupts: send the prompt, `wait` for
  `working`, then act.
- Textual draws to stderr, so `tui.sh` never redirects it. Tracebacks appear in the pane after
  exit, followed by `[ara tui exited: N]`. Any traceback or non-zero exit is a finding.
- `cat` the `.ansi` capture to check colours and leaked escape sequences.
- **Read every capture as a hostile reviewer would.** A capitalised URL, a wrong agent name, a
  stale footer, a misaligned border: each is a finding.
- For precise repros, write a Textual Pilot test in `$RUN/` modelled on
  `ara-tui/tests/test_tui_pickers.py` (`app.run_test(size=(w, h))`, `pilot.press`,
  `app.save_screenshot()`).

## 4. Session loop

1. Set up (§2), then do the **`chrome`** charter first: compare every label with `/health`.
2. **Loop until the gate passes:** take the next `plan.md` idea, run it, log it, and read the
   captures critically. When something looks off, isolate it at once, reproduce it, and record
   it as `QA-<n>`. Add new ideas as you go, because bugs cluster. Vary one thing at a time:
   size, timing of interrupt, a second client.
3. Run the gate: `$SHARED/scripts/qa-gate.sh "$RUN"`. On FAIL, go back to step 2.
4. Write regression tests if requested.
5. Write `$RUN/REPORT.md` from `$SHARED/references/report-template.md`, including the coverage
   table.
6. Tear down with `stop-ara.sh`. Reply with the report path, the findings table and the top 3
   issues.
