#!/usr/bin/env bash
# Inspect and prepare iOS Simulators on a remote macOS host for T3 Code device tools.
#
# Usage:
#   sim-host.sh [--host <ssh-alias>] check
#   sim-host.sh [--host <ssh-alias>] list [--json] [--all]
#   sim-host.sh [--host <ssh-alias>] udid <simulator-name|devices.json-id>
#   sim-host.sh [--host <ssh-alias>] ensure <udid|simulator-name|devices.json-id> [--boot]
#
# Env:
#   ARA_QA_SIM_HOST   SSH host alias for the macOS simulator host (default: dans-macbook-air)
#
# Notes:
#   - T3 Code's `device_list` only lists simulators that have been booted at least once
#     (simctl sets `lastUsedAt`). `ensure` boots a never-booted simulator once and waits for
#     `bootstatus -b` so T3 discovers it, without touching any other simulator.
#   - Never use simctl/ssh to drive UI; once T3 lists the simulator, open it via T3 `device_open`
#     and drive it exclusively with the returned `agent-device` command.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
DEVICES_JSON="$HERE/devices.json"
SIM_HOST="${ARA_QA_SIM_HOST:-dans-macbook-air}"

while [ $# -gt 0 ]; do
  case "$1" in
    --host)
      SIM_HOST="${2:?missing value for --host}"
      shift 2
      ;;
    -h|--help)
      sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      break
      ;;
  esac
done

CMD="${1:-}"
shift || true

SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=8)

remote_json() {
  ssh "${SSH_OPTS[@]}" "$SIM_HOST" "$@"
}

case "$CMD" in
  check)
    if ! INFO="$(remote_json '
      set -e
      echo "host=$(hostname)"
      echo "arch=$(uname -m)"
      echo "macos=$(sw_vers -productVersion)"
      echo "xcode=$(xcodebuild -version 2>/dev/null | head -n 1 || echo missing)"
      xcrun simctl list runtimes available -j
    ' 2>&1)"; then
      echo "ERROR: Cannot reach macOS simulator host '$SIM_HOST' via ssh (BatchMode=yes)." >&2
      echo "$INFO" >&2
      exit 1
    fi
    python3 - "$SIM_HOST" "$INFO" <<'PY'
import json, sys

host = sys.argv[1]
raw = sys.argv[2]
idx = raw.find("{")
if idx < 0:
    print(f"ERROR: Could not parse simctl runtimes output from {host}", file=sys.stderr)
    sys.exit(1)
header = raw[:idx].strip().splitlines()
meta = dict(line.split("=", 1) for line in header if "=" in line)
data = json.loads(raw[idx:])
ios_runtimes = [
    r for r in data.get("runtimes", [])
    if r.get("isAvailable", True) and (
        "iOS" in r.get("name", "") or "iOS" in r.get("identifier", "")
    )
]
print(f"sim_host={host} ({meta.get('host', '?')}, macOS {meta.get('macos', '?')} {meta.get('arch', '?')}, {meta.get('xcode', '?')})")
if not ios_runtimes:
    print("ERROR: No available iOS Simulator runtimes found on host.", file=sys.stderr)
    sys.exit(1)
for r in ios_runtimes:
    print(f"runtime: {r.get('name')} ({r.get('identifier')}, build {r.get('buildversion', '?')})")
PY
    ;;

  list)
    AS_JSON=0
    INCLUDE_ALL=0
    for arg in "$@"; do
      case "$arg" in
        --json) AS_JSON=1 ;;
        --all) INCLUDE_ALL=1 ;;
        *) echo "Unknown flag: $arg" >&2; exit 2 ;;
      esac
    done
    RAW="$(remote_json 'xcrun simctl list devices available -j')"
    python3 - "$RAW" "$AS_JSON" "$INCLUDE_ALL" <<'PY'
import json, sys

data = json.loads(sys.argv[1])
as_json = sys.argv[2] == "1"
include_all = sys.argv[3] == "1"

rows = []
for runtime_id, devs in sorted(data.get("devices", {}).items()):
    is_ios = ".iOS-" in runtime_id or "SimRuntime.iOS" in runtime_id
    if not include_all and not is_ios:
        continue
    rt_short = runtime_id.split(".SimRuntime.")[-1].replace("-", ".")
    for d in devs:
        if not d.get("isAvailable", True):
            continue
        last_used = d.get("lastUsedAt")
        rows.append({
            "udid": d["udid"],
            "name": d["name"],
            "state": d.get("state", "Unknown"),
            "t3Visible": bool(last_used),
            "lastUsedAt": last_used,
            "runtime": rt_short,
            "deviceType": d.get("deviceTypeIdentifier", ""),
        })

rows.sort(key=lambda r: (r["name"], r["runtime"]))
if as_json:
    print(json.dumps(rows, indent=2))
else:
    print(f"{'UDID':36s}  {'STATE':8s}  {'T3_LIST':12s}  {'RUNTIME':18s}  NAME")
    for r in rows:
        vis = "yes" if r["t3Visible"] else "never-booted"
        print(f"{r['udid']:36s}  {r['state']:8s}  {vis:12s}  {r['runtime']:18s}  {r['name']}")
PY
    ;;

  udid|ensure)
    TARGET="${1:?usage: sim-host.sh $CMD <udid|simulator-name|devices.json-id> [--boot]}"
    shift || true
    FORCE_BOOT=0
    for arg in "$@"; do
      case "$arg" in
        --boot) FORCE_BOOT=1 ;;
        *) echo "Unknown flag: $arg" >&2; exit 2 ;;
      esac
    done

    RAW="$(remote_json 'xcrun simctl list devices available -j')"
    RESOLVED="$(python3 - "$RAW" "$DEVICES_JSON" "$TARGET" <<'PY'
import json, os, sys

data = json.loads(sys.argv[1])
devices_path = sys.argv[2]
target = sys.argv[3].strip()

# Map devices.json id -> exact simulator name when applicable.
sim_name = target
if os.path.isfile(devices_path):
    with open(devices_path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    for d in cfg.get("devices", []):
        if d.get("id") == target:
            if not d.get("simulator"):
                print(f"ERROR: devices.json entry '{target}' has no iOS simulator.", file=sys.stderr)
                sys.exit(1)
            sim_name = d["simulator"]
            break

matches = []
for runtime_id, devs in data.get("devices", {}).items():
    if ".iOS-" not in runtime_id and "SimRuntime.iOS" not in runtime_id:
        continue
    for d in devs:
        if not d.get("isAvailable", True):
            continue
        if d["udid"].lower() == target.lower() or d["name"] == sim_name or d["name"].lower() == sim_name.lower():
            matches.append({
                "udid": d["udid"],
                "name": d["name"],
                "state": d.get("state", "Unknown"),
                "t3Visible": bool(d.get("lastUsedAt")),
                "runtime": runtime_id.split(".SimRuntime.")[-1],
            })

if not matches:
    print(f"ERROR: No available iOS simulator matched '{target}' (resolved name: '{sim_name}').", file=sys.stderr)
    print("Run `sim-host.sh list` to see installed simulators.", file=sys.stderr)
    sys.exit(1)

if len(matches) > 1:
    # Prefer exact case match, then newest runtime.
    exact = [m for m in matches if m["name"] == sim_name or m["udid"].lower() == target.lower()]
    if exact:
        matches = exact
    matches.sort(key=lambda m: m["runtime"], reverse=True)
    if len(matches) > 1:
        print(f"WARNING: Multiple runtimes matched '{target}'; picking {matches[0]['name']} ({matches[0]['runtime']}, {matches[0]['udid']}).", file=sys.stderr)

m = matches[0]
print(f"{m['udid']}\t{m['state']}\t{'yes' if m['t3Visible'] else 'no'}\t{m['name']}")
PY
)"
    IFS=$'\t' read -r UDID STATE T3_VIS NAME <<<"$RESOLVED"

    if [ "$CMD" = "udid" ]; then
      echo "$UDID"
      exit 0
    fi

    if [ "$T3_VIS" = "no" ]; then
      echo "Simulator '$NAME' ($UDID) has never been booted; booting once so T3 device_list discovers it (first boot may take 1-2 min)..." >&2
      remote_json "xcrun simctl boot '$UDID' 2>/dev/null || true; xcrun simctl bootstatus '$UDID' -b" >&2
      echo -e "${UDID}\tBooted\tyes\t${NAME}"
      echo "Ready: call T3 device_list, then device_open for $UDID (and device_close with shutdown=true when done)." >&2
    elif [ "$FORCE_BOOT" = "1" ] && [ "$STATE" != "Booted" ]; then
      echo "Booting simulator '$NAME' ($UDID)..." >&2
      remote_json "xcrun simctl boot '$UDID' 2>/dev/null || true; xcrun simctl bootstatus '$UDID' -b" >&2
      echo -e "${UDID}\tBooted\tyes\t${NAME}"
    else
      echo -e "${UDID}\t${STATE}\tyes\t${NAME}"
      echo "Already discoverable by T3 device_list (state: $STATE). Call device_open for $UDID (or pass --boot to pre-boot)." >&2
    fi
    ;;

  *)
    echo "usage: sim-host.sh [--host <ssh-alias>] check | list [--json] [--all] | udid <target> | ensure <target> [--boot]" >&2
    exit 2
    ;;
esac
