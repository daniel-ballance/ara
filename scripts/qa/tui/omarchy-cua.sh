#!/usr/bin/env bash
# Tier A1 driver: Omarchy Cua Driver (`omarchy/cua-driver-bin` + `omarchy/cua-hyprland-plugin`)
# + standalone Ghostty on an isolated ephemeral Hyprland headless output (`HEADLESS-ARA-QA-*`).
#
# Usage:
#   omarchy-cua.sh [--host <ssh-host>] check [--strict]
#   omarchy-cua.sh [--host <ssh-host>] start <run-dir> <name> [--mode tmux|bare] [--url <url>] [--token <tok>] [--chat] [--cols <c>] [--rows <r>]
#   omarchy-cua.sh [--host <ssh-host>] keys  <run-dir> <name> <key-or-hotkey...>
#   omarchy-cua.sh [--host <ssh-host>] type  <run-dir> <name> <text>
#   omarchy-cua.sh [--host <ssh-host>] shot  <run-dir> <name> <label>
#   omarchy-cua.sh [--host <ssh-host>] stop  <run-dir> [name]
#
# Env:
#   ARA_QA_OMARCHY_HOST          SSH host for Omarchy (default: 100.81.54.68)
#   ARA_QA_OMARCHY_ARA_DIR       Remote Ara checkout path (default: $HOME/Code/ara)
#
# Safety & Isolation Contract:
#   - NEVER touches the user's physical display(s), active workspace, cursor, or keyboard focus.
#   - Creates a dedicated ephemeral Hyprland virtual output (`HEADLESS-ARA-QA-<slug>`) and launches
#     a standalone Ghostty instance (`--gtk-single-instance=false`) silently (`workspace = "<ws> silent"`,
#     `no_initial_focus = true`) onto that virtual output.
#   - Runs a per-run ephemeral `cua-driver serve` daemon (`CUA_DRIVER_RS_ENABLE_WAYLAND=1`) to discover
#     the exact Ghostty window via `list_windows` and capture verified native Wayland PNG screenshots
#     via `get_window_state` (with exact foreign-toplevel `grim -T <stableId>` as secondary fallback).
#   - NEVER uses `delivery_mode: "foreground"` (which would steal user focus). Uses `cua-driver`
#     `delivery_mode: "background"` once `cua-hyprland-plugin` enables compositor agent-seat mutation;
#     while the plugin is in `discovery_only`, drives the Ghostty-attached `tmux 3.8` client via
#     `tmux send-keys -K -c <client>` and honestly reports the compositor key-injection gap in
#     `uncovered_layers`.
#   - Records all owned handles + PID identities in `<run-dir>/omarchy-manifest.json` and tears down
#     ONLY those owned handles on `stop` or rollback.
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
      sed -n '2,28p' "$0" | sed 's/^# \{0,1\}//'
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
  if ! raw="$(ssh_bash_s "$OMARCHY_HOST" <<'REMOTE_EOF' 2>&1
set -euo pipefail
python3 - <<'PY'
import glob, json, os, shutil, subprocess, sys

uid = os.getuid()
runtime_dir = f"/run/user/{uid}"

def run_out(cmd, env=None, timeout=6):
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout, env=env)
        return res.returncode, res.stdout.strip(), res.stderr.strip()
    except Exception as exc:
        return 127, "", str(exc)

cua_bin = shutil.which("cua-driver")
plugin_loader = shutil.which("cua-hyprland-plugin-load")
ghostty_bin = shutil.which("ghostty")
hyprctl_bin = shutil.which("hyprctl")
tmux_bin = shutil.which("tmux")
grim_bin = shutil.which("grim")

cua_ver = "missing"
if cua_bin:
    rc, out, _ = run_out([cua_bin, "--version"])
    if rc == 0 and out:
        cua_ver = out.splitlines()[0].strip()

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
    (os.path.basename(p) for p in glob.glob(os.path.join(runtime_dir, "hypr", "*")) if os.path.isdir(p)),
    key=lambda name: os.path.getmtime(os.path.join(runtime_dir, "hypr", name)),
    reverse=True,
)
x_displays = sorted(
    ":" + os.path.basename(p)[1:]
    for p in glob.glob("/tmp/.X11-unix/X*")
    if os.path.basename(p)[1:].isdigit()
)

wayland_display = wayland_sockets[0] if wayland_sockets else ""
hypr_sig = hypr_sigs[0] if hypr_sigs else ""
x_display = x_displays[0] if x_displays else ""

base_env = dict(os.environ)
base_env["XDG_RUNTIME_DIR"] = runtime_dir
base_env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={runtime_dir}/bus"
base_env["CUA_DRIVER_RS_ENABLE_WAYLAND"] = "1"
if wayland_display:
    base_env["WAYLAND_DISPLAY"] = wayland_display
if hypr_sig:
    base_env["HYPRLAND_INSTANCE_SIGNATURE"] = hypr_sig
if x_display:
    base_env["DISPLAY"] = x_display

plugin_info = {
    "loader": plugin_loader or "missing",
    "loaded": False,
    "state": None,
    "abi_match": False,
    "mutation": None,
}
monitors = []
if hyprctl_bin and hypr_sig:
    rc_m, out_m, _ = run_out([hyprctl_bin, "monitors", "-j"], env=base_env)
    if rc_m == 0 and out_m:
        try:
            monitors = [m.get("name") for m in json.loads(out_m) if isinstance(m, dict)]
        except Exception:
            monitors = []
    rc_p, out_p, _ = run_out([hyprctl_bin, "-j", "cua:status"], env=base_env)
    if rc_p == 0 and out_p.startswith("{"):
        try:
            pj = json.loads(out_p)
            plugin_info["loaded"] = pj.get("name") == "cua-hyprland-plugin"
            plugin_info["state"] = pj.get("state")
            plugin_info["abi_match"] = bool((pj.get("abi") or {}).get("match"))
            caps = pj.get("capabilities") or {}
            plugin_info["mutation"] = caps.get("mutation")
            plugin_info["enabled_capabilities"] = caps.get("enabled") or []
        except Exception:
            pass

cua_doctor_ok = False
cua_doctor_summary = ""
if cua_bin and wayland_display:
    rc_d, out_d, err_d = run_out([cua_bin, "doctor"], env=base_env, timeout=8)
    cua_doctor_ok = rc_d == 0 and "[ok  ] AT-SPI:" in out_d
    cua_doctor_summary = (out_d or err_d)[:300]

mutation_enabled = (
    plugin_info["loaded"]
    and plugin_info["abi_match"]
    and plugin_info.get("mutation") not in (None, "", "disabled", "disabled_pending_rfc_and_agent_seat")
    and "mutation" in (plugin_info.get("enabled_capabilities") or [])
)
input_method = "cua-background" if mutation_enabled else "tmux-send-keys-k-in-ghostty"
uncovered_layers = []
if not mutation_enabled:
    mut_reason = plugin_info.get("mutation") or ("plugin_not_loaded" if not plugin_info["loaded"] else "discovery_only")
    uncovered_layers.append(f"ghostty-cua-compositor-key-injection (cua-hyprland-plugin mutation={mut_reason})")

reasons = []
if not cua_bin:
    reasons.append("cua-driver missing (install on Omarchy with: omarchy pkg add cua-driver-bin cua-hyprland-plugin)")
if not ghostty_bin:
    reasons.append("ghostty binary missing on Omarchy")
if not hyprctl_bin:
    reasons.append("hyprctl binary missing on Omarchy")
if not tmux_bin:
    reasons.append("tmux binary missing on Omarchy")
if not wayland_display:
    reasons.append(f"no Wayland socket under {runtime_dir}")
if not hypr_sig:
    reasons.append(f"no Hyprland instance under {runtime_dir}/hypr")
if cua_bin and wayland_display and not cua_doctor_ok:
    reasons.append("cua-driver doctor failed under Wayland")

available = not reasons
payload = {
    "tier": "a1",
    "status": "available" if available else "unavailable",
    "reason": None if available else "; ".join(reasons),
    "cua_driver": cua_ver,
    "cua_bin": cua_bin or "missing",
    "cua_plugin": plugin_info,
    "ghostty": ghostty_ver,
    "hyprctl": hyprctl_bin or "missing",
    "grim": grim_bin or "missing",
    "wayland_display": wayland_display or None,
    "hypr_sig": hypr_sig or None,
    "x_display": x_display or None,
    "monitors": monitors,
    "headless_output_isolation": bool(hyprctl_bin and hypr_sig),
    "capture_method": "cua-driver:get_window_state" if cua_bin else None,
    "input_method": input_method if available else None,
    "uncovered_layers": uncovered_layers,
    "cua_doctor_ok": cua_doctor_ok,
}
print(json.dumps(payload, indent=2))
PY
REMOTE_EOF
)"; then
    python3 - "$OMARCHY_HOST" "$raw" <<'PY'
import json, sys
print(json.dumps({
    "tier": "a1",
    "status": "unavailable",
    "reason": f"SSH preflight to {sys.argv[1]} failed: {sys.argv[2].strip()[:300]}",
}, indent=2))
PY
    return 0
  fi
  printf '%s\n' "$raw"
}

manifest_add_window() {
  local run_dir="$1" entry_json="$2"
  mkdir -p "$run_dir"
  python3 - "$run_dir" "$entry_json" <<'PY'
import fcntl, json, os, sys, tempfile
run_dir, entry_raw = sys.argv[1:3]
entry = json.loads(entry_raw)
manifest_path = os.path.join(run_dir, "omarchy-manifest.json")
lock_path = os.path.join(run_dir, ".omarchy-manifest.lock")
with open(lock_path, "w", encoding="utf-8") as lf:
    fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
    data = {}
    if os.path.isfile(manifest_path):
        try:
            data = json.load(open(manifest_path, "r", encoding="utf-8"))
        except Exception:
            data = {}
    data.setdefault("version", 1)
    data["run_dir"] = run_dir
    data.setdefault("host", entry.get("host"))
    for k in ("local_sockets", "remote_sockets", "local_sessions", "remote_sessions", "attach_daemons", "cua_windows", "remote_temp_dirs"):
        data.setdefault(k, [])
    data["cua_windows"] = [w for w in data["cua_windows"] if w.get("name") != entry.get("name")]
    data["cua_windows"].append(entry)
    r_tmp = entry.get("remote_tmp")
    if r_tmp and r_tmp.startswith("/tmp/ara-qa-"):
        t_entry = {"host": entry.get("host"), "path": r_tmp}
        if t_entry not in data["remote_temp_dirs"]:
            data["remote_temp_dirs"].append(t_entry)
    fd, tmp = tempfile.mkstemp(prefix=".omarchy-manifest.", dir=run_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp, manifest_path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
PY
}

manifest_get_window() {
  local run_dir="$1" name="$2"
  python3 - "$run_dir/omarchy-manifest.json" "$name" <<'PY'
import json, os, sys
path, name = sys.argv[1:3]
if not os.path.isfile(path):
    sys.exit(1)
data = json.load(open(path, "r", encoding="utf-8"))
for w in data.get("cua_windows") or []:
    if w.get("name") == name:
        print(json.dumps(w))
        sys.exit(0)
sys.exit(1)
PY
}

manifest_remove_windows() {
  local run_dir="$1" name="${2:-}"
  python3 - "$run_dir" "$name" <<'PY'
import fcntl, json, os, sys, tempfile
run_dir, name = sys.argv[1:3]
manifest_path = os.path.join(run_dir, "omarchy-manifest.json")
if not os.path.isfile(manifest_path):
    sys.exit(0)
lock_path = os.path.join(run_dir, ".omarchy-manifest.lock")
with open(lock_path, "w", encoding="utf-8") as lf:
    fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
    data = json.load(open(manifest_path, "r", encoding="utf-8"))
    wins = data.get("cua_windows") or []
    removed = [w for w in wins if (not name or w.get("name") == name)]
    kept = [w for w in wins if (name and w.get("name") != name)]
    data["cua_windows"] = kept
    removed_tmps = {w.get("remote_tmp") for w in removed if w.get("remote_tmp")}
    data["remote_temp_dirs"] = [
        t for t in (data.get("remote_temp_dirs") or [])
        if t.get("path") not in removed_tmps
    ]
    fd, tmp = tempfile.mkstemp(prefix=".omarchy-manifest.", dir=run_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp, manifest_path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    print(json.dumps(removed))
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
    JSON_OUT="$(preflight_json)"
    printf '%s\n' "$JSON_OUT"
    if [ "$STRICT" -eq 1 ]; then
      python3 - "$JSON_OUT" <<'PY'
import json, sys
d = json.loads(sys.argv[1])
sys.exit(0 if d.get("status") == "available" else 1)
PY
    fi
    ;;

  start)
    RUN_DIR="${1:?missing <run-dir>}"
    NAME="${2:?missing <name>}"
    shift 2
    MODE="tmux"
    URL=""
    TOKEN="${ARA_QA_TOKEN:-}"
    CHAT_FLAG="0"
    COLS="120"
    ROWS="35"
    while [ $# -gt 0 ]; do
      case "$1" in
        --mode) MODE="${2:?}"; shift 2 ;;
        --url) URL="${2:?}"; shift 2 ;;
        --token) TOKEN="${2:?}"; shift 2 ;;
        --chat) CHAT_FLAG="1"; shift ;;
        --cols) COLS="${2:?}"; shift 2 ;;
        --rows) ROWS="${2:?}"; shift 2 ;;
        *) echo "Unknown flag for start: $1" >&2; exit 2 ;;
      esac
    done
    if [ "$MODE" != "tmux" ] && [ "$MODE" != "bare" ]; then
      echo "ERROR: --mode must be 'tmux' or 'bare'" >&2
      exit 2
    fi

    mkdir -p "$RUN_DIR/evidence"
    RUN_DIR="$(cd "$RUN_DIR" && pwd)"

    PF="$(preflight_json)"
    PF_CHECK="$(python3 - "$PF" <<'PY'
import json, sys
d = json.loads(sys.argv[1])
if d.get("status") != "available":
    print("UNAVAILABLE")
    sys.exit(0)
print("\t".join([
    str(d.get("wayland_display") or ""),
    str(d.get("hypr_sig") or ""),
    str(d.get("x_display") or ""),
    str(d.get("input_method") or "tmux-send-keys-k-in-ghostty"),
]))
PY
)"
    if [ "$PF_CHECK" = "UNAVAILABLE" ]; then
      printf '%s\n' "$PF"
      exit 1
    fi
    IFS=$'\t' read -r WD HSIG XDISP INPUT_METHOD <<<"$PF_CHECK"

    SLUG="$(python3 - "$RUN_DIR" "$NAME" <<'PY'
import hashlib, os, re, secrets, sys
h = hashlib.sha256(f"{sys.argv[1]}:{sys.argv[2]}:{os.getpid()}:{secrets.token_hex(4)}".encode()).hexdigest()[:8]
clean = re.sub(r"[^a-zA-Z0-9_-]+", "-", sys.argv[2]).strip("-")[:16] or "win"
print(f"{clean}-{h}")
PY
)"
    WIN_TITLE="ara-qa-${SLUG}"
    WIN_CLASS="ara.qa.${SLUG//-/_}"
    TMUX_SOCK="ara-qa-cua-${SLUG}"
    HEADLESS_OUT="HEADLESS-ARA-QA-${SLUG}"
    REMOTE_TMP="/tmp/ara-qa-cua-${SLUG}"

    START_OUT=""
    if ! START_OUT="$(ssh_bash_s_with_secret "$OMARCHY_HOST" "$TOKEN" \
      "$OMARCHY_ARA_DIR" "$MODE" "$URL" "$CHAT_FLAG" "$COLS" "$ROWS" \
      "$WD" "$HSIG" "$XDISP" "$WIN_TITLE" "$WIN_CLASS" "$TMUX_SOCK" \
      "$HEADLESS_OUT" "$REMOTE_TMP" "$INPUT_METHOD" <<'REMOTE_EOF'
set -euo pipefail
ARA_DIR_ARG="$1"
MODE="$2"
URL="$3"
CHAT_FLAG="$4"
COLS="$5"
ROWS="$6"
WD="$7"
HSIG="$8"
XDISP="$9"
WIN_TITLE="${10}"
WIN_CLASS="${11}"
TMUX_SOCK="${12}"
HEADLESS_OUT="${13}"
REMOTE_TMP="${14}"
INPUT_METHOD="${15}"
TOKEN_VAL="${ARA_REMOTE_SECRET:-}"
unset ARA_REMOTE_SECRET

case "$ARA_DIR_ARG" in
  '$HOME'/*) ARA_DIR="$HOME/${ARA_DIR_ARG#\$HOME/}" ;;
  '~'/*)     ARA_DIR="$HOME/${ARA_DIR_ARG#\~/}" ;;
  '$HOME'|'~') ARA_DIR="$HOME" ;;
  *)         ARA_DIR="$ARA_DIR_ARG" ;;
esac

export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export WAYLAND_DISPLAY="$WD"
export HYPRLAND_INSTANCE_SIGNATURE="$HSIG"
export DBUS_SESSION_BUS_ADDRESS="unix:path=${XDG_RUNTIME_DIR}/bus"
export CUA_DRIVER_RS_ENABLE_WAYLAND=1
if [ -n "$XDISP" ]; then
  export DISPLAY="$XDISP"
fi

# Idempotently load Omarchy's ABI-verified Cua Hyprland plugin if installed and not yet loaded.
if command -v cua-hyprland-plugin-load >/dev/null 2>&1; then
  cua-hyprland-plugin-load >/dev/null 2>&1 || true
fi

mkdir -p "$REMOTE_TMP"
chmod 0700 "$REMOTE_TMP"

CUA_SOCK="${REMOTE_TMP}/cua.sock"
CUA_PID_FILE="${REMOTE_TMP}/cua.pid"
CUA_LOG="${REMOTE_TMP}/cua.log"
TOKEN_ENV="${REMOTE_TMP}/token.env"
RUNNER="${REMOTE_TMP}/run-ara.sh"
ATTACH_SCRIPT="${REMOTE_TMP}/attach-ghostty.sh"

GHOSTTY_PID=""
WIN_ADDR=""
CUA_PID=""
CREATED_OUTPUT=0

rollback() {
  set +e
  [ -n "$WIN_ADDR" ] && hyprctl dispatch closewindow "address:${WIN_ADDR}" >/dev/null 2>&1 || true
  [ -n "$GHOSTTY_PID" ] && kill "$GHOSTTY_PID" 2>/dev/null || true
  tmux -L "$TMUX_SOCK" kill-server 2>/dev/null || true
  cua-driver stop --socket "$CUA_SOCK" --pid-file "$CUA_PID_FILE" >/dev/null 2>&1 || true
  [ -n "$CUA_PID" ] && kill "$CUA_PID" 2>/dev/null || true
  [ "$CREATED_OUTPUT" -eq 1 ] && hyprctl output remove "$HEADLESS_OUT" >/dev/null 2>&1 || true
  rm -rf -- "$REMOTE_TMP" 2>/dev/null || true
}
trap rollback ERR

# Write secret token into 0600 file (never in argv/ps).
umask 077
if [ -n "$TOKEN_VAL" ]; then
  printf 'export ARA_SERVER_TOKEN=%q\n' "$TOKEN_VAL" >"$TOKEN_ENV"
else
  : >"$TOKEN_ENV"
fi
chmod 0600 "$TOKEN_ENV"

# Build inner Ara TUI runner script.
{
  printf '#!/usr/bin/env bash\n'
  printf 'set -uo pipefail\n'
  printf 'source %q\n' "$TOKEN_ENV"
  printf 'export TERM=xterm-256color\n'
  if [ -n "$URL" ]; then
    TUI_URL="${URL%/}/ag-ui"
    if [ "$CHAT_FLAG" = "1" ]; then
      printf 'exec %q tui --chat --url %q\n' "${ARA_DIR}/.venv/bin/ara" "$TUI_URL"
    else
      printf 'exec %q tui --url %q\n' "${ARA_DIR}/.venv/bin/ara" "$TUI_URL"
    fi
  else
    if [ "$CHAT_FLAG" = "1" ]; then
      printf 'exec %q tui --chat\n' "${ARA_DIR}/.venv/bin/ara"
    else
      printf 'exec %q tui\n' "${ARA_DIR}/.venv/bin/ara"
    fi
  fi
} >"$RUNNER"
chmod 0700 "$RUNNER"

# Start ephemeral per-run cua-driver daemon with Wayland backend enabled.
nohup cua-driver serve --socket "$CUA_SOCK" --pid-file "$CUA_PID_FILE" >"$CUA_LOG" 2>&1 </dev/null &
CUA_PID=$!
for _ in $(seq 1 40); do
  [ -S "$CUA_SOCK" ] && break
  sleep 0.1
done
if [ ! -S "$CUA_SOCK" ]; then
  echo "ERROR: cua-driver daemon failed to listen on $CUA_SOCK: $(tail -n 20 "$CUA_LOG" 2>/dev/null || true)" >&2
  exit 1
fi
if [ -r "$CUA_PID_FILE" ]; then
  FILE_PID="$(tr -cd '0-9' <"$CUA_PID_FILE" || true)"
  [ -n "$FILE_PID" ] && CUA_PID="$FILE_PID"
fi

# Create isolated headless Hyprland output (never touches user's physical display/focus).
hyprctl output create headless "$HEADLESS_OUT" >/dev/null
CREATED_OUTPUT=1
H_WS=""
for _ in $(seq 1 20); do
  MON_JSON="$(hyprctl monitors -j 2>/dev/null || echo '[]')"
  H_WS="$(python3 - "$HEADLESS_OUT" "$MON_JSON" <<'PY'
import json, sys
out_name = sys.argv[1]
for m in json.loads(sys.argv[2] or "[]"):
    if m.get("name") == out_name:
        ws = (m.get("activeWorkspace") or {}).get("id")
        if ws is not None:
            print(ws)
            break
PY
)"
  [ -n "$H_WS" ] && break
  sleep 0.1
done
if [ -z "$H_WS" ]; then
  echo "ERROR: Could not resolve workspace ID for headless output $HEADLESS_OUT" >&2
  exit 1
fi

# Start private tmux session with Omarchy tmux.conf (or bare -f /dev/null).
if [ "$MODE" = "tmux" ] && [ -f "$HOME/.config/tmux/tmux.conf" ]; then
  tmux -L "$TMUX_SOCK" -f "$HOME/.config/tmux/tmux.conf" new-session -d -s qa -x "$COLS" -y "$ROWS" "$RUNNER"
else
  tmux -L "$TMUX_SOCK" -f /dev/null new-session -d -s qa -x "$COLS" -y "$ROWS" "$RUNNER"
fi
tmux -L "$TMUX_SOCK" set-option -t qa remain-on-exit on >/dev/null 2>&1 || true

cat >"$ATTACH_SCRIPT" <<EOF_ATT
#!/usr/bin/env bash
exec tmux -L $(printf '%q' "$TMUX_SOCK") attach-session -t qa
EOF_ATT
chmod 0700 "$ATTACH_SCRIPT"

# Launch standalone Ghostty silently on the isolated headless output (no focus steal).
GHOSTTY_CMD="$(python3 - "$WIN_CLASS" "$WIN_TITLE" "$ATTACH_SCRIPT" <<'PY'
import json, shlex, sys
wclass, wtitle, script = sys.argv[1:4]
cmd = (
    f"ghostty --gtk-single-instance=false "
    f"--class={shlex.quote(wclass)} "
    f"--title={shlex.quote(wtitle)} "
    f"-e {shlex.quote(script)}"
)
print(json.dumps(cmd))
PY
)"
hyprctl dispatch "hl.dsp.exec_cmd(${GHOSTTY_CMD}, { workspace = \"${H_WS} silent\", float = true, no_initial_focus = true, size = { 1280, 800 } })" >/dev/null

# Wait for Hyprland to map our exact Ghostty window.
STABLE_ID=""
for _ in $(seq 1 50); do
  CLIENTS_JSON="$(hyprctl clients -j 2>/dev/null || echo '[]')"
  WIN_INFO="$(python3 - "$WIN_CLASS" "$CLIENTS_JSON" <<'PY'
import json, sys
target_class = sys.argv[1]
for c in json.loads(sys.argv[2] or "[]"):
    if c.get("class") == target_class and c.get("address"):
        print("\t".join([
            str(c.get("address") or ""),
            str(c.get("stableId") or ""),
            str(c.get("pid") or ""),
        ]))
        break
PY
)"
  if [ -n "$WIN_INFO" ]; then
    IFS=$'\t' read -r WIN_ADDR STABLE_ID GHOSTTY_PID <<<"$WIN_INFO"
    break
  fi
  sleep 0.15
done
if [ -z "$WIN_ADDR" ] || [ -z "$GHOSTTY_PID" ]; then
  echo "ERROR: Ghostty window (class=$WIN_CLASS) did not map on $HEADLESS_OUT" >&2
  exit 1
fi

# Verify cua-driver Wayland discovery observes our exact Ghostty PID.
CUA_WIN_ID=""
for _ in $(seq 1 30); do
  LW_JSON="$(cua-driver call list_windows --socket "$CUA_SOCK" --args '{}' 2>/dev/null || echo '{}')"
  CUA_WIN_ID="$(python3 - "$GHOSTTY_PID" "$LW_JSON" <<'PY'
import json, sys
pid = int(sys.argv[1])
try:
    data = json.loads(sys.argv[2] or "{}")
except Exception:
    sys.exit(0)
for w in data.get("windows") or []:
    if w.get("pid") == pid:
        print(w.get("window_id") or "")
        break
PY
)"
  [ -n "$CUA_WIN_ID" ] && break
  sleep 0.15
done
if [ -z "$CUA_WIN_ID" ]; then
  echo "ERROR: cua-driver list_windows did not discover Ghostty pid=$GHOSTTY_PID" >&2
  exit 1
fi

# Wait for Ara TUI alt-screen + rendered frame inside the Ghostty-attached tmux pane.
TUI_READY=0
for _ in $(seq 1 80); do
  PINFO="$(tmux -L "$TMUX_SOCK" display-message -t qa -p '#{alternate_on}|#{pane_dead}' 2>/dev/null || true)"
  if [ "$PINFO" = "1|0" ]; then
    CAP="$(tmux -L "$TMUX_SOCK" capture-pane -t qa -p 2>/dev/null || true)"
    NON_EMPTY="$(printf '%s\n' "$CAP" | grep -c '[^[:space:]]' || true)"
    if [ "${NON_EMPTY:-0}" -ge 3 ]; then
      TUI_READY=1
      break
    fi
  fi
  if [[ "$PINFO" == *'|1' ]]; then
    echo "ERROR: ara tui exited prematurely inside Ghostty" >&2
    tmux -L "$TMUX_SOCK" capture-pane -t qa -p >&2 || true
    exit 1
  fi
  sleep 0.25
done
if [ "$TUI_READY" -ne 1 ]; then
  echo "ERROR: ara tui did not reach ready alt-screen inside Ghostty within 20s" >&2
  exit 1
fi

# Capture PID identities for safe teardown.
pid_ident() {
  python3 - "$1" <<'PY'
import subprocess, sys
pid = int(sys.argv[1])
ticks = ""
try:
    s = open(f"/proc/{pid}/stat", "r", encoding="utf-8", errors="replace").read()
    rp = s.rfind(")")
    if rp != -1:
        f = s[rp + 2:].split()
        if len(f) > 19:
            ticks = f[19]
except OSError:
    pass
def ps(fmt):
    r = subprocess.run(["ps", "-o", fmt, "-p", str(pid)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""
print("\t".join([ticks, ps("lstart="), ps("args=")[:200]]))
PY
}
IFS=$'\t' read -r G_TICKS G_LSTART G_CMD <<<"$(pid_ident "$GHOSTTY_PID")"
IFS=$'\t' read -r C_TICKS C_LSTART C_CMD <<<"$(pid_ident "$CUA_PID")"

trap - ERR

python3 - "$WIN_TITLE" "$WIN_CLASS" "$WIN_ADDR" "$STABLE_ID" "$GHOSTTY_PID" \
  "$G_TICKS" "$G_LSTART" "$G_CMD" "$CUA_WIN_ID" "$CUA_SOCK" "$CUA_PID_FILE" \
  "$CUA_PID" "$C_TICKS" "$C_LSTART" "$C_CMD" "$TMUX_SOCK" "$HEADLESS_OUT" \
  "$H_WS" "$HSIG" "$WD" "$XDISP" "$REMOTE_TMP" "$MODE" "$INPUT_METHOD" <<'PY'
import json, sys
(
    title, wclass, addr, stable_id, gpid, gticks, glstart, gcmd,
    cua_wid, cua_sock, cua_pidf, cpid, cticks, clstart, ccmd,
    tmux_sock, headless_out, h_ws, hsig, wd, xdisp, remote_tmp, mode, input_method,
) = sys.argv[1:25]
print(json.dumps({
    "status": "started",
    "title": title,
    "window_class": wclass,
    "address": addr,
    "stable_id": stable_id,
    "pid": int(gpid),
    "pid_start_ticks": gticks or None,
    "pid_lstart": glstart or None,
    "pid_cmd": gcmd or None,
    "cua_window_id": cua_wid,
    "cua_sock": cua_sock,
    "cua_pid_file": cua_pidf,
    "cua_pid": int(cpid),
    "cua_pid_start_ticks": cticks or None,
    "cua_pid_lstart": clstart or None,
    "cua_pid_cmd": ccmd or None,
    "tmux_socket": tmux_sock,
    "tmux_session": "qa",
    "headless_output": headless_out,
    "headless_workspace": h_ws,
    "hypr_sig": hsig,
    "wayland_display": wd,
    "x_display": xdisp or None,
    "remote_tmp": remote_tmp,
    "mode": mode,
    "input_method": input_method,
    "capture_method": "cua-driver:get_window_state",
}, indent=2))
PY
REMOTE_EOF
)"; then
      echo "$START_OUT" >&2
      exit 1
    fi

    ENTRY_JSON="$(python3 - "$START_OUT" "$NAME" "$OMARCHY_HOST" <<'PY'
import json, sys
d = json.loads(sys.argv[1])
d["name"] = sys.argv[2]
d["host"] = sys.argv[3]
print(json.dumps(d))
PY
)"
    manifest_add_window "$RUN_DIR" "$ENTRY_JSON"
    printf '%s\n' "$ENTRY_JSON"
    ;;

  keys)
    RUN_DIR="${1:?missing <run-dir>}"
    NAME="${2:?missing <name>}"
    shift 2
    [ $# -gt 0 ] || { echo "ERROR: keys requires at least one key token" >&2; exit 2; }
    RUN_DIR="$(cd "$RUN_DIR" && pwd)"
    WIN_JSON="$(manifest_get_window "$RUN_DIR" "$NAME")" || { echo "ERROR: unknown Tier A1 window '$NAME'" >&2; exit 1; }
    META_LINE="$(python3 - "$WIN_JSON" <<'PY'
import json, sys
w = json.loads(sys.argv[1])
print("\t".join([
    str(w.get("host") or ""),
    str(w.get("input_method") or "tmux-send-keys-k-in-ghostty"),
    str(w.get("tmux_socket") or ""),
    str(w.get("tmux_session") or "qa"),
    str(w.get("cua_sock") or ""),
    str(w.get("pid") or ""),
    str(w.get("wayland_display") or ""),
    str(w.get("hypr_sig") or ""),
]))
PY
)"
    IFS=$'\t' read -r WHOST WINPUT WSOCK WSESS WCUA_SOCK WPID WWD WHSIG <<<"$META_LINE"
    ssh_bash_s "${WHOST:-$OMARCHY_HOST}" "$WINPUT" "$WSOCK" "$WSESS" "$WCUA_SOCK" "$WPID" "$WWD" "$WHSIG" "$@" <<'REMOTE_EOF'
set -euo pipefail
INPUT_METHOD="$1"
TMUX_SOCK="$2"
TMUX_SESS="$3"
CUA_SOCK="$4"
WPID="$5"
WD="$6"
HSIG="$7"
shift 7

export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export WAYLAND_DISPLAY="$WD"
export HYPRLAND_INSTANCE_SIGNATURE="$HSIG"
export DBUS_SESSION_BUS_ADDRESS="unix:path=${XDG_RUNTIME_DIR}/bus"
export CUA_DRIVER_RS_ENABLE_WAYLAND=1

map_tmux_key() {
  case "${1,,}" in
    ctrl+*) printf 'C-%s' "${1#*[+]}" ;;
    alt+*)  printf 'M-%s' "${1#*[+]}" ;;
    enter|return) printf 'Enter' ;;
    escape|esc)   printf 'Escape' ;;
    tab)          printf 'Tab' ;;
    shift+tab|btab) printf 'BTab' ;;
    space)        printf 'Space' ;;
    backspace)    printf 'BSpace' ;;
    up)           printf 'Up' ;;
    down)         printf 'Down' ;;
    left)         printf 'Left' ;;
    right)        printf 'Right' ;;
    *)            printf '%s' "$1" ;;
  esac
}

if [ "$INPUT_METHOD" = "cua-background" ] && [ -S "$CUA_SOCK" ]; then
  for tok in "$@"; do
    ARGS_JSON="$(python3 - "$WPID" "$tok" <<'PY'
import json, sys
pid = int(sys.argv[1])
tok = sys.argv[2]
if "+" in tok:
    parts = [p.strip().lower() for p in tok.split("+") if p.strip()]
    print(json.dumps({"pid": pid, "keys": parts, "delivery_mode": "background"}))
else:
    print(json.dumps({"pid": pid, "key": tok.lower(), "delivery_mode": "background"}))
PY
)"
    if [[ "$tok" == *+* ]]; then
      cua-driver call hotkey --socket "$CUA_SOCK" --args "$ARGS_JSON" >/dev/null
    else
      cua-driver call press_key --socket "$CUA_SOCK" --args "$ARGS_JSON" >/dev/null
    fi
    sleep 0.1
  done
  exit 0
fi

# Deliver through Ghostty's attached tmux client (`send-keys -K -c` routes through Omarchy -T root table).
CLIENT="$(tmux -L "$TMUX_SOCK" list-clients -t "$TMUX_SESS" -F '#{client_name}' 2>/dev/null | head -n 1 || true)"
for tok in "$@"; do
  TKEY="$(map_tmux_key "$tok")"
  if [ -n "$CLIENT" ]; then
    tmux -L "$TMUX_SOCK" send-keys -K -c "$CLIENT" "$TKEY"
  else
    tmux -L "$TMUX_SOCK" send-keys -t "$TMUX_SESS" "$TKEY"
  fi
  sleep 0.12
done
REMOTE_EOF
    ;;

  type)
    RUN_DIR="${1:?missing <run-dir>}"
    NAME="${2:?missing <name>}"
    TEXT="${3:?missing <text>}"
    RUN_DIR="$(cd "$RUN_DIR" && pwd)"
    WIN_JSON="$(manifest_get_window "$RUN_DIR" "$NAME")" || { echo "ERROR: unknown Tier A1 window '$NAME'" >&2; exit 1; }
    META_LINE="$(python3 - "$WIN_JSON" <<'PY'
import json, sys
w = json.loads(sys.argv[1])
print("\t".join([
    str(w.get("host") or ""),
    str(w.get("input_method") or "tmux-send-keys-k-in-ghostty"),
    str(w.get("tmux_socket") or ""),
    str(w.get("tmux_session") or "qa"),
    str(w.get("cua_sock") or ""),
    str(w.get("pid") or ""),
    str(w.get("wayland_display") or ""),
    str(w.get("hypr_sig") or ""),
]))
PY
)"
    IFS=$'\t' read -r WHOST WINPUT WSOCK WSESS WCUA_SOCK WPID WWD WHSIG <<<"$META_LINE"
    ssh_bash_s "${WHOST:-$OMARCHY_HOST}" "$WINPUT" "$WSOCK" "$WSESS" "$WCUA_SOCK" "$WPID" "$WWD" "$WHSIG" "$TEXT" <<'REMOTE_EOF'
set -euo pipefail
INPUT_METHOD="$1"
TMUX_SOCK="$2"
TMUX_SESS="$3"
CUA_SOCK="$4"
WPID="$5"
WD="$6"
HSIG="$7"
TEXT="$8"

export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export WAYLAND_DISPLAY="$WD"
export HYPRLAND_INSTANCE_SIGNATURE="$HSIG"
export DBUS_SESSION_BUS_ADDRESS="unix:path=${XDG_RUNTIME_DIR}/bus"
export CUA_DRIVER_RS_ENABLE_WAYLAND=1

if [ "$INPUT_METHOD" = "cua-background" ] && [ -S "$CUA_SOCK" ]; then
  ARGS_JSON="$(python3 - "$WPID" "$TEXT" <<'PY'
import json, sys
print(json.dumps({"pid": int(sys.argv[1]), "text": sys.argv[2], "delivery_mode": "background"}))
PY
)"
  cua-driver call type_text --socket "$CUA_SOCK" --args "$ARGS_JSON" >/dev/null
  exit 0
fi

tmux -L "$TMUX_SOCK" send-keys -t "$TMUX_SESS" -l -- "$TEXT"
REMOTE_EOF
    ;;

  shot)
    RUN_DIR="${1:?missing <run-dir>}"
    NAME="${2:?missing <name>}"
    LABEL="${3:?missing <label>}"
    RUN_DIR="$(cd "$RUN_DIR" && pwd)"
    mkdir -p "$RUN_DIR/evidence"
    WIN_JSON="$(manifest_get_window "$RUN_DIR" "$NAME")" || { echo "ERROR: unknown Tier A1 window '$NAME'" >&2; exit 1; }
    META_LINE="$(python3 - "$WIN_JSON" <<'PY'
import json, sys
w = json.loads(sys.argv[1])
print("\t".join([
    str(w.get("host") or ""),
    str(w.get("cua_sock") or ""),
    str(w.get("pid") or ""),
    str(w.get("stable_id") or ""),
    str(w.get("wayland_display") or ""),
    str(w.get("hypr_sig") or ""),
]))
PY
)"
    IFS=$'\t' read -r WHOST WCUA_SOCK WPID WSTABLE WWD WHSIG <<<"$META_LINE"
    OUT_PNG="${RUN_DIR}/evidence/${NAME}-${LABEL}.png"
    TMP_PNG="${OUT_PNG}.tmp.$$"

    B64_OUT="$(ssh_bash_s "${WHOST:-$OMARCHY_HOST}" "$WCUA_SOCK" "$WPID" "$WSTABLE" "$WWD" "$WHSIG" <<'REMOTE_EOF'
set -euo pipefail
CUA_SOCK="$1"
WPID="$2"
STABLE_ID="$3"
WD="$4"
HSIG="$5"

export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export WAYLAND_DISPLAY="$WD"
export HYPRLAND_INSTANCE_SIGNATURE="$HSIG"
export DBUS_SESSION_BUS_ADDRESS="unix:path=${XDG_RUNTIME_DIR}/bus"
export CUA_DRIVER_RS_ENABLE_WAYLAND=1

if [ -S "$CUA_SOCK" ] && command -v cua-driver >/dev/null 2>&1; then
  RES="$(cua-driver call get_window_state --socket "$CUA_SOCK" \
    --args "{\"pid\":${WPID},\"include_accessibility_tree\":false}" 2>/dev/null || true)"
  B64="$(printf '%s' "$RES" | python3 -c '
import json, sys
try:
    d = json.loads(sys.stdin.read() or "{}")
except Exception:
    sys.exit(0)
if d.get("screenshot_frame_valid") and d.get("screenshot_png_b64"):
    print(d["screenshot_png_b64"])
')"
  if [ -n "$B64" ]; then
    printf 'cua-driver\n%s\n' "$B64"
    exit 0
  fi
fi

# Secondary exact-window fallback: Hyprland foreign-toplevel capture via `grim -T <stableId>`.
if [ -n "$STABLE_ID" ] && command -v grim >/dev/null 2>&1; then
  TMP_F="$(mktemp --suffix=.png /tmp/ara-qa-shot-XXXXXX)"
  trap 'rm -f -- "$TMP_F"' EXIT
  if timeout 5 grim -T "$STABLE_ID" "$TMP_F" >/dev/null 2>&1 && [ -s "$TMP_F" ]; then
    printf 'grim-toplevel\n'
    base64 -w 0 "$TMP_F"
    printf '\n'
    exit 0
  fi
fi

echo "ERROR: Both cua-driver get_window_state and grim -T failed for pid=$WPID stableId=$STABLE_ID" >&2
exit 1
REMOTE_EOF
)"

    python3 - "$B64_OUT" "$TMP_PNG" "$OUT_PNG" <<'PY'
import base64, os, sys
raw_out, tmp_path, out_path = sys.argv[1:4]
lines = [ln.strip() for ln in raw_out.splitlines() if ln.strip()]
if len(lines) < 2:
    sys.stderr.write("ERROR: Empty screenshot payload from Omarchy\n")
    sys.exit(1)
png = base64.b64decode(lines[1])
if not png.startswith(b"\x89PNG\r\n\x1a\n") or len(png) < 200:
    sys.stderr.write(f"ERROR: Invalid PNG payload ({len(png)} bytes)\n")
    sys.exit(1)
with open(tmp_path, "wb") as f:
    f.write(png)
os.replace(tmp_path, out_path)
PY
    printf '%s\n' "$OUT_PNG"
    ;;

  stop)
    RUN_DIR="${1:?missing <run-dir>}"
    NAME="${2:-}"
    RUN_DIR="$(cd "$RUN_DIR" && pwd)"
    REMOVED_JSON="$(manifest_remove_windows "$RUN_DIR" "$NAME")"
    [ -n "$REMOVED_JSON" ] || exit 0
    python3 - "$REMOVED_JSON" "$OMARCHY_HOST" <<'PY'
import json, shlex, subprocess, sys
removed = json.loads(sys.argv[1])
default_host = sys.argv[2]
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=8"]

TEARDOWN_SCRIPT = r"""
set -euo pipefail
HSIG="$1"
ADDR="$2"
GPID="$3"
GTICKS="$4"
GLSTART="$5"
TMUX_SOCK="$6"
CUA_SOCK="$7"
CUA_PIDF="$8"
CPID="$9"
CTICKS="${10}"
CLSTART="${11}"
HEADLESS_OUT="${12}"
REMOTE_TMP="${13}"

export XDG_RUNTIME_DIR="/run/user/$(id -u)"
[ -n "$HSIG" ] && export HYPRLAND_INSTANCE_SIGNATURE="$HSIG"

kill_verified() {
  local pid="$1" ticks="$2" lstart="$3"
  [[ "$pid" =~ ^[0-9]+$ ]] && [ "$pid" -gt 1 ] || return 0
  [ -n "$ticks" ] || [ -n "$lstart" ] || return 0
  kill -0 "$pid" 2>/dev/null || return 0
  if [ -n "$ticks" ] && [ -r "/proc/$pid/stat" ]; then
    local live_ticks
    live_ticks="$(python3 - "/proc/$pid/stat" <<'STAT_PY'
import sys
s = open(sys.argv[1], "r", encoding="utf-8", errors="replace").read()
rp = s.rfind(")")
if rp != -1:
    f = s[rp + 2:].split()
    if len(f) > 19:
        print(f[19])
STAT_PY
)"
    [ "$live_ticks" = "$ticks" ] || return 0
  elif [ -n "$lstart" ]; then
    local live_lstart
    live_lstart="$(ps -o lstart= -p "$pid" 2>/dev/null | sed 's/^ *//;s/ *$//' || true)"
    [ "$live_lstart" = "$lstart" ] || return 0
  fi
  kill -TERM "$pid" 2>/dev/null || true
}

[ -n "$HSIG" ] && [ -n "$ADDR" ] && hyprctl dispatch closewindow "address:${ADDR}" >/dev/null 2>&1 || true
kill_verified "$GPID" "$GTICKS" "$GLSTART"
[ -n "$TMUX_SOCK" ] && tmux -L "$TMUX_SOCK" kill-server >/dev/null 2>&1 || true
if [ -n "$CUA_SOCK" ] && command -v cua-driver >/dev/null 2>&1; then
  cua-driver stop --socket "$CUA_SOCK" ${CUA_PIDF:+--pid-file "$CUA_PIDF"} >/dev/null 2>&1 || true
fi
kill_verified "$CPID" "$CTICKS" "$CLSTART"
if [ -n "$HSIG" ] && [[ "$HEADLESS_OUT" == HEADLESS-ARA-QA-* ]]; then
  hyprctl output remove "$HEADLESS_OUT" >/dev/null 2>&1 || true
fi
case "$REMOTE_TMP" in
  /tmp/ara-qa-*)
    case "$REMOTE_TMP" in
      *..*) ;;
      *) rm -rf -- "$REMOTE_TMP" 2>/dev/null || true ;;
    esac
    ;;
esac
"""

for w in removed:
    host = w.get("host") or default_host
    args = [
        str(w.get("hypr_sig") or ""),
        str(w.get("address") or ""),
        str(w.get("pid") or ""),
        str(w.get("pid_start_ticks") or ""),
        str(w.get("pid_lstart") or ""),
        str(w.get("tmux_socket") or ""),
        str(w.get("cua_sock") or ""),
        str(w.get("cua_pid_file") or ""),
        str(w.get("cua_pid") or ""),
        str(w.get("cua_pid_start_ticks") or ""),
        str(w.get("cua_pid_lstart") or ""),
        str(w.get("headless_output") or ""),
        str(w.get("remote_tmp") or ""),
    ]
    remote_cmd = "bash -s -- " + " ".join(shlex.quote(a) for a in args)
    subprocess.run(
        ["ssh", *SSH_OPTS, host, remote_cmd],
        input=TEARDOWN_SCRIPT.encode("utf-8"),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
PY
    ;;

  *)
    echo "usage: omarchy-cua.sh [--host <host>] check [--strict] | start <run-dir> <name> [...] | keys|type|shot|stop ..." >&2
    exit 2
    ;;
esac
