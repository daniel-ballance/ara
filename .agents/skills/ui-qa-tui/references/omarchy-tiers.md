# Omarchy TUI QA Tiers, Input Paths & Safety Gates

Ara's primary real-world TUI environment is **Omarchy** (`100.81.54.68`, Hyprland + Ghostty + `~/.config/tmux/tmux.conf` on tmux 3.8). Testing only via detached `tmux send-keys` hides entire classes of real keybinding conflicts, CSI-u encoding bugs, and compositor/terminal regressions.

## The `tmux send-keys` false-pass trap

Plain `tmux send-keys -t <pane> M-Enter` writes keystrokes **directly into the target pane's PTY**, completely **bypassing tmux's `-T root` key table**. On Omarchy, `~/.config/tmux/tmux.conf` binds numerous `-n` (`-T root`) shortcuts without a prefix:

- `bind -n M-Enter split-window -v`
- `bind -n M-S-Enter split-window -h`
- `bind -n M-Escape kill-pane`
- `bind -n M-Up switch-client -p` / `bind -n M-Down switch-client -n`
- `bind -n M-Left select-window -t -1` / `bind -n M-Right select-window -t +1`
- `bind -n M-1` .. `M-9` (`select-window`)
- `bind -n C-M-{Left,Right,Up,Down}` and `C-M-S-{Left,Right,Up,Down}`
- `set -g prefix C-Space` (`prefix2 C-b`), `set -g extended-keys on`, `set -g extended-keys-format csi-u`

If a test injects `M-Enter` or `M-Up` via plain `tmux send-keys -t <session>`, the pane receives it and the test **falsely passes**—even though in real Omarchy tmux, `Alt+Enter` splits the pane and `Alt+Up` switches tmux sessions!

### How Ara's QA harness avoids the trap

1. **Attached-client PTY bytes (`--via pty`, default on Tier A2 & Tier B):** `omarchy-tmux.py` attaches a real `tmux attach-session` client inside a controlling PTY (locally or over `ssh -tt`) and writes controlled terminal byte sequences (`\x1b\r` for `M-Enter`, `\x1b[13;2u` for CSI-u `Shift+Enter`, `\x07` for `Ctrl+G`, `\x18e` for `Ctrl+X e`, `\x11` for `Ctrl+Q`). Every byte passes through tmux's real input parser, `extended-keys`, `escape-time`, and `-T root` table.
2. **tmux 3.8 client lookup (`--via send-keys-k`):** `tmux -L <sock> send-keys -K -c <owned-client> <key>` instructs tmux to process the key as if pressed by `<owned-client>`, executing `-T root` and prefix bindings.
3. **Self-verifying root-table detector (`--verify-root-table`):** Before trusting any keybinding pass, run:
   ```bash
   # Real Omarchy ~/.config/tmux/tmux.conf over SSH (Tier A2)
   .agents/skills/ui-qa-tui/scripts/omarchy-tmux.py --verify-root-table

   # Pinned local fixture (Tier B / CI)
   .agents/skills/ui-qa-tui/scripts/omarchy-tmux.py --verify-root-table --local-fixture
   ```
   The detector starts a disposable private tmux server (`ara-qa-detect-*`), attaches a real client, sends `Alt+Enter` (`\x1b\r` via PTY and `M-Enter` via `send-keys -K -c`), confirms pane count increases `1 -> 2 -> 3`, and destroys the disposable server. If pane count does not increase, the harness itself is broken and keybinding results are invalid.

## Tier comparison & input paths

| Tier | Driver | Input path | Layers exercised | Uncovered layers |
|------|--------|------------|------------------|------------------|
| **Tier A1** | `omarchy-cua.sh` | OS/Wayland key events via `cua do key`/`hotkey` into a dedicated Ghostty window on an isolated background seat | Hyprland + Ghostty (`extended-keys`/CSI-u, font/glyphs, clipboard) + optional nested Omarchy `tmux.conf` + remote `ara tui` | None (full stack) |
| **Tier A2** | `omarchy-tmux.py` + `omarchy-host.sh` | Attached SSH PTY raw bytes + tmux 3.8 `send-keys -K -c <client>` against real `~/.config/tmux/tmux.conf` on Omarchy | Real Omarchy tmux 3.8 `-T root` bindings, `extended-keys-format csi-u`, reverse SSH tunnel, remote `ara tui` binary | Hyprland compositor binds, Ghostty keyboard encoding & GPU rendering |
| **Tier B** | `tui.sh --tier b` (`omarchy-tmux.py --local-clean` or `--local-fixture`) | Attached local PTY + private socket (`tmux -L ara-qa-<id>`) | Local `ara tui`, Textual rendering, resize, paste; with `--omarchy-fixture`, also exercises pinned `fixtures/omarchy-tmux.conf` `-T root` bindings | Real Omarchy host checkout, Hyprland, Ghostty |

## Preflight & host overrides

All scripts default to `ARA_QA_OMARCHY_HOST=100.81.54.68` and `ARA_QA_OMARCHY_ARA_DIR='$HOME/Code/ara'`. Override either via environment variables or `--host <host>`:

```bash
# Strictly read-only Omarchy check (never touches Hyprland focus or user tmux)
.agents/skills/ui-qa-tui/scripts/omarchy-host.sh check
.agents/skills/ui-qa-tui/scripts/omarchy-host.sh check --json

# Strictly read-only Tier A1 Cua + isolated-seat preflight
.agents/skills/ui-qa-tui/scripts/omarchy-cua.sh check
```

Check `ara_sha` vs `local_sha` in `omarchy-host.sh check`: Tier A2 runs the remote checkout's `.venv/bin/ara` against your local QA `ara serve` over the reverse SSH tunnel. If you are testing unpushed local `ara-tui` edits, either sync them to Omarchy first or explicitly test them on Tier B with `--omarchy-fixture` and record the Tier A2 gap.

## Reverse SSH tunnel (`omarchy-host.sh tunnel`)

Follows the same locked, run-scoped pattern as `ui-qa-web/scripts/sim-tunnel.sh`:

```bash
REMOTE_URL="$(.agents/skills/ui-qa-tui/scripts/omarchy-host.sh tunnel start "$RUN")"
.agents/skills/ui-qa-tui/scripts/omarchy-host.sh tunnel status "$RUN"
.agents/skills/ui-qa-tui/scripts/omarchy-host.sh tunnel stop "$RUN"
```

- Uses `ExitOnForwardFailure=yes`, `BatchMode=yes`, `flock` serialization, and `systemd-run --user --scope` when available (falling back to `setsid nohup`).
- Automatically selects a free remote loopback port if the local port is already bound on Omarchy, and verifies `http://127.0.0.1:<remote-port>/health` from Omarchy before returning.
- Records owned tunnel PID/unit, local/remote private tmux sockets, attach daemon PIDs, Cua QA windows, and remote `/tmp/ara-qa-*` temp dirs in `$RUN/omarchy-manifest.json`.

## Tier A1 Cua Driver setup & safety gates

Tier A1 (`omarchy-cua.sh`) enforces **zero foreground interference**:

1. **Preflight gate:** Verifies SSH reachability, `cua` CLI, `ghostty`, `hyprctl` + active Hyprland/Wayland socket, AND an **isolated background seat/plugin** (via `ARA_QA_CUA_SEAT`, Hyprland plugin list, or `cua` seat list).
2. **Graceful fallback:** If `cua` or background seat isolation is absent, `omarchy-cua.sh` exits cleanly (`0` by default; `3` with `--strict`) and prints:
   ```json
   {
     "tier": "a1",
     "status": "unavailable",
     "host": "100.81.54.68",
     "reason": "cua CLI not installed on Omarchy host; isolated background seat/plugin not detected (refusing to hijack user foreground focus)"
   }
   ```
   Callers MUST log this as an explicit Tier A1 coverage gap in `REPORT.md` and proceed with Tier A2 / Tier B. Never bypass the isolated-seat check to send blind keystrokes into the user's active desktop.
3. **Single owned window:** When available, `omarchy-cua.sh start` launches ONE uniquely titled Ghostty window (`--title="ara-qa-<slug>-<name>"`), supports `--mode bare` (direct Ghostty → Ara) and `--mode tmux` (Ghostty → private Omarchy tmux → Ara), records the window address/PID in `omarchy-manifest.json`, and `stop` closes ONLY that recorded address/PID.

## Evidence & readiness rules

- **Reversible readiness:** `omarchy-tmux.py start` waits for `#{alternate_on} == 1`, at least 3 non-empty rendered rows, two identical consecutive frames, and zero exit/traceback markers—never brittle `"Ask anything"` text scraping.
- **Authoritative idle check:** `tui.sh idle` checks `GET $ARA_QA_URL/health` (`activeThreads` + `threadStatuses`) alongside braille spinner detection—never brittle `"esc stops"` text scraping (which disappears at narrow terminal widths `< 64` columns).
- **Exit-status capture:** Every started session writes its exit code to a run-scoped `.exitcode` file, prints `[ara tui exited: N]`, and retains the pane (`remain-on-exit on`) so tracebacks are never lost. Inspect with `tui.sh exit-status "$RUN" <name>`.
- **Scoped teardown:** Always finish with `$SHARED/scripts/stop-ara.sh "$RUN"`. It calls `omarchy-host.sh cleanup "$RUN"` to tear down ONLY resources listed in `$RUN/omarchy-manifest.json`, leaving the user's tmux server, other QA runs, and all non-QA Omarchy windows untouched.
