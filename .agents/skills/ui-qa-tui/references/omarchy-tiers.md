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
| **Tier A1** | `omarchy-cua.sh` | Omarchy `cua-driver` (`CUA_DRIVER_RS_ENABLE_WAYLAND=1`) + `cua-hyprland-plugin` + standalone Ghostty on an ephemeral Hyprland headless output (`HEADLESS-ARA-QA-*`, `no_initial_focus=true`); `cua-driver` `get_window_state` PNG capture (with `grim -T <stableId>` fallback); `cua-driver` `delivery_mode="background"` when plugin mutation is enabled, else Ghostty-attached `tmux 3.8` `send-keys -K -c` | Hyprland compositor + Ghostty GPU rendering, fonts/glyphs & theme + real Omarchy `tmux.conf` + remote `ara tui` | None when `cua-hyprland-plugin` enables compositor agent-seat mutation; while in `discovery_only`, honestly logs `ghostty-cua-compositor-key-injection` |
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

Install on Omarchy using Omarchy's official repo packages (per Omarchy's built-in `omarchy` skill — never bypass pacman with vendor `curl | sh`):

```bash
omarchy pkg add cua-driver-bin cua-hyprland-plugin
cua-hyprland-plugin-load
# Persist across reboots in ~/.config/hypr/autostart.lua:
#   o.exec_on_start("cua-hyprland-plugin-load")
```

Tier A1 (`omarchy-cua.sh`) enforces **zero foreground interference**:

1. **Preflight gate:** Verifies SSH reachability, `cua-driver` (with `CUA_DRIVER_RS_ENABLE_WAYLAND=1`), `ghostty`, `hyprctl` + active Hyprland/Wayland socket, `tmux`, and `hyprctl -j cua:status` plugin state.
2. **Headless virtual output isolation:** `omarchy-cua.sh start` creates an ephemeral virtual Hyprland output (`hyprctl output create headless HEADLESS-ARA-QA-<slug>`), launches ONE standalone Ghostty window (`--gtk-single-instance=false --class=ara.qa.<slug> --title=ara-qa-<slug>`) silently onto that virtual output's workspace (`workspace = "<ws> silent", float = true, no_initial_focus = true`), starts a per-run ephemeral `cua-driver serve` daemon, verifies `cua-driver call list_windows` observes the Ghostty PID, and captures verified native Wayland PNG screenshots via `cua-driver call get_window_state` (never touching physical monitors or user focus).
3. **Never steals focus for input:** `omarchy-cua.sh` NEVER escalates to `delivery_mode: "foreground"`. While `cua-hyprland-plugin` is in `discovery_only` (`mutation: "disabled_pending_rfc_and_agent_seat"`), keys are routed through the live Ghostty-attached `tmux 3.8` client (`send-keys -K -c <client>`, exercising real `~/.config/tmux/tmux.conf` `-T root` bindings and rendering live inside Ghostty) and the compositor key-injection gap is honestly listed in `uncovered_layers`.
4. **Scoped rollback & teardown:** Every handle (`address`, `stable_id`, Ghostty PID identity, `cua-driver` daemon socket/PID identity, private tmux socket, `HEADLESS-ARA-QA-*` output, `/tmp/ara-qa-cua-*`) is recorded in `omarchy-manifest.json` and cleaned up on `stop` or `omarchy-host.sh cleanup`.

## Evidence & readiness rules

- **Reversible readiness:** `omarchy-tmux.py start` waits for `#{alternate_on} == 1`, at least 3 non-empty rendered rows, two identical consecutive frames, and zero exit/traceback markers—never brittle `"Ask anything"` text scraping.
- **Authoritative idle check:** `tui.sh idle` checks `GET $ARA_QA_URL/health` (`activeThreads` + `threadStatuses`) alongside braille spinner detection—never brittle `"esc stops"` text scraping (which disappears at narrow terminal widths `< 64` columns).
- **Exit-status capture:** Every started session writes its exit code to a run-scoped `.exitcode` file, prints `[ara tui exited: N]`, and retains the pane (`remain-on-exit on`) so tracebacks are never lost. Inspect with `tui.sh exit-status "$RUN" <name>`.
- **Scoped teardown:** Always finish with `$SHARED/scripts/stop-ara.sh "$RUN"`. It calls `omarchy-host.sh cleanup "$RUN"` to tear down ONLY resources listed in `$RUN/omarchy-manifest.json`, leaving the user's tmux server, other QA runs, and all non-QA Omarchy windows untouched.
