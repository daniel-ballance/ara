#!/usr/bin/env bash
# Inspect the remote Omarchy QA host (read-only) and manage run-owned reverse SSH tunnels
# and resource teardown via <run-dir>/omarchy-manifest.json.
#
# Usage:
#   omarchy-host.sh [--host <ssh-host>] check [--json]
#   omarchy-host.sh [--host <ssh-host>] tunnel start  <run-dir> [local-port] [remote-port]
#   omarchy-host.sh [--host <ssh-host>] tunnel status <run-dir> [port]
#   omarchy-host.sh [--host <ssh-host>] tunnel stop   <run-dir>
#   omarchy-host.sh [--host <ssh-host>] cleanup <run-dir>
#
# Env:
#   ARA_QA_OMARCHY_HOST     SSH target for Omarchy host (default: 100.81.54.68)
#   ARA_QA_OMARCHY_ARA_DIR  Remote Ara checkout path (default: $HOME/Code/ara)
#   ARA_QA_PORT             Local QA server port override
#   ARA_QA_TOKEN            Optional Bearer token for /health verification
#
# Safety guarantees:
#   - `check` is strictly read-only and never touches Hyprland focus or user tmux sessions.
#   - `tunnel start` uses ExitOnForwardFailure=yes, flock serialization, and systemd-run --user --scope
#     when available (falling back to setsid nohup).
#   - Owned PIDs, systemd units, ports, tmux sockets, and QA windows are recorded in
#     <run-dir>/omarchy-manifest.json; `tunnel stop` and `cleanup` touch ONLY recorded run resources.
set -euo pipefail

OMARCHY_HOST="${ARA_QA_OMARCHY_HOST:-100.81.54.68}"
OMARCHY_ARA_DIR="${ARA_QA_OMARCHY_ARA_DIR:-\$HOME/Code/ara}"
SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=8)

while [ $# -gt 0 ]; do
  case "$1" in
    --host)
      OMARCHY_HOST="${2:?missing value for --host}"
      shift 2
      ;;
    -h|--help)
      sed -n '2,23p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      break
      ;;
  esac
done

CMD="${1:-}"
shift || true

update_manifest_tunnel() {
  local run_dir="$1" action="$2" host="${3:-}" lport="${4:-}" rport="${5:-}" pid="${6:-}" unit="${7:-}" log="${8:-}"
  python3 - "$run_dir/omarchy-manifest.json" "$run_dir" "$action" "$host" "$lport" "$rport" "$pid" "$unit" "$log" <<'PY'
import json, os, sys, tempfile

manifest_path, run_dir, action, host, lport, rport, pid, unit, log = sys.argv[1:10]
data = {}
if os.path.isfile(manifest_path):
    try:
        with open(manifest_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        data = {}

data.setdefault("version", 1)
data["run_dir"] = run_dir
if host:
    data["host"] = host
data.setdefault("local_sockets", [])
data.setdefault("remote_sockets", [])
data.setdefault("attach_daemons", [])
data.setdefault("cua_windows", [])
data.setdefault("remote_temp_dirs", [])

if action == "set":
    data["tunnel"] = {
        "host": host,
        "local_port": int(lport),
        "remote_port": int(rport),
        "pid": int(pid) if pid.isdigit() else None,
        "unit": unit or None,
        "log": log or None,
    }
elif action == "clear":
    data["tunnel"] = None

tmp_fd, tmp_path = tempfile.mkstemp(prefix=".omarchy-manifest.", dir=run_dir)
try:
    with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp_path, manifest_path)
finally:
    if os.path.exists(tmp_path):
        os.unlink(tmp_path)
PY
}

read_manifest_tunnel_field() {
  local run_dir="$1" field="$2"
  python3 - "$run_dir/omarchy-manifest.json" "$field" <<'PY'
import json, os, sys
path, field = sys.argv[1], sys.argv[2]
if not os.path.isfile(path):
    sys.exit(0)
try:
    data = json.load(open(path, "r", encoding="utf-8"))
except Exception:
    sys.exit(0)
t = data.get("tunnel") or {}
val = t.get(field)
if val is not None:
    print(val)
PY
}

resolve_port_and_token() {
  local run_dir="$1" port_arg="${2:-}"
  local env_port="" env_url="" env_token=""
  if [ -f "$run_dir/env" ]; then
    env_port="$(grep -s '^ARA_QA_PORT=' "$run_dir/env" | cut -d= -f2 || true)"
    env_url="$(grep -s '^ARA_QA_URL=' "$run_dir/env" | cut -d= -f2 || true)"
    env_token="$(grep -s '^ARA_QA_TOKEN=' "$run_dir/env" | cut -d= -f2 || true)"
  fi
  if [ -z "$env_port" ] && [ -n "$env_url" ]; then
    env_port="${env_url##*:}"
    env_port="${env_port%%/*}"
  fi
  LOCAL_PORT="${port_arg:-${ARA_QA_PORT:-$env_port}}"
  TOKEN="${ARA_QA_TOKEN:-$env_token}"
  if [ -z "$LOCAL_PORT" ] || ! [[ "$LOCAL_PORT" =~ ^[0-9]+$ ]]; then
    echo "ERROR: Could not determine numeric QA port from args, ARA_QA_PORT, or $run_dir/env." >&2
    exit 1
  fi
}

check_local_health() {
  local port="$1" token="${2:-}"
  local hdr=()
  [ -n "$token" ] && hdr=(-H "Authorization: Bearer $token")
  curl -fsS -m 3 "${hdr[@]}" "http://127.0.0.1:${port}/health" >/dev/null 2>&1
}

check_remote_health() {
  local host="$1" rport="$2" token="${3:-}"
  if [ -n "$token" ]; then
    printf 'header = "Authorization: Bearer %s"\n' "$token" | \
      ssh "${SSH_OPTS[@]}" "$host" "curl -fsS -m 4 -K - http://127.0.0.1:${rport}/health >/dev/null" 2>/dev/null
  else
    ssh "${SSH_OPTS[@]}" "$host" "curl -fsS -m 4 http://127.0.0.1:${rport}/health >/dev/null" 2>/dev/null
  fi
}

stop_tunnel_for_run() {
  local run_dir="$1"
  local unit="" pid=""
  unit="$(read_manifest_tunnel_field "$run_dir" unit)"
  pid="$(read_manifest_tunnel_field "$run_dir" pid)"
  [ -z "$unit" ] && [ -f "$run_dir/omarchy-tunnel.unit" ] && unit="$(cat "$run_dir/omarchy-tunnel.unit")"
  [ -z "$pid" ] && [ -f "$run_dir/omarchy-tunnel.pid" ] && pid="$(cat "$run_dir/omarchy-tunnel.pid")"

  if [ -n "$unit" ] && command -v systemctl >/dev/null 2>&1; then
    systemctl --user stop "$unit" 2>/dev/null || true
  fi
  if [ -n "$pid" ] && [[ "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null; then
    kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
    for _ in $(seq 1 20); do
      kill -0 "$pid" 2>/dev/null || break
      sleep 0.1
    done
  fi
  rm -f "$run_dir/omarchy-tunnel.unit" "$run_dir/omarchy-tunnel.pid"
  if [ -f "$run_dir/omarchy-manifest.json" ]; then
    update_manifest_tunnel "$run_dir" clear
  fi
}

case "$CMD" in
  check)
    AS_JSON=0
    for arg in "$@"; do
      case "$arg" in
        --json) AS_JSON=1 ;;
        *) echo "Unknown flag: $arg" >&2; exit 2 ;;
      esac
    done

    LOCAL_SHA="$(git -C "$(dirname "$0")" rev-parse --short HEAD 2>/dev/null || echo unknown)"
    if ! INFO="$(ssh "${SSH_OPTS[@]}" "$OMARCHY_HOST" "bash -lc '
      ARA_DIR=\"${OMARCHY_ARA_DIR}\"
      echo \"hostname=\$(hostname)\"
      echo \"arch=\$(uname -m)\"
      echo \"tmux=\$(tmux -V 2>/dev/null || echo missing)\"
      echo \"ghostty=\$(ghostty --version 2>/dev/null | head -n 1 || echo missing)\"
      echo \"hyprctl=\$(command -v hyprctl 2>/dev/null || echo missing)\"
      echo \"cua=\$(command -v cua 2>/dev/null || echo missing)\"
      echo \"tmux_conf=\$([ -f \"\$HOME/.config/tmux/tmux.conf\" ] && echo \"\$HOME/.config/tmux/tmux.conf\" || echo missing)\"
      echo \"ara_dir=\$ARA_DIR\"
      echo \"ara_dir_exists=\$([ -d \"\$ARA_DIR\" ] && echo yes || echo no)\"
      echo \"ara_sha=\$(git -C \"\$ARA_DIR\" rev-parse --short HEAD 2>/dev/null || echo missing)\"
      echo \"ara_dirty=\$([ -d \"\$ARA_DIR/.git\" ] && [ -n \"\$(git -C \"\$ARA_DIR\" status --porcelain 2>/dev/null | head -n 1)\" ] && echo yes || echo no)\"
      echo \"ara_bin=\$([ -x \"\$ARA_DIR/.venv/bin/ara\" ] && echo \"\$ARA_DIR/.venv/bin/ara\" || echo missing)\"
      echo \"python3=\$(command -v python3 2>/dev/null || echo missing)\"
      echo \"wayland=\$(ls /run/user/\$(id -u)/wayland-* 2>/dev/null | grep -v \"\\.lock$\" | head -n 1 || echo missing)\"
      echo \"hypr_sig=\$(ls /run/user/\$(id -u)/hypr 2>/dev/null | head -n 1 || echo missing)\"
    '" 2>&1)"; then
      if [ "$AS_JSON" -eq 1 ]; then
        python3 - "$OMARCHY_HOST" "$INFO" <<'PY'
import json, sys
print(json.dumps({
    "ok": False,
    "host": sys.argv[1],
    "reachable": False,
    "error": sys.argv[2].strip(),
}, indent=2))
PY
      else
        echo "ERROR: Cannot reach Omarchy host '$OMARCHY_HOST' via ssh (BatchMode=yes)." >&2
        echo "$INFO" >&2
      fi
      exit 1
    fi

    python3 - "$OMARCHY_HOST" "$LOCAL_SHA" "$AS_JSON" "$INFO" <<'PY'
import json, re, sys

host, local_sha, as_json_s, raw = sys.argv[1:5]
as_json = as_json_s == "1"
meta = {}
for line in raw.splitlines():
    if "=" in line:
        k, v = line.split("=", 1)
        meta[k.strip()] = v.strip()

tmux_str = meta.get("tmux", "missing")
m = re.search(r"(\d+)\.(\d+)", tmux_str)
tmux_ver = (int(m.group(1)), int(m.group(2))) if m else None
tmux_send_keys_k = bool(tmux_ver and tmux_ver >= (3, 4))

tier_a2_ready = (
    tmux_str != "missing"
    and meta.get("tmux_conf", "missing") != "missing"
    and meta.get("ara_bin", "missing") != "missing"
)
cua_installed = meta.get("cua", "missing") != "missing"
sha_matches_local = (
    meta.get("ara_sha", "missing") == local_sha
    and local_sha != "unknown"
)

payload = {
    "ok": tier_a2_ready,
    "reachable": True,
    "host": host,
    "hostname": meta.get("hostname", "unknown"),
    "arch": meta.get("arch", "unknown"),
    "tmux": tmux_str,
    "tmux_send_keys_k_supported": tmux_send_keys_k,
    "tmux_conf": meta.get("tmux_conf", "missing"),
    "ghostty": meta.get("ghostty", "missing"),
    "hyprctl": meta.get("hyprctl", "missing"),
    "hyprland_signature_present": meta.get("hypr_sig", "missing") != "missing",
    "wayland_socket": meta.get("wayland", "missing"),
    "cua": meta.get("cua", "missing"),
    "ara_dir": meta.get("ara_dir", ""),
    "ara_sha": meta.get("ara_sha", "missing"),
    "ara_dirty": meta.get("ara_dirty", "no") == "yes",
    "local_sha": local_sha,
    "sha_matches_local": sha_matches_local,
    "ara_bin": meta.get("ara_bin", "missing"),
    "tier_a2_ready": tier_a2_ready,
    "tier_a1_cua_installed": cua_installed,
}

if as_json:
    print(json.dumps(payload, indent=2))
else:
    print(
        f"omarchy_host={host} ({payload['hostname']}, {payload['arch']}, "
        f"{payload['tmux']}, {payload['ghostty']})"
    )
    print(f"  tmux_conf: {payload['tmux_conf']} (send-keys -K: {'yes' if tmux_send_keys_k else 'no'})")
    print(f"  hyprctl:   {payload['hyprctl']} (wayland: {payload['wayland_socket']})")
    print(f"  cua:       {payload['cua']}")
    sha_note = "matches local" if sha_matches_local else f"DIFFERS from local {local_sha}"
    dirty_note = " (dirty)" if payload["ara_dirty"] else ""
    print(f"  ara:       {payload['ara_bin']} @ {payload['ara_sha']}{dirty_note} [{sha_note}]")
    print(f"  tiers:     A2={'ready' if tier_a2_ready else 'NOT READY'}, A1={'cua-present (verify isolated seat via omarchy-cua.sh)' if cua_installed else 'unavailable (cua missing)'}")

if not tier_a2_ready:
    sys.exit(1)
PY
    ;;

  tunnel)
    SUB="${1:-}"
    RUN_DIR="${2:-}"
    PORT_ARG="${3:-}"
    RPORT_ARG="${4:-}"
    if [ -z "$SUB" ] || [ -z "$RUN_DIR" ]; then
      echo "usage: omarchy-host.sh [--host <host>] tunnel start|status|stop <run-dir> [local-port] [remote-port]" >&2
      exit 2
    fi
    mkdir -p "$RUN_DIR"
    RUN_DIR="$(cd "$RUN_DIR" && pwd)"

    case "$SUB" in
      status)
        resolve_port_and_token "$RUN_DIR" "$PORT_ARG"
        RPORT="${RPORT_ARG:-$(read_manifest_tunnel_field "$RUN_DIR" remote_port)}"
        RPORT="${RPORT:-$LOCAL_PORT}"
        MHOST="$(read_manifest_tunnel_field "$RUN_DIR" host)"
        THOST="${MHOST:-$OMARCHY_HOST}"
        if check_remote_health "$THOST" "$RPORT" "$TOKEN"; then
          echo "http://127.0.0.1:${RPORT}"
          exit 0
        fi
        exit 1
        ;;

      stop)
        stop_tunnel_for_run "$RUN_DIR"
        echo "Stopped Omarchy reverse tunnel for $RUN_DIR" >&2
        ;;

      start)
        resolve_port_and_token "$RUN_DIR" "$PORT_ARG"
        if ! check_local_health "$LOCAL_PORT" "$TOKEN"; then
          echo "ERROR: Local ara serve is not healthy at http://127.0.0.1:${LOCAL_PORT}/health. Start it first with start-ara.sh." >&2
          exit 1
        fi

        exec 9>"$RUN_DIR/omarchy-tunnel.lock"
        flock 9

        EXISTING_RPORT="$(read_manifest_tunnel_field "$RUN_DIR" remote_port)"
        EXISTING_HOST="$(read_manifest_tunnel_field "$RUN_DIR" host)"
        EXISTING_PID="$(read_manifest_tunnel_field "$RUN_DIR" pid)"
        if [ -n "$EXISTING_RPORT" ] && [ "${EXISTING_HOST:-$OMARCHY_HOST}" = "$OMARCHY_HOST" ] \
           && [ -n "$EXISTING_PID" ] && kill -0 "$EXISTING_PID" 2>/dev/null \
           && check_remote_health "$OMARCHY_HOST" "$EXISTING_RPORT" "$TOKEN"; then
          echo "Reusing active Omarchy reverse tunnel on ${OMARCHY_HOST} -> http://127.0.0.1:${EXISTING_RPORT}" >&2
          echo "http://127.0.0.1:${EXISTING_RPORT}"
          exit 0
        fi

        # Clean up any stale tunnel recorded for this run only.
        stop_tunnel_for_run "$RUN_DIR"

        REMOTE_PORT="${RPORT_ARG:-$LOCAL_PORT}"
        # If remote port is already bound on Omarchy (e.g. another user/process), pick a free remote port.
        if [ -z "$RPORT_ARG" ]; then
          if ssh "${SSH_OPTS[@]}" "$OMARCHY_HOST" "python3 -c 'import socket,sys; s=socket.socket(); rc=s.connect_ex((\"127.0.0.1\", int(sys.argv[1]))); s.close(); sys.exit(0 if rc == 0 else 1)' '$REMOTE_PORT'" 2>/dev/null; then
            REMOTE_PORT="$(ssh "${SSH_OPTS[@]}" "$OMARCHY_HOST" "python3 -c 'import socket; s=socket.socket(); s.bind((\"127.0.0.1\", 0)); print(s.getsockname()[1]); s.close()'")"
          fi
        fi

        LOG="$RUN_DIR/omarchy-tunnel.log"
        RUN_SLUG="$(basename "$RUN_DIR" | tr -cs 'A-Za-z0-9._-' '-' | sed 's/^-//;s/-$//' | cut -c1-40)"
        UNIT_NAME=""

        LAUNCH_CMD='
          setsid nohup ssh -o BatchMode=yes -o ConnectTimeout=8 -o ExitOnForwardFailure=yes \
            -o ServerAliveInterval=30 -o ServerAliveCountMax=3 \
            -N -R "127.0.0.1:$1:127.0.0.1:$2" "$3" >>"$4" 2>&1 </dev/null &
          echo $! >"$5"
        '

        if command -v systemd-run >/dev/null 2>&1 && systemd-run --user --scope --quiet --collect true >/dev/null 2>&1; then
          UNIT_BASE="ara-qa-omarchy-tunnel-${RUN_SLUG:-run}-${REMOTE_PORT}-$$"
          UNIT_NAME="${UNIT_BASE}.scope"
          systemd-run --user --scope --quiet --collect --unit="$UNIT_BASE" \
            bash -c "$LAUNCH_CMD" _ "$REMOTE_PORT" "$LOCAL_PORT" "$OMARCHY_HOST" "$LOG" "$RUN_DIR/omarchy-tunnel.pid" 9>&-
          echo "$UNIT_NAME" >"$RUN_DIR/omarchy-tunnel.unit"
        else
          bash -c "$LAUNCH_CMD" _ "$REMOTE_PORT" "$LOCAL_PORT" "$OMARCHY_HOST" "$LOG" "$RUN_DIR/omarchy-tunnel.pid" 9>&-
        fi

        PID="$(cat "$RUN_DIR/omarchy-tunnel.pid")"
        update_manifest_tunnel "$RUN_DIR" set "$OMARCHY_HOST" "$LOCAL_PORT" "$REMOTE_PORT" "$PID" "$UNIT_NAME" "$LOG"

        for _ in $(seq 1 30); do
          if check_remote_health "$OMARCHY_HOST" "$REMOTE_PORT" "$TOKEN"; then
            echo "http://127.0.0.1:${REMOTE_PORT}"
            exit 0
          fi
          if ! kill -0 "$PID" 2>/dev/null; then
            echo "ERROR: Omarchy reverse SSH tunnel exited early; see $LOG" >&2
            tail -20 "$LOG" >&2 || true
            stop_tunnel_for_run "$RUN_DIR"
            exit 1
          fi
          sleep 0.5
        done

        echo "ERROR: Omarchy reverse SSH tunnel did not verify on ${OMARCHY_HOST} at http://127.0.0.1:${REMOTE_PORT}/health; see $LOG" >&2
        tail -20 "$LOG" >&2 || true
        stop_tunnel_for_run "$RUN_DIR"
        exit 1
        ;;

      *)
        echo "usage: omarchy-host.sh [--host <host>] tunnel start|status|stop <run-dir> [local-port] [remote-port]" >&2
        exit 2
        ;;
    esac
    ;;

  cleanup)
    RUN_DIR="${1:?usage: omarchy-host.sh cleanup <run-dir>}"
    if [ ! -d "$RUN_DIR" ]; then
      exit 0
    fi
    RUN_DIR="$(cd "$RUN_DIR" && pwd)"
    MANIFEST="$RUN_DIR/omarchy-manifest.json"
    if [ ! -f "$MANIFEST" ]; then
      exit 0
    fi

    python3 - "$MANIFEST" <<'PY'
import json, os, shlex, signal, subprocess, sys, time

manifest_path = sys.argv[1]
try:
    with open(manifest_path, "r", encoding="utf-8") as f:
        data = json.load(f)
except Exception:
    sys.exit(0)

ssh_opts = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=6"]

# 1. Stop owned attached-client PTY daemons.
for entry in data.get("attach_daemons") or []:
    unit = entry.get("unit")
    pid = entry.get("pid")
    ctl = entry.get("ctl_sock")
    if unit:
        subprocess.run(["systemctl", "--user", "stop", unit], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if isinstance(pid, int) and pid > 1:
        try:
            os.kill(pid, signal.SIGTERM)
            for _ in range(15):
                os.kill(pid, 0)
                time.sleep(0.05)
        except ProcessLookupError:
            pass
        except PermissionError:
            pass
    if ctl and os.path.exists(ctl):
        try:
            os.unlink(ctl)
        except OSError:
            pass

# 2. Close owned Cua / Ghostty QA windows ONLY by recorded address/PID.
for win in data.get("cua_windows") or []:
    host = win.get("host") or data.get("host")
    addr = win.get("address")
    pid = win.get("pid")
    sock = win.get("tmux_socket")
    if host and addr:
        subprocess.run(
            ["ssh", *ssh_opts, host, f"bash -lc 'SIG=$(ls /run/user/$(id -u)/hypr 2>/dev/null | head -n1); [ -n \"$SIG\" ] && HYPRLAND_INSTANCE_SIGNATURE=\"$SIG\" hyprctl dispatch closewindow address:{shlex.quote(str(addr))} >/dev/null 2>&1 || true'"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    elif host and isinstance(pid, int) and pid > 1:
        subprocess.run(
            ["ssh", *ssh_opts, host, f"kill -TERM {pid} 2>/dev/null || true"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    if host and sock:
        subprocess.run(
            ["ssh", *ssh_opts, host, f"tmux -L {shlex.quote(sock)} kill-server 2>/dev/null || true"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

# 3. Kill run-owned local private tmux sockets.
for sock in data.get("local_sockets") or []:
    if sock:
        subprocess.run(["tmux", "-L", str(sock), "kill-server"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

# 4. Kill run-owned remote private tmux sockets.
for entry in data.get("remote_sockets") or []:
    host = entry.get("host") or data.get("host")
    sock = entry.get("socket")
    if host and sock:
        subprocess.run(
            ["ssh", *ssh_opts, host, f"tmux -L {shlex.quote(str(sock))} kill-server 2>/dev/null || true"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

# 5. Remove run-owned remote temp dirs (strictly under /tmp/ara-qa-*).
for entry in data.get("remote_temp_dirs") or []:
    host = entry.get("host") or data.get("host")
    path = str(entry.get("path") or "")
    if host and path.startswith("/tmp/ara-qa-") and ".." not in path:
        subprocess.run(
            ["ssh", *ssh_opts, host, f"rm -rf -- {shlex.quote(path)}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
PY

    stop_tunnel_for_run "$RUN_DIR"
    ;;

  *)
    echo "usage: omarchy-host.sh [--host <host>] check [--json] | tunnel start|status|stop <run-dir> [local-port] [remote-port] | cleanup <run-dir>" >&2
    exit 2
    ;;
esac
