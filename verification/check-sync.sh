#!/usr/bin/env bash
# Check whether source files tracked in verification/manifest.json have changed
# since each area's recorded sync commit.
#
# Usage:
#   ./verification/check-sync.sh [--json] [--warn-only]
#
# Exit codes:
#   0  All verified areas are in sync with HEAD and working tree (or --warn-only).
#   1  One or more covered source files changed since their area's sync commit.
#   2  Usage, git, or manifest parsing error.
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel)"
exec python3 - "$ROOT" "$@" <<'PY'
import json
import re
import subprocess
import sys
from pathlib import Path

root = Path(sys.argv[1])
args = sys.argv[2:]
as_json = False
warn_only = False
for a in args:
    if a == "--json":
        as_json = True
    elif a == "--warn-only":
        warn_only = True
    elif a in ("-h", "--help"):
        print("Usage: ./verification/check-sync.sh [--json] [--warn-only]")
        sys.exit(0)
    else:
        print(f"Unknown option: {a}", file=sys.stderr)
        sys.exit(2)

manifest_path = root / "verification" / "manifest.json"
if not manifest_path.is_file():
    print(f"Missing {manifest_path}", file=sys.stderr)
    sys.exit(2)

try:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
except (OSError, json.JSONDecodeError) as exc:
    print(f"Invalid verification/manifest.json: {exc}", file=sys.stderr)
    sys.exit(2)

areas = manifest.get("areas")
if not isinstance(areas, list) or not areas:
    print("verification/manifest.json must contain a non-empty 'areas' list.", file=sys.stderr)
    sys.exit(2)

COMMIT_RE = re.compile(r"^[0-9a-f]{7,40}$")
SOURCE_PREFIXES = (
    "ara-core/src/",
    "ara-tui/src/",
    "ara-mcp/src/",
    "ara-web/src/",
    "ara-ui/src/",
    "ara-app/src/",
)


def git(*cmd: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(root), *cmd],
        text=True,
        capture_output=True,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"git {' '.join(cmd)} failed: {res.stderr.strip()}")
    return res.stdout


results = []
any_drift = False
any_error = False

for entry in areas:
    area_name = entry.get("name", "<unnamed>")
    sync_commit = entry.get("sync_commit", "")
    covered = entry.get("covered", [])
    commands = entry.get("commands", [])

    if not isinstance(area_name, str) or not area_name:
        results.append({"area": "<unnamed>", "status": "error", "error": "Missing area name"})
        any_error = True
        continue

    if not isinstance(sync_commit, str) or not COMMIT_RE.match(sync_commit):
        results.append({
            "area": area_name,
            "status": "error",
            "error": f"Invalid sync_commit {sync_commit!r}",
        })
        any_error = True
        continue

    if not isinstance(covered, list) or not covered:
        results.append({
            "area": area_name,
            "sync_commit": sync_commit,
            "status": "error",
            "error": "No covered source files listed",
        })
        any_error = True
        continue

    bad_paths = [
        p for p in covered
        if not isinstance(p, str)
        or not p.startswith(SOURCE_PREFIXES)
        or not (root / p).is_file()
    ]
    if bad_paths:
        results.append({
            "area": area_name,
            "sync_commit": sync_commit,
            "status": "error",
            "error": f"Invalid or missing covered files: {', '.join(map(str, bad_paths))}",
        })
        any_error = True
        continue

    check_rev = subprocess.run(
        ["git", "-C", str(root), "cat-file", "-e", f"{sync_commit}^{{commit}}"],
        capture_output=True,
    )
    if check_rev.returncode != 0:
        results.append({
            "area": area_name,
            "sync_commit": sync_commit,
            "covered": covered,
            "status": "error",
            "error": f"Sync commit {sync_commit} not found in git history",
        })
        any_error = True
        continue

    committed_changes = [
        line.strip()
        for line in git("diff", "--name-only", f"{sync_commit}..HEAD", "--", *covered).splitlines()
        if line.strip()
    ]
    dirty_changes = [
        line[3:].strip().split(" -> ")[-1]
        for line in git("status", "--porcelain", "--", *covered).splitlines()
        if line.strip()
    ]
    changed = sorted(set(committed_changes) | set(dirty_changes))

    commit_count = 0
    if committed_changes:
        log_out = git("rev-list", "--count", f"{sync_commit}..HEAD", "--", *covered).strip()
        commit_count = int(log_out or "0")

    status = "drifted" if changed else "in_sync"
    if changed:
        any_drift = True

    results.append({
        "area": area_name,
        "skill": f"formal-verify-{area_name}",
        "sync_commit": sync_commit[:12],
        "covered": covered,
        "commands": commands,
        "status": status,
        "commits_since_sync": commit_count,
        "changed_committed": committed_changes,
        "changed_working_tree": dirty_changes,
        "changed": changed,
    })

if as_json:
    print(json.dumps({"results": results, "in_sync": not any_drift and not any_error}, indent=2))
else:
    for r in results:
        tag = {
            "in_sync": "IN SYNC ",
            "drifted": "DRIFTED ",
            "error":   "ERROR   ",
        }[r["status"]]
        if r["status"] == "in_sync":
            print(f"[{tag}] {r['area']:20s} sync={r['sync_commit']} ({len(r['covered'])} covered files)")
        elif r["status"] == "drifted":
            dirty_note = f", {len(r['changed_working_tree'])} dirty" if r["changed_working_tree"] else ""
            print(
                f"[{tag}] {r['area']:20s} sync={r['sync_commit']} "
                f"({r['commits_since_sync']} commits{dirty_note}): {', '.join(r['changed'])}"
            )
            for cmd in r.get("commands", []):
                print(f"           verify: {cmd}")
        else:
            print(f"[{tag}] {r['area']:20s} {r['error']}")
    if any_drift:
        print(
            "\nReconcile TLA+ models/property tests for each DRIFTED area, rerun the commands above, "
            "and update sync_commit in verification/manifest.json."
        )

if any_error:
    sys.exit(2)
if any_drift and not warn_only:
    sys.exit(1)
sys.exit(0)
PY
