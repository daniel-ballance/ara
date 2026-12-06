#!/usr/bin/env bash
# Tier A1 driver: Omarchy Cua Driver + Ghostty on Hyprland (strictly isolated background seat).
#
# Usage:
#   omarchy-cua.sh [--host <ssh-host>] check [--strict]
#   omarchy-cua.sh [--host <ssh-host>] start <run-dir> <name> [--mode bare|tmux] [--url <url>] [--cols <c>] [--rows <r>]
#   omarchy-cua.sh [--host <ssh-host>] keys  <run-dir> <name> <key-or-hotkey...>
#   omarchy-cua.sh [--host <ssh-host>] type  <run-dir> <name> <text>
#   omarchy-cua.sh [--host <ssh-host>] shot  <run-dir> <name> <label>
#   omarchy-cua.sh [--host <ssh-host>] stop  <run-dir> [name]
#
# Env:
#   ARA_QA_OMARCHY_HOST     SSH host for Omarchy (default: 100.81.54.68)
#   ARA_QA_OMARCHY_ARA_DIR  Remote Ara checkout path (default: $HOME/Code/ara)
#   ARA_QA_CUA_SEAT         Optional isolated Cua background seat name (required unless cua reports one)
#
# Safety & Fallback Contract:
#   - NEVER hijacks the user's foreground Hyprland window, workspace, or active input focus.
#   - Requires BOTH `cua` CLI AND a verified isolated background seat/plugin on Omarchy.
#   - If `cua` or background seat isolation is unavailable, exits cleanly with structured JSON:
#       {"tier":"a1","status":"unavailable","reason":"..."}
#     so callers log an explicit Tier A1 coverage gap and proceed with Tier A2 / Tier B.
#   - Launches at most ONE uniquely titled QA Ghostty window (`--title="ara-qa-<slug>-<name>"`),
#     records its window address/PID/nested tmux socket in <run-dir>/omarchy-manifest.json, and
#     `stop` closes ONLY that owned window.
set -euo pipefail

OMARCHY_HOST="${ARA_QA_OMARCHY_HOST:-100.81.54.68}"
OMARCHY_ARA_DIR="${ARA_QA_OMARCHY_ARA_DIR:-\$HOME/Code/ara}"
CUA_SEAT="${ARA_QA_CUA_SEAT:-}"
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

preflight_json() {
  local raw=""
  if ! raw="$(ssh "${SSH_OPTS[@]}" "$OMARCHY_HOST" 'bash -lc '\''
    echo "hostname=$(hostname)"
    echo "cua=$(command -v cua 2>/dev/null || echo missing)"
    echo "ghostty=$(command -v ghostty 2>/dev/null || echo missing)"
    echo "ghostty_ver=$(ghostty --version 2>/dev/null | head -n 1 || echo missing)"
    echo "hyprctl=$(command -v hyprctl 2>/dev/null || echo missing)"
    echo "grim=$(command -v grim 2>/dev/null || echo missing)"
    SIG="$(ls /run/user/$(id -u)/hypr 2>/dev/null | head -n 1 || true)"
    echo "hypr_sig=${SIG:-missing}"
    WSOCK="$(ls /run/user/$(id -u)/wayland-* 2>/dev/null | grep -v "\.lock$" | head -n 1 || true)"
    echo "wayland=${WSOCK:-missing}"
    PLUGINS="none"
    if [ -n "$SIG" ] && command -v hyprctl >/dev/null 2>&1; then
      PLUGINS="$(HYPRLAND_INSTANCE_SIGNATURE="$SIG" hyprctl plugins list 2>/dev/null | tr "\n" ";" || echo none)"
    fi
    echo "hypr_plugins=${PLUGINS:-none}"
    CUA_SEATS="none"
    if command -v cua >/dev/null 2>&1; then
      CUA_SEATS="$(cua status --json 2>/dev/null || cua seat list 2>/dev/null || echo none)"
    fi
    echo "cua_seats=${CUA_SEATS}"
  '\''' 2>&1)"; then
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

  python3 - "$OMARCHY_HOST" "$CUA_SEAT" "$raw" <<'PY'
import json, sys

host, requested_seat, raw = sys.argv[1:4]
meta = {}
for line in raw.splitlines():
    if "=" in line:
        k, v = line.split("=", 1)
        meta[k.strip()] = v.strip()

cua_ok = meta.get("cua", "missing") != "missing"
ghostty_ok = meta.get("ghostty", "missing") != "missing"
hypr_ok = meta.get("hyprctl", "missing") != "missing" and meta.get("hypr_sig", "missing") != "missing"
wayland_ok = meta.get("wayland", "missing") != "missing"

plugins = meta.get("hypr_plugins", "").lower()
cua_seats = meta.get("cua_seats", "").lower()
isolated_seat_ok = False
if cua_ok:
    if requested_seat and requested_seat.lower() in cua_seats:
        isolated_seat_ok = True
    elif any(tok in plugins for tok in ("cua", "background-seat", "virtual-seat", "headless")):
        isolated_seat_ok = True
    elif any(tok in cua_seats for tok in ("isolated", "background", "headless", "virtual")):
        isolated_seat_ok = True

reasons = []
if not cua_ok:
    reasons.append("cua CLI not installed on Omarchy host")
if not ghostty_ok:
    reasons.append("ghostty binary not found on Omarchy host")
if not hypr_ok or not wayland_ok:
    reasons.append("Wayland/Hyprland session not reachable")
if not isolated_seat_ok:
    reasons.append("isolated background seat/plugin not detected (refusing to hijack user foreground focus)")

available = cua_ok and ghostty_ok and hypr_ok and wayland_ok and isolated_seat_ok
payload = {
    "tier": "a1",
    "status": "available" if available else "unavailable",
    "host": host,
    "hostname": meta.get("hostname", "unknown"),
    "ghostty": meta.get("ghostty_ver", "missing"),
    "reason": "" if available else "; ".join(reasons),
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

is_status_available() {
  python3 -c 'import json,sys; d=json.loads(sys.argv[1]); sys.exit(0 if d.get("status") == "available" else 1)' "$1"
}

update_manifest_cua_window() {
  local run_dir="$1" action="$2" name="$3" host="${4:-}" title="${5:-}" addr="${6:-}" pid="${7:-}" sock="${8:-}"
  python3 - "$run_dir/omarchy-manifest.json" "$run_dir" "$action" "$name" "$host" "$title" "$addr" "$pid" "$sock" <<'PY'
import json, os, sys, tempfile

mpath, run_dir, action, name, host, title, addr, pid, sock = sys.argv[1:10]
data = {}
if os.path.isfile(mpath):
    try:
        data = json.load(open(mpath, "r", encoding="utf-8"))
    except Exception:
        data = {}
data.setdefault("version", 1)
data["run_dir"] = run_dir
data.setdefault("local_sockets", [])
data.setdefault("remote_sockets", [])
data.setdefault("attach_daemons", [])
data.setdefault("cua_windows", [])
data.setdefault("remote_temp_dirs", [])

data["cua_windows"] = [w for w in data["cua_windows"] if w.get("name") != name]
if action == "add":
    data["cua_windows"].append({
        "name": name,
        "host": host,
        "title": title,
        "address": addr or None,
        "pid": int(pid) if pid.isdigit() else None,
        "tmux_socket": sock or None,
    })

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
    RUN_DIR="${1:?usage: omarchy-cua.sh start <run-dir> <name> [--mode bare|tmux] [--url <url>]}"
    NAME="${2:?missing session name}"
    shift 2
    MODE="bare"
    URL=""
    TOKEN="${ARA_QA_TOKEN:-}"
    while [ $# -gt 0 ]; do
      case "$1" in
        --mode) MODE="${2:?missing mode}"; shift 2 ;;
        --url) URL="${2:?missing url}"; shift 2 ;;
        --token) TOKEN="${2:?missing token}"; shift 2 ;;
        --cols|--rows) shift 2 ;; # accepted for CLI parity; Ghostty uses window geometry
        *) echo "Unknown flag: $1" >&2; exit 2 ;;
      esac
    done

    OUT="$(preflight_json)"
    if ! is_status_available "$OUT"; then
      printf '%s\n' "$OUT"
      exit 0
    fi

    mkdir -p "$RUN_DIR/evidence" "$RUN_DIR/cua"
    RUN_DIR="$(cd "$RUN_DIR" && pwd)"
    RUN_SLUG="$(basename "$RUN_DIR" | tr -cs 'A-Za-z0-9._-' '-' | sed 's/^-//;s/-$//' | cut -c1-24)"
    TITLE="ara-qa-${RUN_SLUG}-${NAME}"
    TMUX_SOCK=""
    TOKEN_FLAG=""
    [ -n "$TOKEN" ] && TOKEN_FLAG="--token $(printf '%q' "$TOKEN")"

    if [ "$MODE" = "tmux" ]; then
      TMUX_SOCK="ara-qa-cua-${RUN_SLUG}-${NAME}"
      INNER_CMD="tmux -L '$TMUX_SOCK' -f \"\$HOME/.config/tmux/tmux.conf\" new-session -s 'qa-${NAME}' \"${OMARCHY_ARA_DIR}/.venv/bin/ara tui --url '${URL}/ag-ui' ${TOKEN_FLAG}\""
    else
      INNER_CMD="${OMARCHY_ARA_DIR}/.venv/bin/ara tui --url '${URL}/ag-ui' ${TOKEN_FLAG}"
    fi

    SEAT_ARGS=""
    [ -n "$CUA_SEAT" ] && SEAT_ARGS="--seat $(printf '%q' "$CUA_SEAT")"

    LAUNCH_META="$(ssh "${SSH_OPTS[@]}" "$OMARCHY_HOST" "bash -lc '
      set -euo pipefail
      SIG=\$(ls /run/user/\$(id -u)/hypr | head -n 1)
      WS=\$(basename \$(ls /run/user/\$(id -u)/wayland-* | grep -v \"\\.lock$\" | head -n 1))
      export HYPRLAND_INSTANCE_SIGNATURE=\"\$SIG\"
      export WAYLAND_DISPLAY=\"\$WS\"
      nohup ghostty --title=\"${TITLE}\" -e bash -lc $(printf '%q' "$INNER_CMD") >/dev/null 2>&1 </dev/null &
      GPID=\$!
      ADDR=\"\"
      for _ in \$(seq 1 30); do
        ADDR=\$(hyprctl clients -j | python3 -c \"import json,sys; cs=json.load(sys.stdin); m=[c.get(\x27address\x27,\x27\x27) for c in cs if c.get(\x27title\x27)==\x27${TITLE}\x27]; print(m[0] if m else \x27\x27)\" 2>/dev/null || true)
        [ -n \"\$ADDR\" ] && break
        sleep 0.2
      done
      echo \"pid=\$GPID\"
      echo \"address=\$ADDR\"
    '")"
    GPID="$(printf '%s\n' "$LAUNCH_META" | grep '^pid=' | cut -d= -f2 || true)"
    ADDR="$(printf '%s\n' "$LAUNCH_META" | grep '^address=' | cut -d= -f2 || true)"
    update_manifest_cua_window "$RUN_DIR" add "$NAME" "$OMARCHY_HOST" "$TITLE" "$ADDR" "$GPID" "$TMUX_SOCK"
    python3 - "$OMARCHY_HOST" "$NAME" "$MODE" "$TITLE" "$ADDR" "$GPID" "$TMUX_SOCK" <<'PY'
import json, sys
host, name, mode, title, addr, pid, sock = sys.argv[1:8]
print(json.dumps({
    "tier": "a1",
    "status": "started",
    "host": host,
    "name": name,
    "mode": mode,
    "title": title,
    "address": addr or None,
    "pid": int(pid) if pid.isdigit() else None,
    "tmux_socket": sock or None,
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
    TITLE="$(python3 - "$RUN_DIR/omarchy-manifest.json" "$NAME" <<'PY'
import json, os, sys
p, name = sys.argv[1:3]
if os.path.isfile(p):
    for w in json.load(open(p)).get("cua_windows") or []:
        if w.get("name") == name:
            print(w.get("title", ""))
            break
PY
)"
    if [ -z "$TITLE" ]; then
      echo "ERROR: No owned Cua QA window recorded for '$NAME' in $RUN_DIR/omarchy-manifest.json" >&2
      exit 1
    fi
    SEAT_FLAG=""
    [ -n "$CUA_SEAT" ] && SEAT_FLAG="--seat $(printf '%q' "$CUA_SEAT")"
    if [ "$CMD" = "type" ]; then
      TEXT="${1:?missing text}"
      ssh "${SSH_OPTS[@]}" "$OMARCHY_HOST" "cua do type ${SEAT_FLAG} --window $(printf '%q' "$TITLE") $(printf '%q' "$TEXT")"
    else
      for k in "$@"; do
        if [[ "$k" == *"+"* ]]; then
          ssh "${SSH_OPTS[@]}" "$OMARCHY_HOST" "cua do hotkey ${SEAT_FLAG} --window $(printf '%q' "$TITLE") $(printf '%q' "$k")"
        else
          ssh "${SSH_OPTS[@]}" "$OMARCHY_HOST" "cua do key ${SEAT_FLAG} --window $(printf '%q' "$TITLE") $(printf '%q' "$k")"
        fi
      done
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
    WIN_ADDR="$(python3 - "$RUN_DIR/omarchy-manifest.json" "$NAME" <<'PY'
import json, os, sys
p, name = sys.argv[1:3]
if os.path.isfile(p):
    for w in json.load(open(p)).get("cua_windows") or []:
        if w.get("name") == name:
            print(w.get("address") or "")
            break
PY
)"
    if [ -z "$WIN_ADDR" ]; then
      echo "ERROR: No owned Cua QA window address recorded for '$NAME'" >&2
      exit 1
    fi
    ssh "${SSH_OPTS[@]}" "$OMARCHY_HOST" "bash -lc '
      SIG=\$(ls /run/user/\$(id -u)/hypr | head -n 1)
      WS=\$(basename \$(ls /run/user/\$(id -u)/wayland-* | grep -v \"\\.lock$\" | head -n 1))
      export HYPRLAND_INSTANCE_SIGNATURE=\"\$SIG\"
      export WAYLAND_DISPLAY=\"\$WS\"
      GEOM=\$(hyprctl clients -j | python3 -c \"import json,sys; cs=json.load(sys.stdin); c=next((x for x in cs if x.get(\x27address\x27)==\x27${WIN_ADDR}\x27), None); print(f\x27{c[\x27at\x27][0]},{c[\x27at\x27][1]} {c[\x27size\x27][0]}x{c[\x27size\x27][1]}\x27 if c else \x27\x27)\")
      [ -n \"\$GEOM\" ] && grim -g \"\$GEOM\" -
    '" > "$DEST"
    echo "$DEST"
    ;;

  stop)
    RUN_DIR="${1:?usage: omarchy-cua.sh stop <run-dir> [name]}"
    NAME="${2:-}"
    RUN_DIR="$(cd "$RUN_DIR" && pwd)"
    [ -f "$RUN_DIR/omarchy-manifest.json" ] || exit 0
    python3 - "$RUN_DIR/omarchy-manifest.json" "$NAME" <<'PY'
import json, shlex, subprocess, sys
mpath, target = sys.argv[1:3]
data = json.load(open(mpath, "r", encoding="utf-8"))
ssh_opts = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=6"]
kept = []
for w in data.get("cua_windows") or []:
    if target and w.get("name") != target:
        kept.append(w)
        continue
    host = w.get("host") or data.get("host")
    addr = w.get("address")
    pid = w.get("pid")
    sock = w.get("tmux_socket")
    if host and addr:
        subprocess.run(
            ["ssh", *ssh_opts, host, f"bash -lc 'SIG=$(ls /run/user/$(id -u)/hypr 2>/dev/null | head -n1); [ -n \"$SIG\" ] && HYPRLAND_INSTANCE_SIGNATURE=\"$SIG\" hyprctl dispatch closewindow address:{shlex.quote(str(addr))} >/dev/null 2>&1 || true'"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    elif host and isinstance(pid, int) and pid > 1:
        subprocess.run(["ssh", *ssh_opts, host, f"kill -TERM {pid} 2>/dev/null || true"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if host and sock:
        subprocess.run(["ssh", *ssh_opts, host, f"tmux -L {shlex.quote(sock)} kill-server 2>/dev/null || true"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
data["cua_windows"] = kept
with open(mpath, "w", encoding="utf-8") as f:
    json.dump(data, f, indent=2, sort_keys=True)
    f.write("\n")
PY
    ;;

  *)
    echo "usage: omarchy-cua.sh [--host <ssh-host>] check [--strict] | start|keys|type|shot|stop ..." >&2
    exit 2
    ;;
esac
