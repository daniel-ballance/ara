---
name: ui-qa-tui
description: |
  Hardcore, adversarial QA of Ara's Textual TUI (ara-tui), driven as the real binary across real Omarchy (Hyprland + Ghostty + ~/.config/tmux/tmux.conf) via attached-client tmux (Tier A2) and Cua Driver + Ghostty (Tier A1), plus isolated local tmux (Tier B), against a live `ara serve` running GPT-6 Luna (High). Use when asked to QA, test, break, stress or audit the TUI or a TUI area (streaming, tool blocks, approvals/AskUser, stop/steer/queue, keybindings, canvas co-driving, sessions, terminal sizes/resize/paste/keys, auth). Finds and evidences defects and writes a report. It does NOT fix code. For the web UI use `ui-qa-web`.
---

# Ara TUI QA

You are a senior QA engineer paid by the confirmed bug. Your job is to **find, reproduce, and
evidence defects** in `ara-tui`—not to fix them and not to reassure anyone. Assume the TUI is
broken somewhere and go find it.

- `SHARED=<repo>/.agents/skills/ui-qa-shared`: server, gate, and report references shared with `ui-qa-web`. Read `$SHARED/references/common.md` during setup (especially § "Shared infrastructure etiquette").
- `references/charters.md`: attack charters (including `keybindings` and `canvas-codrive`).
- `references/omarchy-tiers.md`: Tier A1 / A2 / B input paths, Omarchy host preflight, the `tmux send-keys` false-pass trap, root-table detector, Cua Driver safety gates, and teardown.

## Testing tiers

1. **Tier A1 — Real Omarchy Ghostty + Hyprland via Cua Driver (`scripts/omarchy-cua.sh`, HIGHEST FIDELITY):**
   Uses Omarchy's official `omarchy/cua-driver-bin` (`CUA_DRIVER_RS_ENABLE_WAYLAND=1`) + `omarchy/cua-hyprland-plugin`, creates an ephemeral virtual Hyprland output (`HEADLESS-ARA-QA-*`, `no_initial_focus=true`), launches ONE standalone Ghostty window (`--gtk-single-instance=false --title="ara-qa-<slug>"`, `--mode tmux` or `--mode bare`) onto that virtual output without ever disturbing the user's physical display or focus, discovers the window via `cua-driver list_windows`, and captures verified Wayland PNG screenshots via `cua-driver get_window_state` (`grim -T <stableId>` fallback). Uses `cua-driver` `delivery_mode="background"` once `cua-hyprland-plugin` enables compositor agent-seat mutation; while in `discovery_only`, drives Ghostty's attached `tmux 3.8` client via `send-keys -K -c` and honestly logs `ghostty-cua-compositor-key-injection` in `uncovered_layers`. **Strict safety gate:** never escalates to `delivery_mode="foreground"` and refuses to run if `cua-driver` or headless output isolation is unavailable.
2. **Tier A2 — Real Omarchy Attached-Client `tmux` over SSH (`scripts/omarchy-tmux.py` + `scripts/omarchy-host.sh`, PRIMARY):**
   Starts a run-owned private tmux server (`tmux -L ara-qa-<id> -f "$HOME/.config/tmux/tmux.conf"`) on Omarchy, connects back to local `ara serve` over a run-owned reverse SSH tunnel (`omarchy-host.sh tunnel start`), attaches a real tmux client inside an SSH PTY, and delivers raw terminal byte sequences (`\x1b\r`, `\x1b[13;2u`, `\x07`, `\x18e`, `\x11`) or tmux 3.8 `send-keys -K -c <client>` so Omarchy's real `-T root` bindings (`-n M-Enter`, `-n M-Up`, `-n M-Escape`, `-n M-1..9`, `-n M-Left/Right`) **actually fire**. Always verify with `--verify-root-table` before testing `keybindings`.
3. **Tier B — Isolated Local `tmux` (`scripts/tui.sh --tier b`, FAST BREADTH & FALLBACK):**
   Uses a per-run private local tmux socket (`tmux -L ara-qa-<id>`) with an attached local PTY client so QA never pollutes the user's default tmux server. Pass `--omarchy-fixture` to load the pinned `fixtures/omarchy-tmux.conf` locally when Omarchy SSH is unavailable. Local Tier B cannot exercise real Ghostty/Hyprland input encoding or remote Omarchy checkout drift; always record uncovered layers in `REPORT.md`.

## The stopping rule (read this first)

**This is a long session. Use the whole timebox.** Write `REPORT.md` only after
`$SHARED/scripts/qa-gate.sh "$RUN"` prints `GATE: PASS` (timebox expired, or `$RUN/BLOCKED.md`
records a hard blocker with evidence and tried workarounds). **Running out of Ara turns does not
end the session**—switch to zero-turn testing: keybinding/chord sweeps, resize storms, bracketed
paste, pickers, `/keys`, `/resume`, Canvas toggle/co-drive, relaunch/replay, parity, and
server-truth checks on existing threads.

**Do not end your turn while the gate fails.** Nobody is watching this session, and nobody will
reply to an "incomplete" message. If a command is still running, wait for it. Only two things end
a session: `GATE: PASS` followed by the report, or a written `BLOCKED.md`. When tempted to wrap
up, run the gate; if it fails, close every open lead in `log.md`, then take the next idea from
`plan.md` (see `common.md` § "Pacing and leads": one Ara turn at a time, leads before new ideas).

## Resuming a stopped session

If invoked as `$ui-qa-tui resume <run-dir>`, or if a recent run dir's gate still fails, **continue
that run; don't start a new one.** Its `env` keeps the original deadline and turn budget:

1. `source <run-dir>/env`, then run `$SHARED/scripts/start-ara.sh <run-dir>` (and for Tier A2/A1,
   `$SKILL/scripts/omarchy-host.sh tunnel start <run-dir>` — both are locked and idempotent).
2. Read `plan.md` and `log.md`, and run `qa-gate.sh` to check remaining time and turns.
3. Run `pgrep -af "<run-dir>"`: wait for any still-running probes instead of starting duplicates.
4. Log `- HH:MM [resume] ...` and resume the session loop.

## 0. Parse the invocation

`$ui-qa-tui <instructions>`. Defaults for anything not given:

| Parameter | Default | Notes |
|-----------|---------|-------|
| charters | `chrome` + `keybindings` + inferred | names from `references/charters.md`, or free-text focus |
| tier | `a2` if Omarchy reachable, else `b` | `a1` (Cua + Ghostty), `a2` (Omarchy tmux), `b` (local private tmux; add `--omarchy-fixture` for root-table fixture) |
| omarchy host | `100.81.54.68` | override with `ARA_QA_OMARCHY_HOST=<host>` |
| timebox | 60 min | `ARA_QA_TIMEBOX_MIN`, enforced by the gate |
| turn budget | 40 Ara turns | `ARA_QA_TURN_BUDGET`; each turn costs real GPT-6 Luna tokens |
| agent under test | `py` | `ara` for sub-agents, planning, Canvas, or workflows |
| regression tests | off | `with tests`: one failing Pilot test per confirmed bug, in `$RUN` |

If the user named a PR, branch, or diff, inspect it first and aim charters at what changed.

## 1. Ground rules

- **Never edit tracked source files.** Everything goes under `$RUN`, never `/tmp` on the local host (remote sentinel helpers on Omarchy live strictly under `/tmp/ara-qa-*`, registered in `omarchy-manifest.json` and removed on teardown).
- **Respect shared infrastructure** (`common.md` § "Shared infrastructure etiquette"): **never** kill processes by name/pattern, **never** touch the user's default tmux server (always private `-L ara-qa-<id>`), and **never** hijack the user's foreground Hyprland window/focus on Omarchy.
- **Avoid the `tmux send-keys` false-pass trap:** raw pane `tmux send-keys -t <pane>` bypasses tmux's `-T root` table. Always drive keybinding tests through attached-client PTY bytes (`--via pty`) or tmux 3.8 `send-keys -K -c <client>` (`--via send-keys-k`), and run `--verify-root-table` first.
- **Always state the verification tier & input path.** Every finding MUST record its Tier (`A1`, `A2`, or `B`), input path (`cua-ghostty`, `omarchy-ssh-attached-pty`, `send-keys-k`, `local-fixture-pty`, or `local-clean-pty`), host/tmux/Ghostty versions, and any uncovered layers.
- **The agent under test has a real shell** in `$ARA_QA_WORKSPACE`. Never approve commands targeting paths outside it.
- **No evidence, no bug.** Every finding needs captures (`.txt`, `.ansi`, or `.png`), JSON status, or logs under `$RUN/evidence/`.
- **Reproduce twice** from a clean state, or report as flaky with hit rate.
- **Label root-cause guesses as guesses.**

## 2. Set up the run (once)

```bash
REPO=$(git rev-parse --show-toplevel); SHARED=$REPO/.agents/skills/ui-qa-shared; SKILL=$REPO/.agents/skills/ui-qa-tui
RUN=$REPO/.qa-runs/$(date +%Y%m%d-%H%M%S)-tui-<charters>
ARA_QA_NO_WEB=1 ARA_QA_TIMEBOX_MIN=<timebox> ARA_QA_TURN_BUDGET=<budget> $SHARED/scripts/start-ara.sh "$RUN" py
source "$RUN/env"

# Preflight Omarchy Tier A2 & Tier A1 (strictly read-only; never disturbs desktop)
$SKILL/scripts/omarchy-host.sh check
$SKILL/scripts/omarchy-cua.sh check

# Prove Omarchy `-T root` interception actually fires (disposable private socket)
$SKILL/scripts/tui.sh verify-root-table             # real Omarchy over SSH (Tier A2)
# Or offline/CI fallback:
$SKILL/scripts/tui.sh --omarchy-fixture verify-root-table
```

Every later shell command starts with `source "$RUN/env"` using the absolute run dir path.

1. Check `curl -s $ARA_QA_URL/health`: model must be `chatgpt:gpt-6-luna`, effort `high`. If turn 1 fails auth, write `BLOCKED.md` and tell the user to run `uv run ara login chatgpt`. Never switch models.
2. Run the fast zero-LLM smoke gate first to baseline startup and keybindings:
   `python3 $SKILL/scripts/tui-smoke.py --url "$ARA_QA_URL" --tier auto --output-dir "$RUN/evidence/smoke"`
3. If Omarchy's remote Ara SHA differs from local `HEAD`, note it explicitly in `log.md` and `REPORT.md` (Tier A2 tests the remote checkout; sync or test locally with `--tier b --omarchy-fixture` as appropriate).
4. Read relevant TUI sources (`ara-tui/src/ara/tui/app.py`, `canvas_controller.py`, `widgets/composer.py`, `transport/`), write `$RUN/plan.md` with 15–30 concrete attack ideas tagged by charter and tier, and start `$RUN/log.md`.

Teardown, only after the report: `$SHARED/scripts/stop-ara.sh "$RUN"` (which also runs `omarchy-host.sh cleanup "$RUN"` to tear down ONLY run-owned tunnels, private sockets, attach daemons, and QA windows recorded in `omarchy-manifest.json`).

## 3. Drive the TUI: `scripts/tui.sh` & helpers

Read [references/omarchy-tiers.md](references/omarchy-tiers.md) for full details on input paths and Omarchy flags.

```bash
T=$SKILL/scripts/tui.sh
$T --tier a2 start "$RUN" main 100 30     # Real Omarchy tmux (starts reverse tunnel + attached SSH PTY)
# Or Tier B local private tmux (add --omarchy-fixture to load fixtures/omarchy-tmux.conf):
$T --tier b  start "$RUN" local 100 30

$T type   "$RUN" main "Run 'cat data/ansi.txt' with the shell."; $T keys "$RUN" main Enter
$T idle   "$RUN" main 300                 # Server /health activeThreads + spinner check (not brittle text scrape)
$T shot   "$RUN" main ansi                # Prints screen; saves evidence/main-ansi.{txt,ansi}
$T wait   "$RUN" main 'Allow|Deny' 60     # Waits for a regex (approvals, pickers, markers)
$T resize "$RUN" main 40 12               # TIOCSWINSZ on attached PTY + resize-window
$T paste  "$RUN" main "$ARA_QA_WORKSPACE/data/big.log"
$T keys   "$RUN" main ctrl+g              # Routed through attached PTY (or --via send-keys-k)
$T bytes  "$RUN" main '\x1b[13;2u'        # Raw CSI-u Shift+Enter bytes through attached PTY
$T exit-status "$RUN" main                # JSON: exists, alternate_on, pane_dead, exit_code, has_traceback, pane_count
$T stop   "$RUN" main
```

- Subsequent commands auto-resolve the session's tier from `$RUN/tmux/<name>.json`, so you only need `--tier` on `start`.
- Use several named sessions (`main`, `narrow`, `second`) for different sizes or a second client on the same server.
- Use `idle`/`wait`, never sleeps. Textual draws to stderr, so tracebacks and `[ara tui exited: N]` appear in the pane and in `exit-status`. Any traceback or unexpected non-zero exit is a finding.
- Inspect `.ansi` captures for colour bleed and leaked escape sequences. Read every capture as a hostile reviewer.
- For precise repros, write a Textual Pilot test in `$RUN/` modelled on `ara-tui/tests/test_tui_pickers.py`.

## 4. Session loop

1. Set up (§2), confirm `verify-root-table`, and run the **`chrome`** charter first: compare every label with `/health`.
2. **Loop until `qa-gate.sh` prints `GATE: PASS`:** take the next `plan.md` idea, run it on the highest available tier (`A1` → `A2` → `B`), log it, and inspect captures critically. Isolate and reproduce defects twice as `QA-<n>` (with Tier, input path, host/tmux/Ghostty versions).
3. Run the gate: `$SHARED/scripts/qa-gate.sh "$RUN"`. On FAIL, go back to step 2.
4. Write regression tests if requested (`with tests`).
5. Write `$RUN/REPORT.md` from `$SHARED/references/report-template.md`, including the coverage table, TUI Tier / input path metadata, and any uncovered layers (e.g. Tier A1 Cua unavailability).
6. Tear down with `$SHARED/scripts/stop-ara.sh "$RUN"`. Reply with the report path, findings table, top 3 issues, and tier coverage summary.
