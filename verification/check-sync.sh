#!/usr/bin/env bash
# Check whether files covered by .agents/skills/formal-verify-*/SKILL.md have changed
# since each skill's recorded sync commit.
#
# Usage:
#   ./verification/check-sync.sh [--json] [--warn-only]
#
# Exit codes:
#   0  All formal-verify-* skills are in sync with HEAD and working tree (or --warn-only).
#   1  One or more covered source files changed since their skill's sync commit.
#   2  Usage, git, or skill parsing error.
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel)"
exec python3 - "$ROOT" "$@" <<'PY'
import json
import os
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

skills_dir = root / ".agents" / "skills"
skill_files = sorted(skills_dir.glob("formal-verify-*/SKILL.md"))
if not skill_files:
    print("No formal-verify-*/SKILL.md files found.", file=sys.stderr)
    sys.exit(2)

SYNC_RE = re.compile(r"Synced to commit\s+`([0-9a-f]{7,40})`")
LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#]+)(?:#[^)]*)?\)")
SOURCE_PREFIXES = ("ara-core/src/", "ara-tui/src/", "ara-mcp/src/", "ara-web/src/", "ara-ui/src/", "ara-app/src/")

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

for skill_md in skill_files:
    skill_name = skill_md.parent.name
    text = skill_md.read_text(encoding="utf-8")

    # Isolate the "## Coverage and synchronization" section
    m_sec = re.search(r"^##\s+Coverage and synchronization\b.*?(?=^##\s+|\Z)", text, re.M | re.S)
    section = m_sec.group(0) if m_sec else text

    m_sync = SYNC_RE.search(section)
    if not m_sync:
        results.append({
            "skill": skill_name,
            "status": "error",
            "error": "Missing 'Synced to commit `<sha>`' in Coverage and synchronization section",
        })
        any_error = True
        continue

    sync_commit = m_sync.group(1)
    # Resolve covered source files referenced in the coverage section
    covered: list[str] = []
    seen: set[str] = set()
    for raw_target in LINK_RE.findall(section):
        if raw_target.startswith(("http://", "https://", "mailto:")):
            continue
        resolved = (skill_md.parent / raw_target).resolve()
        try:
            rel = resolved.relative_to(root).as_posix()
        except ValueError:
            continue
        if not rel.startswith(SOURCE_PREFIXES):
            continue
        if "/tests/" in f"/{rel}" or rel.endswith((".test.ts", ".test.js", ".spec.ts")):
            continue
        if rel not in seen:
            seen.add(rel)
            covered.append(rel)

    if not covered:
        results.append({
            "skill": skill_name,
            "sync_commit": sync_commit,
            "status": "error",
            "error": "No covered source files found in Coverage and synchronization section",
        })
        any_error = True
        continue

    # Verify commit exists
    check_rev = subprocess.run(
        ["git", "-C", str(root), "cat-file", "-e", f"{sync_commit}^{{commit}}"],
        capture_output=True,
    )
    if check_rev.returncode != 0:
        results.append({
            "skill": skill_name,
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
        "skill": skill_name,
        "sync_commit": sync_commit[:12],
        "covered": covered,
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
            print(f"[{tag}] {r['skill']:28s} sync={r['sync_commit']} ({len(r['covered'])} covered files)")
        elif r["status"] == "drifted":
            dirty_note = f", {len(r['changed_working_tree'])} dirty" if r["changed_working_tree"] else ""
            print(
                f"[{tag}] {r['skill']:28s} sync={r['sync_commit']} "
                f"({r['commits_since_sync']} commits{dirty_note}): {', '.join(r['changed'])}"
            )
        else:
            print(f"[{tag}] {r['skill']:28s} {r['error']}")
    if any_drift:
        print("\nRun `maintain-formal-verification-skill` for each DRIFTED skill before shipping.")

if any_error:
    sys.exit(2)
if any_drift and not warn_only:
    sys.exit(1)
sys.exit(0)
PY
