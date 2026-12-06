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
#     when available (falling back to setsid nohup), checks tunnel liveness BEFORE remote /health,
#     and verifies remote /health `runtimeId` matches the local server's `runtimeId`.
#   - Owned PIDs are recorded with process start time (/proc/<pid>/stat field 22 + lstart) and
#     command signature; `tunnel stop` and `cleanup` verify PID identity before signaling and
#     remove consumed entries from <run-dir>/omarchy-manifest.json.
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
      sed -n '2,25p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      break
      ;;
  esac
done

CMD="${1:-}"
shift || true

sh_quote() {
  printf "'%s'" "${1//\'/\'\\\'\'}"
}

# Run a bash script supplied on stdin on the remote host with safely quoted positional args.
ssh_bash_s() {
  local host="$1"
  shift
  local remote_cmd="bash -s --"
  local arg
  for arg in "$@"; do
    remote_cmd+=" $(sh_quote "$arg")"
  done
  ssh "${SSH_OPTS[@]}" "$host" "$remote_cmd"
}

# Run a bash script supplied on stdin with positional args and a secret delivered via stdin JSON
# (so the secret never appears in SSH remote argv or `ps` output).
ssh_bash_s_with_secret() {
  local host="$1" secret="$2"
  shift 2
  local script
  script="$(cat)"
  python3 - "$secret" "$script" "$@" <<'PY' | \
    ssh "${SSH_OPTS[@]}" "$host" \
      'python3 -c "import json,os,subprocess,sys; p=json.load(sys.stdin); env=dict(os.environ, ARA_REMOTE_SECRET=p[\"secret\"]); r=subprocess.run([\"bash\",\"-s\",\"--\",*p[\"args\"]], input=p[\"script\"].encode(), env=env); sys.exit(r.returncode)"'
import json, sys
print(json.dumps({"secret": sys.argv[1], "script": sys.argv[2], "args": sys.argv[3:]}))
PY
}

capture_local_pid_identity() {
  local pid="$1"
  python3 - "$pid" <<'PY'
import json, subprocess, sys

pid = sys.argv[1]
ticks = ""
try:
    s = open(f"/proc/{pid}/stat", "r", encoding="utf-8", errors="replace").read()
    rp = s.rfind(")")
    if rp != -1:
        fields = s[rp + 2:].split()
        if len(fields) > 19:
            ticks = fields[19]
except OSError:
    pass

def ps_field(fmt):
    res = subprocess.run(["ps", "-o", fmt, "-p", pid], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    return res.stdout.strip() if res.returncode == 0 else ""

lstart = ps_field("lstart=")
cmd = ps_field("args=")[:200]
print(json.dumps({"pid_start_ticks": ticks, "pid_lstart": lstart, "pid_cmd": cmd}))
PY
}

local_pid_matches() {
  local pid="$1" exp_ticks="${2:-}" exp_lstart="${3:-}" exp_cmd="${4:-}"
  python3 - "$pid" "$exp_ticks" "$exp_lstart" "$exp_cmd" <<'PY'
import os, subprocess, sys

pid_s, exp_ticks, exp_lstart, exp_cmd = sys.argv[1:5]
if not pid_s.isdigit() or int(pid_s) <= 1:
    sys.exit(1)
if not (exp_ticks or exp_lstart):
    sys.exit(1)
pid = int(pid_s)
try:
    os.kill(pid, 0)
except OSError:
    sys.exit(1)

if exp_ticks:
    try:
        s = open(f"/proc/{pid}/stat", "r", encoding="utf-8", errors="replace").read()
        rp = s.rfind(")")
        fields = s[rp + 2:].split() if rp != -1 else []
        live_ticks = fields[19] if len(fields) > 19 else ""
    except OSError:
        sys.exit(1)
    if live_ticks != exp_ticks:
        sys.exit(1)
elif exp_lstart:
    res = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    if res.returncode != 0 or res.stdout.strip() != exp_lstart:
        sys.exit(1)

if exp_cmd:
    res = subprocess.run(["ps", "-o", "args=", "-p", str(pid)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    live_cmd = res.stdout.strip()[:200] if res.returncode == 0 else ""
    if not live_cmd:
        sys.exit(1)
    # Match either exact recorded cmd or expected signature token (e.g. "ssh")
    if live_cmd != exp_cmd and exp_cmd not in live_cmd:
        sys.exit(1)

sys.exit(0)
PY
}

json_field() {
  python3 - "$1" "$2" <<'PY'
import json, sys
try:
    d = json.loads(sys.argv[1])
except Exception:
    sys.exit(0)
val = d.get(sys.argv[2])
if val is not None:
    print(val)
PY
}

update_manifest_tunnel() {
  local run_dir="$1" action="$2"
  shift 2
  python3 - "$run_dir/omarchy-manifest.json" "$run_dir" "$action" "$@" <<'PY'
import fcntl, json, os, sys, tempfile

manifest_path, run_dir, action = sys.argv[1:4]
rest = sys.argv[4:]

lock_path = os.path.join(run_dir, ".omarchy-manifest.lock")
with open(lock_path, "w", encoding="utf-8") as lf:
    fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
    data = {}
    if os.path.isfile(manifest_path):
        try:
            with open(manifest_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = {}

    data.setdefault("version", 1)
    data["run_dir"] = run_dir
    data.setdefault("local_sockets", [])
    data.setdefault("remote_sockets", [])
    data.setdefault("local_sessions", [])
    data.setdefault("remote_sessions", [])
    data.setdefault("attach_daemons", [])
    data.setdefault("cua_windows", [])
    data.setdefault("remote_temp_dirs", [])

    if action == "set":
        host, lport, rport, pid, unit, log, ticks, lstart, cmd, runtime_id = (rest + [""] * 10)[:10]
        if host:
            data["host"] = host
        data["tunnel"] = {
            "host": host,
            "local_port": int(lport),
            "remote_port": int(rport),
            "pid": int(pid) if pid.isdigit() else None,
            "pid_start_ticks": ticks or None,
            "pid_lstart": lstart or None,
            "pid_cmd": cmd or None,
            "unit": unit or None,
            "log": log or None,
            "runtime_id": runtime_id or None,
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

fetch_local_health_json() {
  local port="$1" token="${2:-}"
  if ! [[ "$port" =~ ^[0-9]+$ ]]; then
    return 1
  fi
  if [ -n "$token" ]; then
    printf 'header = "Authorization: Bearer %s"\n' "$token" | \
      curl -fsS -m 3 -K - "http://127.0.0.1:${port}/health" 2>/dev/null
  else
    curl -fsS -m 3 "http://127.0.0.1:${port}/health" 2>/dev/null
  fi
}

fetch_remote_health_json() {
  local host="$1" rport="$2" token="${3:-}"
  if ! [[ "$rport" =~ ^[0-9]+$ ]]; then
    return 1
  fi
  ssh_bash_s_with_secret "$host" "$token" "$rport" <<'REMOTE_EOF' 2>/dev/null
set -euo pipefail
PORT="$1"
TOKEN_VAL="${ARA_REMOTE_SECRET:-}"
unset ARA_REMOTE_SECRET
if [ -n "$TOKEN_VAL" ]; then
  printf 'header = "Authorization: Bearer %s"\n' "$TOKEN_VAL" | \
    curl -fsS -m 4 -K - "http://127.0.0.1:${PORT}/health"
else
  curl -fsS -m 4 "http://127.0.0.1:${PORT}/health"
fi
REMOTE_EOF
}

verify_remote_health() {
  local host="$1" rport="$2" token="${3:-}" expected_runtime_id="${4:-}"
  local raw=""
  if ! raw="$(fetch_remote_health_json "$host" "$rport" "$token")"; then
    return 1
  fi
  python3 - "$raw" "$expected_runtime_id" <<'PY'
import json, sys
raw, expected_rid = sys.argv[1:3]
try:
    data = json.loads(raw)
except Exception:
    sys.exit(1)
if not isinstance(data, dict) or data.get("status") != "ok":
    sys.exit(1)
if expected_rid:
    remote_rid = str(data.get("runtimeId") or "")
    if remote_rid != expected_rid:
        sys.exit(1)
sys.exit(0)
PY
}

stop_tunnel_for_run() {
  local run_dir="$1"
  local unit="" pid="" ticks="" lstart="" cmd=""
  unit="$(read_manifest_tunnel_field "$run_dir" unit)"
  pid="$(read_manifest_tunnel_field "$run_dir" pid)"
  ticks="$(read_manifest_tunnel_field "$run_dir" pid_start_ticks)"
  lstart="$(read_manifest_tunnel_field "$run_dir" pid_lstart)"
  cmd="$(read_manifest_tunnel_field "$run_dir" pid_cmd)"
  [ -z "$unit" ] && [ -f "$run_dir/omarchy-tunnel.unit" ] && unit="$(cat "$run_dir/omarchy-tunnel.unit")"

  if [ -n "$unit" ] && command -v systemctl >/dev/null 2>&1; then
    systemctl --user stop "$unit" 2>/dev/null || true
  fi

  # NEVER blindly kill a stored PID/PGID: require verified PID identity first.
  if [ -n "$pid" ] && local_pid_matches "$pid" "$ticks" "$lstart" "${cmd:-ssh}"; then
    python3 - "$pid" "$ticks" "$lstart" "${cmd:-ssh}" <<'PY'
import os, signal, subprocess, sys, time

pid = int(sys.argv[1])
exp_ticks, exp_lstart, exp_cmd = sys.argv[2:5]

def still_matches():
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    if exp_ticks:
        try:
            s = open(f"/proc/{pid}/stat", "r", encoding="utf-8", errors="replace").read()
            rp = s.rfind(")")
            fields = s[rp + 2:].split() if rp != -1 else []
            if len(fields) <= 19 or fields[19] != exp_ticks:
                return False
        except OSError:
            return False
    elif exp_lstart:
        res = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        if res.returncode != 0 or res.stdout.strip() != exp_lstart:
            return False
    return True

def signal_verified(sig):
    if not still_matches():
        return
    try:
        pgid = os.getpgid(pid)
        if pgid == pid:
            os.killpg(pgid, sig)
        else:
            os.kill(pid, sig)
    except OSError:
        pass

signal_verified(signal.SIGTERM)
for _ in range(20):
    if not still_matches():
        sys.exit(0)
    time.sleep(0.1)
signal_verified(signal.SIGKILL)
PY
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
    if ! INFO="$(ssh_bash_s "$OMARCHY_HOST" "$OMARCHY_ARA_DIR" <<'REMOTE_EOF' 2>&1
set -euo pipefail
ARA_DIR_ARG="$1"
case "$ARA_DIR_ARG" in
  '$HOME'/*) ARA_DIR="$HOME/${ARA_DIR_ARG#\$HOME/}" ;;
  '~'/*)     ARA_DIR="$HOME/${ARA_DIR_ARG#\~/}" ;;
  '$HOME'|'~') ARA_DIR="$HOME" ;;
  *)         ARA_DIR="$ARA_DIR_ARG" ;;
esac
echo "hostname=$(hostname)"
echo "arch=$(uname -m)"
echo "tmux=$(tmux -V 2>/dev/null || echo missing)"
echo "ghostty=$(ghostty --version 2>/dev/null | head -n 1 || echo missing)"
echo "hyprctl=$(command -v hyprctl 2>/dev/null || echo missing)"
CUA_DRIVER_BIN="$(command -v cua-driver 2>/dev/null || command -v cua 2>/dev/null || true)"
if [ -n "$CUA_DRIVER_BIN" ]; then
  CUA_VER="$("$CUA_DRIVER_BIN" --version 2>/dev/null | head -n 1 || echo "$CUA_DRIVER_BIN")"
  echo "cua=${CUA_VER}"
  echo "cua_bin=${CUA_DRIVER_BIN}"
else
  echo "cua=missing"
  echo "cua_bin=missing"
fi
echo "cua_plugin_loader=$(command -v cua-hyprland-plugin-load 2>/dev/null || echo missing)"
echo "tmux_conf=$([ -f "$HOME/.config/tmux/tmux.conf" ] && echo "$HOME/.config/tmux/tmux.conf" || echo missing)"
echo "ara_dir=$ARA_DIR"
echo "ara_dir_exists=$([ -d "$ARA_DIR" ] && echo yes || echo no)"
echo "ara_sha=$(git -C "$ARA_DIR" rev-parse --short HEAD 2>/dev/null || echo missing)"
echo "ara_dirty=$([ -d "$ARA_DIR/.git" ] && [ -n "$(git -C "$ARA_DIR" status --porcelain 2>/dev/null | head -n 1)" ] && echo yes || echo no)"
echo "ara_bin=$([ -x "$ARA_DIR/.venv/bin/ara" ] && echo "$ARA_DIR/.venv/bin/ara" || echo missing)"
echo "python3=$(command -v python3 2>/dev/null || echo missing)"
echo "wayland=$(ls "/run/user/$(id -u)"/wayland-* 2>/dev/null | grep -v '\.lock$' | head -n 1 || echo missing)"
HYPR_SIG_VAL="$(ls -1t "/run/user/$(id -u)/hypr" 2>/dev/null | head -n 1 || echo missing)"
echo "hypr_sig=${HYPR_SIG_VAL}"
if [ "$HYPR_SIG_VAL" != "missing" ] && command -v hyprctl >/dev/null 2>&1; then
  CUA_PLUGIN_JSON="$(HYPRLAND_INSTANCE_SIGNATURE="$HYPR_SIG_VAL" hyprctl -j cua:status 2>/dev/null | tr '\n' ' ' || true)"
  echo "cua_plugin_json=${CUA_PLUGIN_JSON}"
else
  echo "cua_plugin_json="
fi
REMOTE_EOF
)"; then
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
cua_plugin = {"loader": meta.get("cua_plugin_loader", "missing"), "loaded": False, "state": None, "abi_match": False}
raw_plugin_json = meta.get("cua_plugin_json", "")
if raw_plugin_json.startswith("{"):
    try:
        pj = json.loads(raw_plugin_json)
        cua_plugin["loaded"] = pj.get("name") == "cua-hyprland-plugin"
        cua_plugin["state"] = pj.get("state")
        cua_plugin["abi_match"] = bool((pj.get("abi") or {}).get("match"))
        cua_plugin["mutation"] = (pj.get("capabilities") or {}).get("mutation")
    except Exception:
        pass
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
    "cua_bin": meta.get("cua_bin", "missing"),
    "cua_plugin": cua_plugin,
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
    plugin_note = f"plugin={cua_plugin['state']} abi_match={cua_plugin['abi_match']}" if cua_plugin["loaded"] else f"plugin_loader={cua_plugin['loader']}"
    print(f"  cua:       {payload['cua']} ({plugin_note})")
    sha_note = "matches local" if sha_matches_local else f"DIFFERS from local {local_sha}"
    dirty_note = " (dirty)" if payload["ara_dirty"] else ""
    print(f"  ara:       {payload['ara_bin']} @ {payload['ara_sha']}{dirty_note} [{sha_note}]")
    print(f"  tiers:     A2={'ready' if tier_a2_ready else 'NOT READY'}, A1={'ready (omarchy cua-driver + headless Ghostty)' if cua_installed else 'unavailable (cua-driver missing)'}")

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
        LOCAL_HEALTH="$(fetch_local_health_json "$LOCAL_PORT" "$TOKEN" || true)"
        LOCAL_RUNTIME_ID="$(json_field "$LOCAL_HEALTH" runtimeId)"
        RPORT="${RPORT_ARG:-$(read_manifest_tunnel_field "$RUN_DIR" remote_port)}"
        RPORT="${RPORT:-$LOCAL_PORT}"
        MHOST="$(read_manifest_tunnel_field "$RUN_DIR" host)"
        THOST="${MHOST:-$OMARCHY_HOST}"
        MPID="$(read_manifest_tunnel_field "$RUN_DIR" pid)"
        MTICKS="$(read_manifest_tunnel_field "$RUN_DIR" pid_start_ticks)"
        MLSTART="$(read_manifest_tunnel_field "$RUN_DIR" pid_lstart)"
        MCMD="$(read_manifest_tunnel_field "$RUN_DIR" pid_cmd)"
        if [ -n "$MPID" ] && ! local_pid_matches "$MPID" "$MTICKS" "$MLSTART" "${MCMD:-ssh}"; then
          exit 1
        fi
        if verify_remote_health "$THOST" "$RPORT" "$TOKEN" "$LOCAL_RUNTIME_ID"; then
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
        if ! LOCAL_HEALTH="$(fetch_local_health_json "$LOCAL_PORT" "$TOKEN")"; then
          echo "ERROR: Local ara serve is not healthy at http://127.0.0.1:${LOCAL_PORT}/health. Start it first with start-ara.sh." >&2
          exit 1
        fi
        LOCAL_RUNTIME_ID="$(json_field "$LOCAL_HEALTH" runtimeId)"
        if [ -z "$LOCAL_RUNTIME_ID" ]; then
          echo "ERROR: Local /health at http://127.0.0.1:${LOCAL_PORT}/health did not return a runtimeId." >&2
          exit 1
        fi

        exec 9>"$RUN_DIR/omarchy-tunnel.lock"
        flock 9

        EXISTING_RPORT="$(read_manifest_tunnel_field "$RUN_DIR" remote_port)"
        EXISTING_HOST="$(read_manifest_tunnel_field "$RUN_DIR" host)"
        EXISTING_PID="$(read_manifest_tunnel_field "$RUN_DIR" pid)"
        EXISTING_TICKS="$(read_manifest_tunnel_field "$RUN_DIR" pid_start_ticks)"
        EXISTING_LSTART="$(read_manifest_tunnel_field "$RUN_DIR" pid_lstart)"
        EXISTING_CMD="$(read_manifest_tunnel_field "$RUN_DIR" pid_cmd)"
        if [ -n "$EXISTING_RPORT" ] && [ "${EXISTING_HOST:-$OMARCHY_HOST}" = "$OMARCHY_HOST" ] \
           && [ -n "$EXISTING_PID" ] \
           && local_pid_matches "$EXISTING_PID" "$EXISTING_TICKS" "$EXISTING_LSTART" "${EXISTING_CMD:-ssh}" \
           && verify_remote_health "$OMARCHY_HOST" "$EXISTING_RPORT" "$TOKEN" "$LOCAL_RUNTIME_ID"; then
          echo "Reusing active Omarchy reverse tunnel on ${OMARCHY_HOST} -> http://127.0.0.1:${EXISTING_RPORT}" >&2
          echo "http://127.0.0.1:${EXISTING_RPORT}"
          exit 0
        fi

        # Clean up any stale tunnel recorded for this run only.
        stop_tunnel_for_run "$RUN_DIR"

        REMOTE_PORT="${RPORT_ARG:-$LOCAL_PORT}"
        if ! [[ "$REMOTE_PORT" =~ ^[0-9]+$ ]]; then
          echo "ERROR: Invalid remote port '$REMOTE_PORT'" >&2
          exit 1
        fi

        # If remote port is already bound on Omarchy (e.g. another user/process), pick a free remote port.
        if [ -z "$RPORT_ARG" ]; then
          REMOTE_PORT="$(ssh_bash_s "$OMARCHY_HOST" "$REMOTE_PORT" <<'REMOTE_EOF'
set -euo pipefail
python3 - "$1" <<'PY'
import socket, sys
pref = int(sys.argv[1])
s = socket.socket()
try:
    in_use = s.connect_ex(("127.0.0.1", pref)) == 0
finally:
    s.close()
if not in_use:
    print(pref)
else:
    s2 = socket.socket()
    try:
        s2.bind(("127.0.0.1", 0))
        print(s2.getsockname()[1])
    finally:
        s2.close()
PY
REMOTE_EOF
)"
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
        PID_ID_JSON="$(capture_local_pid_identity "$PID")"
        PID_TICKS="$(json_field "$PID_ID_JSON" pid_start_ticks)"
        PID_LSTART="$(json_field "$PID_ID_JSON" pid_lstart)"
        PID_CMD="$(json_field "$PID_ID_JSON" pid_cmd)"

        update_manifest_tunnel "$RUN_DIR" set \
          "$OMARCHY_HOST" "$LOCAL_PORT" "$REMOTE_PORT" "$PID" "$UNIT_NAME" "$LOG" \
          "$PID_TICKS" "$PID_LSTART" "$PID_CMD" "$LOCAL_RUNTIME_ID"

        for _ in $(seq 1 30); do
          # Check tunnel process liveness FIRST before probing remote /health.
          if ! local_pid_matches "$PID" "$PID_TICKS" "$PID_LSTART" "${PID_CMD:-ssh}"; then
            echo "ERROR: Omarchy reverse SSH tunnel exited early; see $LOG" >&2
            tail -20 "$LOG" >&2 || true
            stop_tunnel_for_run "$RUN_DIR"
            exit 1
          fi
          if verify_remote_health "$OMARCHY_HOST" "$REMOTE_PORT" "$TOKEN" "$LOCAL_RUNTIME_ID"; then
            echo "http://127.0.0.1:${REMOTE_PORT}"
            exit 0
          fi
          sleep 0.5
        done

        echo "ERROR: Omarchy reverse SSH tunnel did not verify runtimeId=${LOCAL_RUNTIME_ID} on ${OMARCHY_HOST} at http://127.0.0.1:${REMOTE_PORT}/health; see $LOG" >&2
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

    python3 - "$MANIFEST" "$RUN_DIR" <<'PY'
import fcntl, json, os, shlex, signal, subprocess, sys, tempfile, time

manifest_path, run_dir = sys.argv[1:3]
ssh_opts = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=6"]

def ssh_run_script(host, script, args):
    remote_cmd = "bash -s -- " + " ".join(shlex.quote(str(a)) for a in args)
    return subprocess.run(
        ["ssh", *ssh_opts, host, remote_cmd],
        input=script.encode("utf-8"),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

def local_pid_matches(pid, exp_ticks, exp_lstart, exp_cmd):
    if not isinstance(pid, int) or pid <= 1:
        return False
    if not (exp_ticks or exp_lstart):
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    if exp_ticks:
        try:
            s = open(f"/proc/{pid}/stat", "r", encoding="utf-8", errors="replace").read()
            rp = s.rfind(")")
            fields = s[rp + 2:].split() if rp != -1 else []
            if len(fields) <= 19 or fields[19] != str(exp_ticks):
                return False
        except OSError:
            return False
    elif exp_lstart:
        res = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        if res.returncode != 0 or res.stdout.strip() != str(exp_lstart):
            return False
    if exp_cmd:
        res = subprocess.run(["ps", "-o", "args=", "-p", str(pid)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        live_cmd = res.stdout.strip()[:200] if res.returncode == 0 else ""
        if not live_cmd or (live_cmd != str(exp_cmd) and str(exp_cmd) not in live_cmd):
            return False
    return True

def stop_local_pid_verified(pid, exp_ticks, exp_lstart, exp_cmd):
    if not local_pid_matches(pid, exp_ticks, exp_lstart, exp_cmd):
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return
    for _ in range(15):
        if not local_pid_matches(pid, exp_ticks, exp_lstart, exp_cmd):
            return
        time.sleep(0.05)
    if local_pid_matches(pid, exp_ticks, exp_lstart, exp_cmd):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass

CLOSE_WIN_SCRIPT = r"""
set -euo pipefail
HSIG="$1"
ADDR="$2"
[ -n "$HSIG" ] && [ -n "$ADDR" ] || exit 0
HYPRLAND_INSTANCE_SIGNATURE="$HSIG" hyprctl dispatch closewindow "address:${ADDR}" >/dev/null 2>&1 || true
"""

STOP_CUA_DAEMON_SCRIPT = r"""
set -euo pipefail
SOCK="$1"
PIDF="$2"
if [ -n "$SOCK" ] && command -v cua-driver >/dev/null 2>&1; then
  cua-driver stop --socket "$SOCK" ${PIDF:+--pid-file "$PIDF"} >/dev/null 2>&1 || true
fi
[ -n "$SOCK" ] && case "$SOCK" in /tmp/ara-qa-*) rm -f -- "$SOCK" ;; esac
[ -n "$PIDF" ] && case "$PIDF" in /tmp/ara-qa-*) rm -f -- "$PIDF" ;; esac
"""

REMOVE_HEADLESS_OUTPUT_SCRIPT = r"""
set -euo pipefail
HSIG="$1"
OUT="$2"
[ -n "$HSIG" ] && [[ "$OUT" == HEADLESS-ARA-QA-* ]] || exit 0
HYPRLAND_INSTANCE_SIGNATURE="$HSIG" hyprctl output remove "$OUT" >/dev/null 2>&1 || true
"""

KILL_REMOTE_PID_SCRIPT = r"""
set -euo pipefail
PID="$1"
EXP_TICKS="$2"
EXP_LSTART="$3"
EXP_CMD="$4"
[[ "$PID" =~ ^[0-9]+$ ]] && [ "$PID" -gt 1 ] || exit 0
[ -n "$EXP_TICKS" ] || [ -n "$EXP_LSTART" ] || exit 0
kill -0 "$PID" 2>/dev/null || exit 0
if [ -n "$EXP_TICKS" ]; then
  [ -r "/proc/$PID/stat" ] || exit 0
  LIVE_TICKS="$(python3 - "/proc/$PID/stat" <<'STAT_PY'
import sys
s = open(sys.argv[1], "r", encoding="utf-8", errors="replace").read()
rp = s.rfind(")")
if rp != -1:
    f = s[rp + 2:].split()
    if len(f) > 19:
        print(f[19])
STAT_PY
)"
  [ "$LIVE_TICKS" = "$EXP_TICKS" ] || exit 0
elif [ -n "$EXP_LSTART" ]; then
  LIVE_LSTART="$(ps -o lstart= -p "$PID" 2>/dev/null | sed 's/^ *//;s/ *$//' || true)"
  [ "$LIVE_LSTART" = "$EXP_LSTART" ] || exit 0
fi
if [ -n "$EXP_CMD" ]; then
  LIVE_CMD="$(ps -o args= -p "$PID" 2>/dev/null | head -c 200 || true)"
  [[ "$LIVE_CMD" == *ghostty* || "$LIVE_CMD" == *cua* || "$LIVE_CMD" == "$EXP_CMD" ]] || exit 0
fi
kill -TERM "$PID" 2>/dev/null || true
"""

KILL_REMOTE_SESSION_SCRIPT = r"""
set -euo pipefail
SOCK="$1"
SESS="$2"
[ -n "$SOCK" ] && [ -n "$SESS" ] && tmux -L "$SOCK" kill-session -t "$SESS" 2>/dev/null || true
"""

KILL_REMOTE_SOCKET_SCRIPT = r"""
set -euo pipefail
SOCK="$1"
[ -n "$SOCK" ] && tmux -L "$SOCK" kill-server 2>/dev/null || true
"""

RM_REMOTE_TMP_SCRIPT = r"""
set -euo pipefail
P="$1"
case "$P" in
  /tmp/ara-qa-*)
    case "$P" in
      *..*) exit 0 ;;
    esac
    rm -rf -- "$P"
    ;;
esac
"""

lock_path = os.path.join(run_dir, ".omarchy-manifest.lock")
with open(lock_path, "w", encoding="utf-8") as lf:
    fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
    try:
        with open(manifest_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        sys.exit(0)

    # 1. Stop owned attached-client PTY daemons (prefer systemd unit, verify PID identity).
    for entry in data.get("attach_daemons") or []:
        unit = entry.get("unit")
        pid = entry.get("pid")
        ctl = entry.get("ctl_sock")
        if unit:
            subprocess.run(["systemctl", "--user", "stop", unit], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        stop_local_pid_verified(
            pid,
            entry.get("pid_start_ticks"),
            entry.get("pid_lstart"),
            entry.get("pid_cmd") or "_attach-daemon",
        )
        if ctl and os.path.exists(ctl):
            try:
                os.unlink(ctl)
            except OSError:
                pass
    data["attach_daemons"] = []

    # 2. Close owned Cua / Ghostty QA windows, ephemeral cua-driver daemons, and HEADLESS-ARA-QA-* outputs.
    for win in data.get("cua_windows") or []:
        host = win.get("host") or data.get("host")
        addr = win.get("address")
        hsig = win.get("hypr_sig")
        pid = win.get("pid")
        sock = win.get("tmux_socket")
        cua_sock = win.get("cua_sock")
        cua_pid_file = win.get("cua_pid_file")
        cua_pid = win.get("cua_pid")
        headless_output = win.get("headless_output")
        if host and addr and hsig:
            ssh_run_script(host, CLOSE_WIN_SCRIPT, [hsig, addr])
        if host and isinstance(pid, int) and pid > 1:
            ssh_run_script(
                host,
                KILL_REMOTE_PID_SCRIPT,
                [str(pid), str(win.get("pid_start_ticks") or ""), str(win.get("pid_lstart") or ""), str(win.get("pid_cmd") or "")],
            )
        if host and sock:
            ssh_run_script(host, KILL_REMOTE_SOCKET_SCRIPT, [sock])
        if host and cua_sock:
            ssh_run_script(host, STOP_CUA_DAEMON_SCRIPT, [str(cua_sock), str(cua_pid_file or "")])
        if host and isinstance(cua_pid, int) and cua_pid > 1:
            ssh_run_script(
                host,
                KILL_REMOTE_PID_SCRIPT,
                [str(cua_pid), str(win.get("cua_pid_start_ticks") or ""), str(win.get("cua_pid_lstart") or ""), str(win.get("cua_pid_cmd") or "cua-driver")],
            )
        if host and hsig and headless_output:
            ssh_run_script(host, REMOVE_HEADLESS_OUTPUT_SCRIPT, [hsig, str(headless_output)])
    data["cua_windows"] = []

    # 3. Terminate owned individual tmux sessions by exact session_id (safe even on shared sockets).
    for entry in data.get("local_sessions") or []:
        sock = entry.get("socket")
        sess = entry.get("session_id") or entry.get("session")
        if sock and sess:
            subprocess.run(["tmux", "-L", str(sock), "kill-session", "-t", str(sess)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    data["local_sessions"] = []

    for entry in data.get("remote_sessions") or []:
        host = entry.get("host") or data.get("host")
        sock = entry.get("socket")
        sess = entry.get("session_id") or entry.get("session")
        if host and sock and sess:
            ssh_run_script(host, KILL_REMOTE_SESSION_SCRIPT, [sock, sess])
    data["remote_sessions"] = []

    # 4. Kill exclusively-created run-owned local private tmux sockets.
    for sock in data.get("local_sockets") or []:
        if sock:
            subprocess.run(["tmux", "-L", str(sock), "kill-server"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    data["local_sockets"] = []

    # 5. Kill exclusively-created run-owned remote private tmux sockets.
    for entry in data.get("remote_sockets") or []:
        host = entry.get("host") or data.get("host")
        sock = entry.get("socket")
        if host and sock:
            ssh_run_script(host, KILL_REMOTE_SOCKET_SCRIPT, [sock])
    data["remote_sockets"] = []

    # 6. Remove run-owned remote temp dirs (strictly under /tmp/ara-qa-*).
    for entry in data.get("remote_temp_dirs") or []:
        host = entry.get("host") or data.get("host")
        path = str(entry.get("path") or "")
        if host and path.startswith("/tmp/ara-qa-") and ".." not in path:
            ssh_run_script(host, RM_REMOTE_TMP_SCRIPT, [path])
    data["remote_temp_dirs"] = []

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

    stop_tunnel_for_run "$RUN_DIR"
    ;;

  *)
    echo "usage: omarchy-host.sh [--host <host>] check [--json] | tunnel start|status|stop <run-dir> [local-port] [remote-port] | cleanup <run-dir>" >&2
    exit 2
    ;;
esac
