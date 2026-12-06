#!/usr/bin/env bash
# Tier A1 driver: Omarchy Cua Driver + Ghostty on Hyprland (strictly isolated background seat).
#
# Usage:
#   omarchy-cua.sh [--host <ssh-host>] check [--strict]
#   omarchy-cua.sh [--host <ssh-host>] start <run-dir> <name> [--mode bare|tmux] [--url <url>] [--token <tok>] [--chat] [--cols <c>] [--rows <r>]
#   omarchy-cua.sh [--host <ssh-host>] keys  <run-dir> <name> <key-or-hotkey...>
#   omarchy-cua.sh [--host <ssh-host>] type  <run-dir> <name> <text>
#   omarchy-cua.sh [--host <ssh-host>] shot  <run-dir> <name> <label>
#   omarchy-cua.sh [--host <ssh-host>] stop  <run-dir> [name]
#
# Env:
#   ARA_QA_OMARCHY_HOST          SSH host for Omarchy (default: 100.81.54.68)
#   ARA_QA_OMARCHY_ARA_DIR       Remote Ara checkout path (default: $HOME/Code/ara)
#   ARA_QA_CUA_SEAT              Optional isolated Cua background seat name
#   ARA_QA_CUA_WAYLAND_DISPLAY   Optional dedicated headless Wayland display socket name
#   ARA_QA_CUA_HYPR_SIG          Optional dedicated headless Hyprland instance signature
#
# Safety & Fallback Contract:
#   - NEVER hijacks the user's foreground Hyprland window, workspace, or active input focus.
#   - Requires BOTH `cua` CLI AND a verified isolated background seat with a dedicated
#     isolated display / capture path on Omarchy (NO raw substring matching, NO fallback
#     to the user's primary live Wayland display).
#   - If `cua` or background seat isolation is unavailable, exits cleanly with structured JSON:
#       {"tier":"a1","status":"unavailable","reason":"..."}
#     so callers log an explicit Tier A1 coverage gap and proceed with Tier A2 / Tier B.
#   - Launches at most ONE uniquely titled QA Ghostty window (`--title="ara-qa-<slug>-<name>"`),
#     requires a resolved non-empty Hyprland window address (cleaning up and failing if not),
#     records its window address, seat, display, PID + start time + cmd signature, and nested
#     tmux socket in <run-dir>/omarchy-manifest.json, and `stop` closes ONLY that owned window.
set -euo pipefail

OMARCHY_HOST="${ARA_QA_OMARCHY_HOST:-100.81.54.68}"
OMARCHY_ARA_DIR="${ARA_QA_OMARCHY_ARA_DIR:-\$HOME/Code/ara}"
CUA_SEAT="${ARA_QA_CUA_SEAT:-}"
CUA_WAYLAND_DISPLAY="${ARA_QA_CUA_WAYLAND_DISPLAY:-}"
CUA_HYPR_SIG="${ARA_QA_CUA_HYPR_SIG:-}"
SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=8)

while [ $# -gt 0 ]; do
  case "$1" in
    --host)
      OMARCHY_HOST="${2:?missing value for --host}"
      shift 2
      ;;
    -h|--help)
      sed -n '2,29p' "$0" | sed 's/^# \{0,1\}//'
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

preflight_json() {
  local raw=""
  if ! raw="$(ssh_bash_s "$OMARCHY_HOST" "$CUA_SEAT" "$CUA_WAYLAND_DISPLAY" "$CUA_HYPR_SIG" <<'REMOTE_EOF' 2>&1
set -euo pipefail
REQ_SEAT="${1:-}"
REQ_WD="${2:-}"
REQ_HSIG="${3:-}"

python3 - "$REQ_SEAT" "$REQ_WD" "$REQ_HSIG" <<'PY'
import glob, json, os, shutil, socket, subprocess, sys

req_seat, req_wd, req_hsig = sys.argv[1:4]
uid = os.getuid()
runtime_dir = f"/run/user/{uid}"

def run_out(cmd, env=None):
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=6, env=env)
        return res.returncode, res.stdout.strip(), res.stderr.strip()
    except Exception as exc:
        return 127, "", str(exc)

cua_bin = shutil.which("cua")
ghostty_bin = shutil.which("ghostty")
hyprctl_bin = shutil.which("hyprctl")
grim_bin = shutil.which("grim")

ghostty_ver = "missing"
if ghostty_bin:
    rc, out, _ = run_out([ghostty_bin, "--version"])
    if rc == 0 and out:
        ghostty_ver = out.splitlines()[0].strip()

wayland_sockets = sorted(
    os.path.basename(p)
    for p in glob.glob(os.path.join(runtime_dir, "wayland-*"))
    if not p.endswith(".lock")
)
hypr_sigs = sorted(
    os.path.basename(p)
    for p in glob.glob(os.path.join(runtime_dir, "hypr", "*"))
    if os.path.isdir(p)
)

# Inspect each Hyprland instance to identify headless-only compositors vs live user sessions.
hypr_instances = {}
if hyprctl_bin:
    for sig in hypr_sigs:
        env = dict(os.environ, HYPRLAND_INSTANCE_SIGNATURE=sig)
        rc, out, _ = run_out([hyprctl_bin, "monitors", "-j"], env=env)
        monitors = []
        if rc == 0 and out:
            try:
                monitors = json.loads(out)
            except Exception:
                monitors = []
        names = [str(m.get("name") or "") for m in monitors if isinstance(m, dict)]
        headless_only = bool(names) and all(n.upper().startswith("HEADLESS") or n.upper().startswith("VIRTUAL") for n in names)
        hypr_instances[sig] = {"monitors": names, "headless_only": headless_only}

cua_status_data = None
cua_seats_data = None
cua_supports_launch = False
cua_supports_capture = False

if cua_bin:
    for cmd in ([cua_bin, "status", "--json"],):
        rc, out, _ = run_out(cmd)
        if rc == 0 and out:
            try:
                cua_status_data = json.loads(out)
            except Exception:
                cua_status_data = None
    for cmd in ([cua_bin, "seat", "list", "--json"],):
        rc, out, _ = run_out(cmd)
        if rc == 0 and out:
            try:
                cua_seats_data = json.loads(out)
            except Exception:
                cua_seats_data = None
    rc_l, _, _ = run_out([cua_bin, "launch", "--help"])
    cua_supports_launch = rc_l == 0
    rc_c, _, _ = run_out([cua_bin, "capture", "--help"])
    cua_supports_capture = rc_c == 0

def extract_seat_dicts(obj):
    out = []
    if isinstance(obj, list):
        for item in obj:
            if isinstance(item, dict):
                out.append(item)
    elif isinstance(obj, dict):
        for key in ("seats", "isolated_seats"):
            val = obj.get(key)
            if isinstance(val, list):
                for item in val:
                    if isinstance(item, dict):
                        out.append(item)
        if isinstance(obj.get("seat"), dict):
            out.append(obj["seat"])
        if any(k in obj for k in ("name", "id", "seat_name")) and any(
            k in obj for k in ("isolated", "headless", "background", "mode", "type")
        ):
            out.append(obj)
    return out

ISOLATED_MODES = {"isolated", "background", "headless", "virtual"}
READY_STATES = {"ready", "active", "running", "available", "ok", "online"}

def seat_is_strictly_isolated(seat):
    name = str(seat.get("name") or seat.get("id") or seat.get("seat_name") or "").strip()
    if not name:
        return None
    if req_seat and name != req_seat:
        return None
    for flag in ("active", "enabled", "ready"):
        if flag in seat and seat[flag] is False:
            return None
    state = seat.get("state") if "state" in seat else seat.get("status")
    if isinstance(state, str) and state.strip().lower() not in READY_STATES:
        return None
    explicit_iso = (
        seat.get("isolated") is True
        or seat.get("headless") is True
        or seat.get("background") is True
        or str(seat.get("mode") or "").strip().lower() in ISOLATED_MODES
        or str(seat.get("type") or "").strip().lower() in ISOLATED_MODES
    )
    if not explicit_iso:
        return None
    wd = str(seat.get("wayland_display") or seat.get("display") or req_wd or "").strip()
    hsig = str(seat.get("hyprland_instance_signature") or seat.get("hypr_sig") or req_hsig or "").strip()
    capture_iso = bool(seat.get("capture_isolated") is True or seat.get("supports_window_capture") is True or cua_supports_capture)
    return {
        "name": name,
        "wayland_display": wd,
        "hypr_sig": hsig,
        "capture_isolated": capture_iso,
    }

verified_seat = None
if cua_bin:
    candidates = extract_seat_dicts(cua_seats_data) + extract_seat_dicts(cua_status_data)
    for cand in candidates:
        res = seat_is_strictly_isolated(cand)
        if not res:
            continue
        wd = res["wayland_display"]
        hsig = res["hypr_sig"]
        wd_exists = bool(wd) and wd in wayland_sockets
        hsig_exists = bool(hsig) and hsig in hypr_instances
        hsig_headless = bool(hsig_exists and hypr_instances[hsig].get("headless_only"))

        # Determine verified isolated launch & capture paths.
        # NEVER allow launching on or capturing from a non-headless primary foreground session.
        launch_method = None
        capture_method = None
        if wd_exists and hsig_exists and hsig_headless:
            launch_method = "cua-launch" if cua_supports_launch else "headless-display"
            capture_method = "cua-capture" if res["capture_isolated"] else ("headless-grim" if grim_bin else None)
        elif cua_supports_launch and res["capture_isolated"] and wd_exists and hsig_exists:
            # Dedicated cua seat with distinct isolated compositor & cua-managed window capture
            primary_wd = wayland_sockets[0] if wayland_sockets else ""
            if len(wayland_sockets) > 1 and wd != primary_wd:
                launch_method = "cua-launch"
                capture_method = "cua-capture"

        if launch_method and capture_method:
            verified_seat = {
                "seat": res["name"],
                "wayland_display": wd,
                "hypr_sig": hsig,
                "launch_method": launch_method,
                "capture_method": capture_method,
            }
            break

payload = {
    "hostname": socket.gethostname(),
    "cua": cua_bin or "missing",
    "ghostty": ghostty_bin or "missing",
    "ghostty_ver": ghostty_ver,
    "hyprctl": hyprctl_bin or "missing",
    "grim": grim_bin or "missing",
    "wayland_sockets": wayland_sockets,
    "hypr_sigs": hypr_sigs,
    "verified_seat": verified_seat,
}
print(json.dumps(payload))
PY
REMOTE_EOF
)"; then
    python3 - "$OMARCHY_HOST" "$raw" <<'PY'
import json, sys
print(json.dumps({
    "tier": "a1",
    "status": "unavailable",
    "host": sys.argv[1],
    "reason": f"Omarchy host unreachable over SSH: {sys.argv[2].strip()}",
    "checks": {"ssh": False},
}, indent=2))
PY
    return 0
  fi

  python3 - "$OMARCHY_HOST" "$raw" <<'PY'
import json, sys

host, raw = sys.argv[1:3]
try:
    meta = json.loads(raw)
except Exception as exc:
    print(json.dumps({
        "tier": "a1",
        "status": "unavailable",
        "host": host,
        "reason": f"Failed to parse Omarchy preflight output: {exc}",
        "checks": {"ssh": True},
    }, indent=2))
    sys.exit(0)

cua_ok = meta.get("cua", "missing") != "missing"
ghostty_ok = meta.get("ghostty", "missing") != "missing"
hypr_ok = meta.get("hyprctl", "missing") != "missing" and bool(meta.get("hypr_sigs"))
wayland_ok = bool(meta.get("wayland_sockets"))
verified = meta.get("verified_seat")
isolated_seat_ok = isinstance(verified, dict) and bool(verified.get("seat")) and bool(verified.get("wayland_display")) and bool(verified.get("hypr_sig")) and bool(verified.get("capture_method"))

reasons = []
if not cua_ok:
    reasons.append("cua CLI not installed on Omarchy host")
if not ghostty_ok:
    reasons.append("ghostty binary not found on Omarchy host")
if not hypr_ok or not wayland_ok:
    reasons.append("Wayland/Hyprland session not reachable")
if not isolated_seat_ok:
    reasons.append("verified isolated Cua seat + dedicated headless compositor display/capture not detected (refusing to hijack user foreground session)")

available = cua_ok and ghostty_ok and hypr_ok and wayland_ok and isolated_seat_ok
payload = {
    "tier": "a1",
    "status": "available" if available else "unavailable",
    "host": host,
    "hostname": meta.get("hostname", "unknown"),
    "ghostty": meta.get("ghostty_ver", "missing"),
    "reason": "" if available else "; ".join(reasons),
    "isolated_seat": verified.get("seat") if isolated_seat_ok else None,
    "isolated_wayland_display": verified.get("wayland_display") if isolated_seat_ok else None,
    "isolated_hypr_sig": verified.get("hypr_sig") if isolated_seat_ok else None,
    "launch_method": verified.get("launch_method") if isolated_seat_ok else None,
    "capture_method": verified.get("capture_method") if isolated_seat_ok else None,
    "checks": {
        "ssh": True,
        "cua_cli": cua_ok,
        "ghostty": ghostty_ok,
        "hyprland": hypr_ok,
        "wayland": wayland_ok,
        "isolated_background_seat": isolated_seat_ok,
    },
}
print(json.dumps(payload, indent=2))
PY
}

json_field() {
  python3 - "$1" "$2" <<'PY'
import json, sys
d = json.loads(sys.argv[1])
val = d.get(sys.argv[2])
if val is not None:
    print(val)
PY
}

is_status_available() {
  python3 - "$1" <<'PY'
import json, sys
d = json.loads(sys.argv[1])
sys.exit(0 if d.get("status") == "available" else 1)
PY
}

update_manifest_cua_window() {
  local run_dir="$1" action="$2" name="$3"
  shift 3
  python3 - "$run_dir/omarchy-manifest.json" "$run_dir" "$action" "$name" "$@" <<'PY'
import fcntl, json, os, sys, tempfile

mpath, run_dir, action, name = sys.argv[1:5]
rest = sys.argv[5:]

lock_path = os.path.join(run_dir, ".omarchy-manifest.lock")
with open(lock_path, "w", encoding="utf-8") as lf:
    fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
    data = {}
    if os.path.isfile(mpath):
        try:
            with open(mpath, "r", encoding="utf-8") as f:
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

    data["cua_windows"] = [w for w in data["cua_windows"] if w.get("name") != name]
    if action == "add":
        (
            host, title, addr, pid, pid_start_ticks, pid_lstart, pid_cmd,
            sock, seat, wd, hsig, capture_method, rtmp,
        ) = (rest + [""] * 13)[:13]
        data["cua_windows"].append({
            "name": name,
            "host": host,
            "title": title,
            "address": addr or None,
            "pid": int(pid) if pid.isdigit() else None,
            "pid_start_ticks": pid_start_ticks or None,
            "pid_lstart": pid_lstart or None,
            "pid_cmd": pid_cmd or None,
            "tmux_socket": sock or None,
            "seat": seat or None,
            "wayland_display": wd or None,
            "hypr_sig": hsig or None,
            "capture_method": capture_method or None,
            "remote_temp_dir": rtmp or None,
        })
        if rtmp:
            entry = {"host": host, "path": rtmp}
            if entry not in data["remote_temp_dirs"]:
                data["remote_temp_dirs"].append(entry)

    fd, tmp = tempfile.mkstemp(prefix=".omarchy-manifest.", dir=run_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp, mpath)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
PY
}

read_window_field() {
  local run_dir="$1" name="$2" field="$3"
  python3 - "$run_dir/omarchy-manifest.json" "$name" "$field" <<'PY'
import json, os, sys
p, name, field = sys.argv[1:4]
if os.path.isfile(p):
    for w in json.load(open(p, "r", encoding="utf-8")).get("cua_windows") or []:
        if w.get("name") == name:
            val = w.get(field)
            if val is not None:
                print(val)
            break
PY
}

case "$CMD" in
  check)
    STRICT=0
    for arg in "$@"; do
      case "$arg" in
        --strict) STRICT=1 ;;
        *) echo "Unknown flag: $arg" >&2; exit 2 ;;
      esac
    done
    OUT="$(preflight_json)"
    printf '%s\n' "$OUT"
    if [ "$STRICT" -eq 1 ] && ! is_status_available "$OUT"; then
      exit 3
    fi
    exit 0
    ;;

  start)
    RUN_DIR="${1:?usage: omarchy-cua.sh start <run-dir> <name> [--mode bare|tmux] [--url <url>] [--token <tok>] [--chat]}"
    NAME="${2:?missing session name}"
    shift 2
    MODE="bare"
    URL=""
    TOKEN="${ARA_QA_TOKEN:-}"
    CHAT_MODE="0"
    while [ $# -gt 0 ]; do
      case "$1" in
        --mode) MODE="${2:?missing mode}"; shift 2 ;;
        --url) URL="${2:?missing url}"; shift 2 ;;
        --token) TOKEN="${2:?missing token}"; shift 2 ;;
        --chat) CHAT_MODE="1"; shift ;;
        --cols|--rows) shift 2 ;; # accepted for CLI parity; Ghostty uses window geometry
        *) echo "Unknown flag: $1" >&2; exit 2 ;;
      esac
    done

    OUT="$(preflight_json)"
    if ! is_status_available "$OUT"; then
      printf '%s\n' "$OUT"
      exit 0
    fi

    VERIFIED_SEAT="$(json_field "$OUT" isolated_seat)"
    VERIFIED_WD="$(json_field "$OUT" isolated_wayland_display)"
    VERIFIED_HSIG="$(json_field "$OUT" isolated_hypr_sig)"
    LAUNCH_METHOD="$(json_field "$OUT" launch_method)"
    CAPTURE_METHOD="$(json_field "$OUT" capture_method)"

    if [ -z "$VERIFIED_SEAT" ] || [ -z "$VERIFIED_WD" ] || [ -z "$VERIFIED_HSIG" ] || [ -z "$CAPTURE_METHOD" ]; then
      echo "ERROR: Preflight reported available without complete isolated seat/display metadata." >&2
      exit 1
    fi

    mkdir -p "$RUN_DIR/evidence" "$RUN_DIR/cua"
    RUN_DIR="$(cd "$RUN_DIR" && pwd)"
    RUN_SLUG="$(basename "$RUN_DIR" | tr -cs 'A-Za-z0-9._-' '-' | sed 's/^-//;s/-$//' | cut -c1-24)"
    TITLE="ara-qa-${RUN_SLUG}-${NAME}"
    TMUX_SOCK=""
    if [ "$MODE" = "tmux" ]; then
      TMUX_SOCK="ara-qa-cua-${RUN_SLUG}-${NAME}"
    fi
    REMOTE_TMP="/tmp/ara-qa-cua-${RUN_SLUG}-${NAME}-$$"

    # Pass token via stdin JSON so it never appears in SSH remote argv / ps output.
    # Remote runner script is written with 0700 perms and avoids all nested shell quoting.
    LAUNCH_META="$(ssh_bash_s_with_secret "$OMARCHY_HOST" "$TOKEN" \
      "$VERIFIED_SEAT" "$VERIFIED_WD" "$VERIFIED_HSIG" "$LAUNCH_METHOD" \
      "$TITLE" "$MODE" "$URL" "$OMARCHY_ARA_DIR" "$TMUX_SOCK" "$REMOTE_TMP" "$NAME" "$CHAT_MODE" <<'REMOTE_EOF'
set -euo pipefail
TOKEN_VAL="${ARA_REMOTE_SECRET:-}"
unset ARA_REMOTE_SECRET

SEAT="$1"
WD="$2"
HSIG="$3"
LAUNCH_METHOD="$4"
TITLE="$5"
MODE="$6"
URL="$7"
ARA_DIR_ARG="$8"
TMUX_SOCK="$9"
REMOTE_TMP="${10}"
NAME="${11}"
CHAT_MODE="${12}"

case "$ARA_DIR_ARG" in
  '$HOME'/*) ARA_DIR="$HOME/${ARA_DIR_ARG#\$HOME/}" ;;
  '~'/*)     ARA_DIR="$HOME/${ARA_DIR_ARG#\~/}" ;;
  '$HOME'|'~') ARA_DIR="$HOME" ;;
  *)         ARA_DIR="$ARA_DIR_ARG" ;;
esac

mkdir -p -m 0700 "$REMOTE_TMP"
ENV_FILE="$REMOTE_TMP/env.sh"
RUNNER="$REMOTE_TMP/run.sh"
umask 077
{
  printf 'export TERM=%q\n' "xterm-256color"
  if [ -n "$TOKEN_VAL" ]; then
    printf 'export ARA_TUI_TOKEN=%q\n' "$TOKEN_VAL"
  fi
} > "$ENV_FILE"

{
  printf '#!/usr/bin/env bash\n'
  printf 'set -euo pipefail\n'
  printf 'source %q\n' "$ENV_FILE"
  if [ "$MODE" = "tmux" ]; then
    printf 'exec tmux -L %q -f "$HOME/.config/tmux/tmux.conf" new-session -s %q %q %q %q %q' \
      "$TMUX_SOCK" "qa-${NAME}" "$ARA_DIR/.venv/bin/ara" "tui" "--url" "${URL}/ag-ui"
    if [ "$CHAT_MODE" = "1" ]; then
      printf ' %q' "--chat"
    fi
    printf '\n'
  else
    printf 'exec %q tui --url %q' "$ARA_DIR/.venv/bin/ara" "${URL}/ag-ui"
    if [ "$CHAT_MODE" = "1" ]; then
      printf ' %q' "--chat"
    fi
    printf '\n'
  fi
} > "$RUNNER"
chmod 0700 "$RUNNER"

export HYPRLAND_INSTANCE_SIGNATURE="$HSIG"
export WAYLAND_DISPLAY="$WD"
export CUA_SEAT="$SEAT"

if [ "$LAUNCH_METHOD" = "cua-launch" ]; then
  nohup cua launch --seat "$SEAT" -- ghostty --title="$TITLE" -e /usr/bin/env bash "$RUNNER" >/dev/null 2>&1 </dev/null &
else
  nohup ghostty --title="$TITLE" -e /usr/bin/env bash "$RUNNER" >/dev/null 2>&1 </dev/null &
fi
GPID=$!

# Record PID identity immediately (start ticks from /proc/<pid>/stat field 22 + lstart + cmdline)
PID_TICKS=""
PID_LSTART=""
PID_CMD=""
if [ -r "/proc/$GPID/stat" ]; then
  PID_TICKS="$(python3 - "/proc/$GPID/stat" <<'PY'
import sys
try:
    s = open(sys.argv[1], "r", encoding="utf-8", errors="replace").read()
    rp = s.rfind(")")
    if rp != -1:
        fields = s[rp + 2:].split()
        if len(fields) > 19:
            print(fields[19])
except Exception:
    pass
PY
)"
fi
PID_LSTART="$(ps -o lstart= -p "$GPID" 2>/dev/null | sed 's/^ *//;s/ *$//' || true)"
PID_CMD="$(ps -o args= -p "$GPID" 2>/dev/null | head -c 200 || true)"

ADDR=""
for _ in $(seq 1 30); do
  ADDR="$(hyprctl clients -j 2>/dev/null | python3 - "$TITLE" <<'PY'
import json, sys
title = sys.argv[1]
try:
    cs = json.load(sys.stdin)
except Exception:
    cs = []
for c in cs:
    if isinstance(c, dict) and c.get("title") == title and c.get("address"):
        print(c["address"])
        break
PY
)"
  [ -n "$ADDR" ] && break
  sleep 0.2
done

if [ -z "$ADDR" ]; then
  # Clean up failed launch strictly by verified PID identity before failing.
  if [ -n "$PID_TICKS" ] && [ -r "/proc/$GPID/stat" ]; then
    LIVE_TICKS="$(python3 - "/proc/$GPID/stat" <<'PY'
import sys
try:
    s = open(sys.argv[1], "r", encoding="utf-8", errors="replace").read()
    rp = s.rfind(")")
    if rp != -1:
        fields = s[rp + 2:].split()
        if len(fields) > 19:
            print(fields[19])
except Exception:
    pass
PY
)"
    if [ "$LIVE_TICKS" = "$PID_TICKS" ]; then
      kill -TERM "$GPID" 2>/dev/null || true
    fi
  fi
  if [ -n "$TMUX_SOCK" ]; then
    tmux -L "$TMUX_SOCK" kill-server 2>/dev/null || true
  fi
  rm -rf -- "$REMOTE_TMP"
  echo "ERROR: Ghostty QA window '$TITLE' failed to resolve a Hyprland window address on isolated display $WD" >&2
  exit 1
fi

python3 - "$GPID" "$ADDR" "$PID_TICKS" "$PID_LSTART" "$PID_CMD" <<'PY'
import json, sys
gpid, addr, ticks, lstart, cmd = sys.argv[1:6]
print(json.dumps({
    "pid": int(gpid) if gpid.isdigit() else None,
    "address": addr,
    "pid_start_ticks": ticks,
    "pid_lstart": lstart,
    "pid_cmd": cmd,
}))
PY
REMOTE_EOF
)"

    GPID="$(json_field "$LAUNCH_META" pid)"
    ADDR="$(json_field "$LAUNCH_META" address)"
    PID_TICKS="$(json_field "$LAUNCH_META" pid_start_ticks)"
    PID_LSTART="$(json_field "$LAUNCH_META" pid_lstart)"
    PID_CMD="$(json_field "$LAUNCH_META" pid_cmd)"

    if [ -z "$ADDR" ]; then
      echo "ERROR: Remote start returned empty window address for '$TITLE'" >&2
      exit 1
    fi

    update_manifest_cua_window "$RUN_DIR" add "$NAME" \
      "$OMARCHY_HOST" "$TITLE" "$ADDR" "$GPID" "$PID_TICKS" "$PID_LSTART" "$PID_CMD" \
      "$TMUX_SOCK" "$VERIFIED_SEAT" "$VERIFIED_WD" "$VERIFIED_HSIG" "$CAPTURE_METHOD" "$REMOTE_TMP"

    python3 - "$OMARCHY_HOST" "$NAME" "$MODE" "$TITLE" "$ADDR" "$GPID" "$TMUX_SOCK" "$VERIFIED_SEAT" "$VERIFIED_WD" "$CAPTURE_METHOD" <<'PY'
import json, sys
host, name, mode, title, addr, pid, sock, seat, wd, cap = sys.argv[1:11]
print(json.dumps({
    "tier": "a1",
    "status": "started",
    "host": host,
    "name": name,
    "mode": mode,
    "title": title,
    "address": addr,
    "pid": int(pid) if pid.isdigit() else None,
    "tmux_socket": sock or None,
    "seat": seat,
    "wayland_display": wd,
    "capture_method": cap,
}, indent=2))
PY
    ;;

  keys|type)
    RUN_DIR="${1:?usage: omarchy-cua.sh $CMD <run-dir> <name> <args...>}"
    NAME="${2:?missing session name}"
    shift 2
    OUT="$(preflight_json)"
    if ! is_status_available "$OUT"; then
      printf '%s\n' "$OUT"
      exit 0
    fi
    RUN_DIR="$(cd "$RUN_DIR" && pwd)"
    TITLE="$(read_window_field "$RUN_DIR" "$NAME" title)"
    SEAT="$(read_window_field "$RUN_DIR" "$NAME" seat)"
    [ -z "$SEAT" ] && SEAT="$(json_field "$OUT" isolated_seat)"
    if [ -z "$TITLE" ] || [ -z "$SEAT" ]; then
      echo "ERROR: No owned isolated Cua QA window/seat recorded for '$NAME' in $RUN_DIR/omarchy-manifest.json" >&2
      exit 1
    fi
    if [ "$CMD" = "type" ]; then
      TEXT="${1:?missing text}"
      ssh_bash_s "$OMARCHY_HOST" "$SEAT" "$TITLE" "$TEXT" <<'REMOTE_EOF'
set -euo pipefail
cua do type --seat "$1" --window "$2" "$3"
REMOTE_EOF
    else
      ssh_bash_s "$OMARCHY_HOST" "$SEAT" "$TITLE" "$@" <<'REMOTE_EOF'
set -euo pipefail
SEAT="$1"
TITLE="$2"
shift 2
for k in "$@"; do
  if [[ "$k" == *"+"* ]]; then
    cua do hotkey --seat "$SEAT" --window "$TITLE" "$k"
  else
    cua do key --seat "$SEAT" --window "$TITLE" "$k"
  fi
done
REMOTE_EOF
    fi
    ;;

  shot)
    RUN_DIR="${1:?usage: omarchy-cua.sh shot <run-dir> <name> <label>}"
    NAME="${2:?missing session name}"
    LABEL="${3:?missing label}"
    OUT="$(preflight_json)"
    if ! is_status_available "$OUT"; then
      printf '%s\n' "$OUT"
      exit 0
    fi
    RUN_DIR="$(cd "$RUN_DIR" && pwd)"
    mkdir -p "$RUN_DIR/evidence"
    DEST="$RUN_DIR/evidence/${NAME}-${LABEL}.png"
    TMP_DEST="${DEST}.tmp.$$"

    WIN_ADDR="$(read_window_field "$RUN_DIR" "$NAME" address)"
    WIN_TITLE="$(read_window_field "$RUN_DIR" "$NAME" title)"
    WIN_SEAT="$(read_window_field "$RUN_DIR" "$NAME" seat)"
    WIN_WD="$(read_window_field "$RUN_DIR" "$NAME" wayland_display)"
    WIN_HSIG="$(read_window_field "$RUN_DIR" "$NAME" hypr_sig)"
    WIN_CAP="$(read_window_field "$RUN_DIR" "$NAME" capture_method)"

    if [ -z "$WIN_ADDR" ] || [ -z "$WIN_SEAT" ] || [ -z "$WIN_WD" ] || [ -z "$WIN_HSIG" ]; then
      echo "ERROR: Incomplete owned Cua QA window metadata for '$NAME'" >&2
      exit 1
    fi

    if ! ssh_bash_s "$OMARCHY_HOST" "$WIN_CAP" "$WIN_SEAT" "$WIN_TITLE" "$WIN_ADDR" "$WIN_WD" "$WIN_HSIG" <<'REMOTE_EOF' > "$TMP_DEST"
set -euo pipefail
CAP_METHOD="$1"
SEAT="$2"
TITLE="$3"
ADDR="$4"
WD="$5"
HSIG="$6"

export HYPRLAND_INSTANCE_SIGNATURE="$HSIG"
export WAYLAND_DISPLAY="$WD"

if [ "$CAP_METHOD" = "cua-capture" ]; then
  exec cua capture --seat "$SEAT" --window "$TITLE" --stdout
fi

if [ "$CAP_METHOD" != "headless-grim" ]; then
  echo "ERROR: Refusing non-isolated screenshot capture (method='$CAP_METHOD')." >&2
  exit 1
fi

# Verify compositor has ONLY headless/virtual monitors and no non-QA window overlaps the target geometry.
MONS="$(hyprctl monitors -j)"
CLIENTS="$(hyprctl clients -j)"
GEOM="$(python3 - "$ADDR" "$MONS" "$CLIENTS" <<'PY'
import json, sys

addr, mons_raw, clients_raw = sys.argv[1:4]
try:
    mons = json.loads(mons_raw)
    clients = json.loads(clients_raw)
except Exception as exc:
    sys.stderr.write(f"ERROR: Failed to parse hyprctl JSON: {exc}\n")
    sys.exit(1)

mon_names = [str(m.get("name") or "") for m in mons if isinstance(m, dict)]
if not mon_names or not all(n.upper().startswith(("HEADLESS", "VIRTUAL")) for n in mon_names):
    sys.stderr.write(f"ERROR: Refusing grim capture on non-headless monitors: {mon_names}\n")
    sys.exit(1)

target = next((c for c in clients if isinstance(c, dict) and c.get("address") == addr), None)
if not target:
    sys.stderr.write(f"ERROR: Owned window {addr} not found on isolated display\n")
    sys.exit(1)

tx, ty = int(target["at"][0]), int(target["at"][1])
tw, th = int(target["size"][0]), int(target["size"][1])
t_ws = (target.get("workspace") or {}).get("id")
if tw <= 0 or th <= 0:
    sys.stderr.write("ERROR: Target window has empty geometry\n")
    sys.exit(1)

# Refuse capture if any other mapped window on the same workspace overlaps our QA window.
for other in clients:
    if not isinstance(other, dict) or other.get("address") == addr:
        continue
    if other.get("hidden") or not other.get("mapped", True):
        continue
    if (other.get("workspace") or {}).get("id") != t_ws:
        continue
    ox, oy = int(other["at"][0]), int(other["at"][1])
    ow, oh = int(other["size"][0]), int(other["size"][1])
    if ox < tx + tw and ox + ow > tx and oy < ty + th and oy + oh > ty:
        sys.stderr.write(
            f"ERROR: Refusing grim capture because overlapping window {other.get('address')} "
            f"({other.get('title')!r}) intersects target {addr}\n"
        )
        sys.exit(1)

print(f"{tx},{ty} {tw}x{th}")
PY
)"
[ -n "$GEOM" ] || exit 1
exec grim -g "$GEOM" -
REMOTE_EOF
    then
      rm -f "$TMP_DEST"
      exit 1
    fi

    if [ ! -s "$TMP_DEST" ]; then
      rm -f "$TMP_DEST"
      echo "ERROR: Isolated screenshot produced empty file for '$NAME'" >&2
      exit 1
    fi
    mv -f "$TMP_DEST" "$DEST"
    echo "$DEST"
    ;;

  stop)
    RUN_DIR="${1:?usage: omarchy-cua.sh stop <run-dir> [name]}"
    NAME="${2:-}"
    RUN_DIR="$(cd "$RUN_DIR" && pwd)"
    [ -f "$RUN_DIR/omarchy-manifest.json" ] || exit 0
    python3 - "$RUN_DIR/omarchy-manifest.json" "$RUN_DIR" "$NAME" <<'PY'
import fcntl, json, os, shlex, subprocess, sys, tempfile

mpath, run_dir, target = sys.argv[1:4]
ssh_opts = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=6"]

def ssh_run_script(host, script, args):
    remote_cmd = "bash -s -- " + " ".join(shlex.quote(str(a)) for a in args)
    return subprocess.run(
        ["ssh", *ssh_opts, host, remote_cmd],
        input=script.encode("utf-8"),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

CLOSE_WIN_SCRIPT = r"""
set -euo pipefail
HSIG="$1"
ADDR="$2"
[ -n "$HSIG" ] && [ -n "$ADDR" ] || exit 0
HYPRLAND_INSTANCE_SIGNATURE="$HSIG" hyprctl dispatch closewindow "address:${ADDR}" >/dev/null 2>&1 || true
"""

KILL_PID_SCRIPT = r"""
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

KILL_TMUX_SCRIPT = r"""
set -euo pipefail
SOCK="$1"
[ -n "$SOCK" ] && tmux -L "$SOCK" kill-server 2>/dev/null || true
"""

RM_TMP_SCRIPT = r"""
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
    with open(mpath, "r", encoding="utf-8") as f:
        data = json.load(f)
    kept = []
    removed_tmps = set()
    for w in data.get("cua_windows") or []:
        if target and w.get("name") != target:
            kept.append(w)
            continue
        host = w.get("host") or data.get("host")
        addr = w.get("address")
        hsig = w.get("hypr_sig")
        pid = w.get("pid")
        sock = w.get("tmux_socket")
        rtmp = w.get("remote_temp_dir")
        if host and addr and hsig:
            ssh_run_script(host, CLOSE_WIN_SCRIPT, [hsig, addr])
        elif host and isinstance(pid, int) and pid > 1:
            ssh_run_script(
                host,
                KILL_PID_SCRIPT,
                [str(pid), str(w.get("pid_start_ticks") or ""), str(w.get("pid_lstart") or ""), str(w.get("pid_cmd") or "")],
            )
        if host and sock:
            ssh_run_script(host, KILL_TMUX_SCRIPT, [sock])
        if host and rtmp:
            ssh_run_script(host, RM_TMP_SCRIPT, [rtmp])
            removed_tmps.add((host, rtmp))
    data["cua_windows"] = kept
    if removed_tmps:
        data["remote_temp_dirs"] = [
            e for e in (data.get("remote_temp_dirs") or [])
            if (e.get("host") or data.get("host"), e.get("path")) not in removed_tmps
        ]
    fd, tmp = tempfile.mkstemp(prefix=".omarchy-manifest.", dir=run_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp, mpath)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
PY
    ;;

  *)
    echo "usage: omarchy-cua.sh [--host <ssh-host>] check [--strict] | start|keys|type|shot|stop ..." >&2
    exit 2
    ;;
esac
