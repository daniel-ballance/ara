#!/usr/bin/env bash
# Inspect and prepare iOS Simulators on a remote macOS host for T3 Code device tools.
#
# Usage:
#   sim-host.sh [--host <ssh-alias>] check
#   sim-host.sh [--host <ssh-alias>] list [--json] [--all]
#   sim-host.sh [--host <ssh-alias>] udid <simulator-name|devices.json-id>
#   sim-host.sh [--host <ssh-alias>] ensure <udid|simulator-name|devices.json-id> [--boot]
#   sim-host.sh [--host <ssh-alias>] t3-status [<udid|simulator-name|devices.json-id>]
#   sim-host.sh [--host <ssh-alias>] t3-install <udid|simulator-name|devices.json-id>
#   sim-host.sh [--host <ssh-alias>] t3-rebuild [--keep-source]
#
# Env:
#   ARA_QA_SIM_HOST      SSH host alias for the macOS simulator host (default: dans-macbook-air)
#   ARA_T3_SIM_APP_PATH  Path to T3Code.app on the Mac host (default: ~/t3code-sim-build/T3Code.app)
#   ARA_T3_SIM_BUNDLE_ID Bundle ID of the local Simulator build (default: com.local.t3code.sim)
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
T3_APP_PATH="${ARA_T3_SIM_APP_PATH:-\$HOME/t3code-sim-build/T3Code.app}"
T3_BUNDLE_ID="${ARA_T3_SIM_BUNDLE_ID:-com.local.t3code.sim}"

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

  t3-status)
    TARGET="${1:-}"
    UDID=""
    if [ -n "$TARGET" ]; then
      UDID="$("$0" --host "$SIM_HOST" udid "$TARGET")"
    fi
    remote_json "zsh -lc '
      APP=\"${T3_APP_PATH}\"
      BUNDLE=\"${T3_BUNDLE_ID}\"
      echo \"=== Host disk ===\"
      df -h ~ | tail -n 1
      echo \"=== T3Code.app artifact ===\"
      if [ -d \"\$APP\" ]; then
        du -sh \"\$APP\"
        plutil -extract CFBundleIdentifier raw \"\$APP/Info.plist\" 2>/dev/null || true
        if otool -s __TEXT __entitlements \"\$APP/T3Code\" 2>/dev/null | grep -q \"Contents of\"; then
          echo \"entitlements=__TEXT,__entitlements present (Keychain OK)\"
        else
          echo \"entitlements=MISSING (Keychain will fail; run t3-rebuild)\"
        fi
      else
        echo \"MISSING: \$APP (run sim-host.sh t3-rebuild)\"
      fi
      if [ -n \"${UDID}\" ]; then
        echo \"=== Target simulator ${UDID} ===\"
        if xcrun simctl get_app_container \"${UDID}\" \"\$BUNDLE\" app >/dev/null 2>&1; then
          echo \"installed=yes (\$BUNDLE)\"
        else
          echo \"installed=no (\$BUNDLE)\"
        fi
      fi
    '"
    ;;

  t3-install)
    TARGET="${1:?usage: sim-host.sh t3-install <udid|simulator-name|devices.json-id>}"
    UDID="$("$0" --host "$SIM_HOST" udid "$TARGET")"
    remote_json "zsh -lc '
      set -euo pipefail
      APP=\"${T3_APP_PATH}\"
      if [ ! -d \"\$APP\" ]; then
        echo \"ERROR: T3Code.app not found at \$APP. Run sim-host.sh t3-rebuild first.\" >&2
        exit 1
      fi
      xcrun simctl install \"${UDID}\" \"\$APP\"
      echo \"Installed \$APP (${T3_BUNDLE_ID}) onto ${TARGET} (${UDID})\"
    '"
    ;;

  t3-rebuild)
    KEEP_SOURCE=0
    for arg in "$@"; do
      case "$arg" in
        --keep-source) KEEP_SOURCE=1 ;;
        *) echo "Unknown flag: $arg" >&2; exit 2 ;;
      esac
    done
    remote_json "zsh -lc '
      set -euo pipefail
      BUILD_ROOT=\"\$HOME/t3code-sim-build\"
      APP_OUT=\"${T3_APP_PATH}\"
      BUNDLE=\"${T3_BUNDLE_ID}\"
      mkdir -p \"\$BUILD_ROOT\"
      AVAIL_GB=\$(df -g ~ | awk \"NR==2 {print \\\$4}\")
      if [ \"\${AVAIL_GB:-0}\" -lt 10 ]; then
        echo \"ERROR: Only \${AVAIL_GB} GiB free on Mac host; need at least 10 GiB to compile T3Code.app.\" >&2
        exit 1
      fi
      if ! command -v pod >/dev/null 2>&1; then
        HOMEBREW_NO_AUTO_UPDATE=1 brew install cocoapods
      fi
      rm -rf \"\$BUILD_ROOT/t3code\" \"\$BUILD_ROOT/DerivedData\"
      git clone --depth 1 https://github.com/pingdotgg/t3code.git \"\$BUILD_ROOT/t3code\"
      cd \"\$BUILD_ROOT/t3code\"
      pnpm install --filter @t3tools/mobile... --frozen-lockfile
      cd apps/mobile
      export APP_VARIANT=production
      export EXPO_NO_GIT_STATUS=1
      export T3CODE_IOS_PERSONAL_TEAM=1
      export T3CODE_IOS_PERSONAL_TEAM_BUNDLE_ID=\"\$BUNDLE\"
      export NODE_ENV=production
      pnpm exec expo prebuild --clean --platform ios --no-install
      cd ios
      pod install --no-repo-update || pod install
      # Deliberately omit CODE_SIGNING_ALLOWED=NO so Xcode embeds __TEXT,__entitlements for Simulator Keychain.
      xcrun xcodebuild \
        -workspace T3Code.xcworkspace \
        -scheme T3Code \
        -configuration Release \
        -destination \"generic/platform=iOS Simulator\" \
        -derivedDataPath \"\$BUILD_ROOT/DerivedData\" \
        ARCHS=arm64 \
        ONLY_ACTIVE_ARCH=NO \
        build \
        > \"\$BUILD_ROOT/xcodebuild.log\" 2>&1 || {
          tail -n 60 \"\$BUILD_ROOT/xcodebuild.log\" >&2
          exit 1
        }
      rm -rf \"\$APP_OUT\"
      ditto \"\$BUILD_ROOT/DerivedData/Build/Products/Release-iphonesimulator/T3Code.app\" \"\$APP_OUT\"
      rm -rf \"\$BUILD_ROOT/DerivedData\" \"\$BUILD_ROOT/xcodebuild.log\"
      if [ \"${KEEP_SOURCE}\" -eq 0 ]; then
        rm -rf \"\$BUILD_ROOT/t3code\"
      fi
      du -sh \"\$APP_OUT\"
      df -h ~ | tail -n 1
    '"
    ;;

  *)
    echo "usage: sim-host.sh [--host <ssh-alias>] check | list [--json] [--all] | udid <target> | ensure <target> [--boot] | t3-status [<target>] | t3-install <target> | t3-rebuild [--keep-source]" >&2
    exit 2
    ;;
esac
