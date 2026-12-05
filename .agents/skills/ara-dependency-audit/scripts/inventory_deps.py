#!/usr/bin/env python3
"""Read-only dependency inventory & latest-GA checker for the Ara monorepo.

Inspects:
  - Python workspace manifests (`pyproject.toml`, `ara-*/pyproject.toml`) + `uv.lock`
  - Web client manifest (`ara-web/package.json`) + `ara-web/package-lock.json`
  - PyPI & npm latest GA versions, release dates, and peer/requires_dist metadata
  - `uv lock --upgrade --dry-run` resolver output (warnings, downgrades, removals)
  - Live `SHIM(` annotations across Ara packages

Strictly read-only: never modifies workspace files, lockfiles, or virtualenvs.
Uses only Python stdlib so it runs fast with zero extra installs.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import subprocess
import sys
import tomllib
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

USER_AGENT = "ara-dependency-audit/1.0"
PRERELEASE_RE = re.compile(r"(a|b|rc|alpha|beta|dev)\d*", re.IGNORECASE)
REQ_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")

# Key transitive Python packages worth tracking alongside direct dependencies.
KEY_TRANSITIVE_PY = [
    ("anthropic", "transitive (pydantic-ai-slim[anthropic])"),
    ("google-genai", "transitive (pydantic-ai-slim[google])"),
    ("mcp", "transitive (pydantic-ai-slim[mcp] / fastmcp)"),
    ("fastmcp-tasks", "transitive (fastmcp[tasks])"),
    ("fastmcp-events", "transitive (fastmcp[events])"),
    ("genai-prices", "transitive (pydantic-ai-slim)"),
    ("pydantic-core", "transitive (pydantic)"),
    ("pydantic-monty", "transitive (code-mode)"),
    ("cryptography", "transitive (auth / TLS)"),
]

KEY_DEP_KEYWORDS = (
    "pydantic",
    "google-genai",
    "anthropic",
    "openai",
    "httpx",
    "mcp",
    "ag-ui",
    "starlette",
    "fastmcp",
    "monty",
    "genai-prices",
)


def normalize_py_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_ga_tuple(version: str) -> tuple[int, ...] | None:
    if PRERELEASE_RE.search(version):
        return None
    parts: list[int] = []
    for piece in re.split(r"[._-]", version):
        match = re.match(r"^(\d+)", piece)
        if not match:
            return None
        parts.append(int(match.group(1)))
    return tuple(parts) if parts else None


def fetch_json(url: str, timeout: float = 15.0) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def find_repo_root(start: Path | None = None) -> Path:
    cur = (start or Path.cwd()).resolve()
    for candidate in (cur, *cur.parents):
        if (candidate / "pyproject.toml").exists() and (candidate / "ara-core").is_dir():
            return candidate
    raise SystemExit("Could not locate Ara repository root (expected pyproject.toml + ara-core/).")


def collect_python_specs(root: Path) -> list[dict[str, Any]]:
    """Collect direct Python specs from root + workspace member pyproject.toml files."""
    by_pkg: dict[str, dict[str, Any]] = {}

    def record(raw_req: str, scope: str) -> None:
        m = REQ_NAME_RE.match(raw_req)
        if not m:
            return
        name = normalize_py_name(m.group(1))
        if name in {"ara-core", "ara-tui", "ara-mcp"}:
            return
        spec = raw_req[m.end() :].strip()
        if spec.startswith("["):
            bracket_end = spec.find("]")
            if bracket_end != -1:
                spec = spec[bracket_end + 1 :].strip()
        entry = by_pkg.setdefault(name, {"name": name, "specs": [], "scopes": [], "transitive": False})
        if spec and spec not in entry["specs"]:
            entry["specs"].append(spec)
        if scope not in entry["scopes"]:
            entry["scopes"].append(scope)

    root_toml = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    for group_name, reqs in root_toml.get("dependency-groups", {}).items():
        for req in reqs:
            if isinstance(req, str):
                record(req, f"root[{group_name}]")

    members = root_toml.get("tool", {}).get("uv", {}).get("workspace", {}).get("members", [])
    for member in members:
        member_toml = tomllib.loads((root / member / "pyproject.toml").read_text(encoding="utf-8"))
        project = member_toml.get("project", {})
        for req in project.get("dependencies", []):
            record(req, member)
        for extra_name, reqs in project.get("optional-dependencies", {}).items():
            for req in reqs:
                record(req, f"{member}[{extra_name}]")
        for req in member_toml.get("build-system", {}).get("requires", []):
            record(req, "build-system")

    for pkg_name, scope in KEY_TRANSITIVE_PY:
        norm = normalize_py_name(pkg_name)
        if norm not in by_pkg:
            by_pkg[norm] = {
                "name": norm,
                "specs": ["transitive"],
                "scopes": [scope],
                "transitive": True,
            }

    return sorted(by_pkg.values(), key=lambda x: (x["transitive"], x["name"]))


def parse_uv_lock(root: Path) -> dict[str, str]:
    lock_path = root / "uv.lock"
    if not lock_path.exists():
        return {}
    lock_data = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    return {
        normalize_py_name(pkg["name"]): str(pkg.get("version", ""))
        for pkg in lock_data.get("package", [])
        if "name" in pkg
    }


def query_pypi_package(item: dict[str, Any], locked_version: str | None) -> dict[str, Any]:
    name = item["name"]
    result = {
        "name": name,
        "locked": locked_version,
        "specs": " / ".join(item["specs"]) if item["specs"] else "",
        "scopes": ", ".join(item["scopes"]),
        "transitive": item["transitive"],
        "latest_ga": None,
        "latest_ga_date": None,
        "info_version": None,
        "outdated": False,
        "requires_python": None,
        "notable_requires_dist": [],
        "error": None,
    }
    try:
        data = fetch_json(f"https://pypi.org/pypi/{name}/json")
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc)
        return result

    info = data.get("info", {})
    result["info_version"] = info.get("version")
    releases = data.get("releases", {})

    ga_versions: list[tuple[tuple[int, ...], str]] = []
    for ver, files in releases.items():
        if not files or all(f.get("yanked") for f in files):
            continue
        parsed = parse_ga_tuple(ver)
        if parsed is not None:
            ga_versions.append((parsed, ver))
    ga_versions.sort()

    if ga_versions:
        latest_ga = ga_versions[-1][1]
        result["latest_ga"] = latest_ga
        files = releases.get(latest_ga) or []
        if files:
            result["latest_ga_date"] = str(files[0].get("upload_time_iso_8601", ""))[:10]
        if locked_version and locked_version != latest_ga:
            locked_tuple = parse_ga_tuple(locked_version)
            result["outdated"] = locked_tuple is None or locked_tuple < ga_versions[-1][0]

        if result["outdated"]:
            try:
                ver_data = fetch_json(f"https://pypi.org/pypi/{name}/{latest_ga}/json")
                ver_info = ver_data.get("info", {})
                result["requires_python"] = ver_info.get("requires_python")
                result["notable_requires_dist"] = [
                    d
                    for d in (ver_info.get("requires_dist") or [])
                    if any(k in d.lower() for k in KEY_DEP_KEYWORDS)
                ]
            except Exception:  # noqa: BLE001
                pass

    return result


def collect_web_specs(root: Path) -> tuple[list[dict[str, Any]], dict[str, str]]:
    web_dir = root / "ara-web"
    pkg_path = web_dir / "package.json"
    if not pkg_path.exists():
        return [], {}
    pkg_json = json.loads(pkg_path.read_text(encoding="utf-8"))

    locked: dict[str, str] = {}
    lock_path = web_dir / "package-lock.json"
    if lock_path.exists():
        lock_json = json.loads(lock_path.read_text(encoding="utf-8"))
        for k, v in lock_json.get("packages", {}).items():
            if k.startswith("node_modules/"):
                dep_name = k[len("node_modules/") :]
                if "node_modules/" not in dep_name and isinstance(v, dict) and "version" in v:
                    locked[dep_name] = str(v["version"])

    specs: list[dict[str, Any]] = []
    for section, scope in (("dependencies", "dep"), ("devDependencies", "devDep")):
        for name, spec in pkg_json.get(section, {}).items():
            specs.append({"name": name, "spec": spec, "scope": scope})
    return specs, locked


def query_npm_package(item: dict[str, Any], locked_version: str | None) -> dict[str, Any]:
    name = item["name"]
    result: dict[str, Any] = {
        "name": name,
        "spec": item["spec"],
        "scope": item["scope"],
        "locked": locked_version,
        "latest_ga": None,
        "latest_ga_date": None,
        "outdated": False,
        "engines": None,
        "peer_dependencies": None,
        "prev_major_ga": None,
        "error": None,
    }
    try:
        data = fetch_json(f"https://registry.npmjs.org/{name}")
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc)
        return result

    latest = (data.get("dist-tags") or {}).get("latest")
    result["latest_ga"] = latest
    if latest:
        result["latest_ga_date"] = str((data.get("time") or {}).get(latest, ""))[:10]
        latest_meta = (data.get("versions") or {}).get(latest) or {}
        result["engines"] = latest_meta.get("engines")
        result["peer_dependencies"] = latest_meta.get("peerDependencies")

        if locked_version and locked_version != latest:
            locked_t = parse_ga_tuple(locked_version)
            latest_t = parse_ga_tuple(latest)
            result["outdated"] = locked_t is None or latest_t is None or locked_t < latest_t

            # If jumping >=2 major versions, also report latest GA on (latest_major - 1).
            if locked_t and latest_t and latest_t[0] - locked_t[0] >= 2:
                prev_major = latest_t[0] - 1
                prev_candidates = [
                    (parse_ga_tuple(v), v)
                    for v in (data.get("versions") or {})
                    if "-" not in v and v.startswith(f"{prev_major}.")
                ]
                prev_candidates = [(t, v) for t, v in prev_candidates if t is not None]
                if prev_candidates:
                    prev_candidates.sort()
                    result["prev_major_ga"] = prev_candidates[-1][1]

    return result


def query_osv_vulnerabilities(
    py_locked: dict[str, str],
    npm_locked: dict[str, str],
) -> dict[str, Any]:
    """Query OSV.dev batch API for known vulnerabilities across all locked Python & npm packages."""
    queries: list[dict[str, Any]] = []
    meta: list[tuple[str, str, str]] = []  # (ecosystem, name, version)

    for name, ver in sorted(py_locked.items()):
        if ver:
            queries.append({"package": {"name": name, "ecosystem": "PyPI"}, "version": ver})
            meta.append(("PyPI", name, ver))
    for name, ver in sorted(npm_locked.items()):
        if ver:
            queries.append({"package": {"name": name, "ecosystem": "npm"}, "version": ver})
            meta.append(("npm", name, ver))

    if not queries:
        return {"scanned": 0, "vulnerabilities": [], "error": None}

    hits: list[tuple[str, str, str, str]] = []  # (ecosystem, pkg, ver, vuln_id)
    try:
        for i in range(0, len(queries), 500):
            batch_q = queries[i : i + 500]
            batch_m = meta[i : i + 500]
            req = urllib.request.Request(
                "https://api.osv.dev/v1/querybatch",
                data=json.dumps({"queries": batch_q}).encode("utf-8"),
                headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
            )
            with urllib.request.urlopen(req, timeout=20.0) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            for m, item in zip(batch_m, body.get("results") or []):
                for vuln in item.get("vulns") or []:
                    vid = vuln.get("id")
                    if vid:
                        hits.append((m[0], m[1], m[2], vid))
    except Exception as exc:  # noqa: BLE001
        return {"scanned": len(queries), "vulnerabilities": [], "error": str(exc)}

    # Enrich unique vulnerability IDs with summary, severity, and fixed version
    unique_ids = sorted({h[3] for h in hits})
    details: dict[str, dict[str, Any]] = {}

    def fetch_vuln(vid: str) -> tuple[str, dict[str, Any]]:
        try:
            data = fetch_json(f"https://api.osv.dev/v1/vulns/{vid}", timeout=10.0)
            aliases = data.get("aliases") or []
            fixed: list[str] = []
            for aff in data.get("affected") or []:
                for rng in aff.get("ranges") or []:
                    for ev in rng.get("events") or []:
                        if ev.get("fixed"):
                            fixed.append(str(ev["fixed"]))
            sev = (data.get("database_specific") or {}).get("severity") or ""
            return vid, {
                "summary": (data.get("summary") or "").strip(),
                "aliases": aliases[:3],
                "severity": sev,
                "fixed": sorted(set(fixed))[:3],
            }
        except Exception:  # noqa: BLE001
            return vid, {"summary": "", "aliases": [], "severity": "", "fixed": []}

    if unique_ids:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            for vid, info in pool.map(fetch_vuln, unique_ids):
                details[vid] = info

    vulns_out = [
        {
            "ecosystem": eco,
            "package": pkg,
            "version": ver,
            "id": vid,
            **details.get(vid, {"summary": "", "aliases": [], "severity": "", "fixed": []}),
        }
        for eco, pkg, ver, vid in hits
    ]
    return {"scanned": len(queries), "vulnerabilities": vulns_out, "error": None}


def run_uv_dry_run(root: Path) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            ["uv", "lock", "--upgrade", "--dry-run"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "exit_code": -1, "lines": [], "warnings": [str(exc)]}

    combined = "\n".join(part for part in (proc.stdout, proc.stderr) if part).strip()
    lines = [line for line in combined.splitlines() if line.strip()]
    warnings = [line for line in lines if "warning:" in line.lower() or "remove " in line.lower()]
    return {
        "ok": proc.returncode == 0,
        "exit_code": proc.returncode,
        "lines": lines,
        "warnings": warnings,
    }


def scan_shims(root: Path) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    search_roots = [
        root / "ara-core" / "src",
        root / "ara-tui" / "src",
        root / "ara-mcp" / "src",
        root / "ara-web" / "src",
    ]
    pattern = re.compile(r"SHIM\(([^)]+)\):\s*(.*)")
    for base in search_roots:
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or path.suffix not in {".py", ".yaml", ".yml", ".ts", ".svelte"}:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            for idx, line in enumerate(text.splitlines(), start=1):
                match = pattern.search(line)
                if match:
                    results.append(
                        {
                            "upstream": match.group(1),
                            "file": str(path.relative_to(root)),
                            "line": idx,
                            "note": match.group(2).strip(),
                        }
                    )
    return results


def render_markdown(report: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("# Ara Dependency Audit Inventory (Read-Only)\n")

    if "python" in report:
        py = report["python"]
        outdated = [p for p in py["packages"] if p["outdated"]]
        current = [p for p in py["packages"] if not p["outdated"] and not p["error"]]
        errors = [p for p in py["packages"] if p["error"]]

        lines.append("## Python Workspace (`uv.lock`)\n")
        if outdated:
            lines.append("### Outdated Python Packages\n")
            lines.append("| Package | Locked | Latest GA | GA Date | Spec | Scope |")
            lines.append("|---|---:|---:|---|---|---|")
            for p in outdated:
                lines.append(
                    f"| `{p['name']}` | `{p['locked']}` | `{p['latest_ga']}` | "
                    f"{p['latest_ga_date'] or ''} | `{p['specs']}` | {p['scopes']} |"
                )
            lines.append("")
            for p in outdated:
                if p["notable_requires_dist"]:
                    lines.append(f"- **`{p['name']}=={p['latest_ga']}`** notable `requires_dist`:")
                    for dep in p["notable_requires_dist"]:
                        lines.append(f"  - `{dep}`")
            lines.append("")
        else:
            lines.append("All tracked Python packages are at latest GA.\n")

        if errors:
            lines.append("### Python Query Errors\n")
            for p in errors:
                lines.append(f"- `{p['name']}`: {p['error']}")
            lines.append("")

        lines.append(
            f"**Up to date ({len(current)}):** "
            + ", ".join(f"`{p['name']}=={p['locked'] or p['latest_ga']}`" for p in current)
            + "\n"
        )

        dry = py.get("uv_dry_run") or {}
        if dry:
            lines.append("### `uv lock --upgrade --dry-run`\n")
            if dry.get("warnings"):
                lines.append("**Resolver flags / removals:**")
                for w in dry["warnings"]:
                    lines.append(f"- `{w}`")
                lines.append("")
            lines.append("```text")
            lines.extend(dry.get("lines") or ["(no output)"])
            lines.append("```\n")

    if "web" in report:
        web = report["web"]
        outdated = [p for p in web["packages"] if p["outdated"]]
        current = [p for p in web["packages"] if not p["outdated"] and not p["error"]]
        errors = [p for p in web["packages"] if p["error"]]

        lines.append("## Web Client (`ara-web/package.json`)\n")
        if outdated:
            lines.append("### Outdated npm Packages\n")
            lines.append("| Package | Scope | Spec | Locked | Latest GA | Prev Major GA | GA Date |")
            lines.append("|---|---|---|---:|---:|---:|---|")
            for p in outdated:
                lines.append(
                    f"| `{p['name']}` | {p['scope']} | `{p['spec']}` | `{p['locked']}` | "
                    f"`{p['latest_ga']}` | `{p['prev_major_ga'] or '—'}` | {p['latest_ga_date'] or ''} |"
                )
            lines.append("")
        else:
            lines.append("All tracked `ara-web` packages are at latest GA.\n")

        peer_notes = [p for p in web["packages"] if p.get("peer_dependencies") or p.get("engines")]
        if peer_notes:
            lines.append("### npm Engines & Peer Dependencies (Latest GA)\n")
            for p in peer_notes:
                lines.append(
                    f"- **`{p['name']}@{p['latest_ga']}`**: "
                    f"`engines={p['engines']}` · `peerDependencies={p['peer_dependencies']}`"
                )
            lines.append("")

        if errors:
            lines.append("### npm Query Errors\n")
            for p in errors:
                lines.append(f"- `{p['name']}`: {p['error']}")
            lines.append("")

        lines.append(
            f"**Up to date ({len(current)}):** "
            + ", ".join(f"`{p['name']}@{p['locked']}`" for p in current)
            + "\n"
        )

    sec = report.get("security")
    if sec is not None:
        vulns = sec.get("vulnerabilities") or []
        lines.append(f"## Security Vulnerabilities (OSV.dev — {sec.get('scanned', 0)} locked packages scanned)\n")
        if sec.get("error"):
            lines.append(f"**OSV query error:** `{sec['error']}`\n")
        elif vulns:
            lines.append("| Ecosystem | Package | Locked | Advisory | Severity | Fixed In | Summary |")
            lines.append("|---|---|---:|---|---|---|---|")
            for v in vulns:
                aliases = f" ({', '.join(v['aliases'])})" if v.get("aliases") else ""
                fixed = ", ".join(f"`{f}`" for f in (v.get("fixed") or [])) or "—"
                summary = (v.get("summary") or "").replace("|", "\\|")[:90]
                lines.append(
                    f"| {v['ecosystem']} | `{v['package']}` | `{v['version']}` | "
                    f"`{v['id']}`{aliases} | {v.get('severity') or '—'} | {fixed} | {summary} |"
                )
            lines.append("")
        else:
            lines.append("No known vulnerabilities found across locked packages.\n")

    shims = report.get("shims") or []
    lines.append(f"## Live `SHIM(` Index ({len(shims)} entries)\n")
    if shims:
        by_upstream: dict[str, list[dict[str, Any]]] = {}
        for s in shims:
            by_upstream.setdefault(s["upstream"], []).append(s)
        for upstream, entries in sorted(by_upstream.items()):
            lines.append(f"- **`{upstream}` ({len(entries)}):**")
            for e in entries:
                lines.append(f"  - `{e['file']}:{e['line']}` — {e['note']}")
    else:
        lines.append("No `SHIM(` tags found.")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only dependency GA inventory for Ara.")
    parser.add_argument("--format", choices=["markdown", "json"], default="markdown")
    parser.add_argument("--python-only", action="store_true")
    parser.add_argument("--web-only", action="store_true")
    parser.add_argument("--no-uv-dry-run", action="store_true")
    parser.add_argument("--no-vulns", action="store_true", help="Skip OSV.dev vulnerability batch scan.")
    parser.add_argument("--fail-on-vulns", action="store_true", help="Exit 1 if any vulnerability is found.")
    args = parser.parse_args()

    if args.python_only and args.web_only:
        parser.error("Cannot pass both --python-only and --web-only")

    root = find_repo_root()
    report: dict[str, Any] = {"repo_root": str(root)}

    include_py = not args.web_only
    include_web = not args.python_only
    uv_locked: dict[str, str] = {}
    npm_locked: dict[str, str] = {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        py_futures: list[concurrent.futures.Future[dict[str, Any]]] = []
        web_futures: list[concurrent.futures.Future[dict[str, Any]]] = []
        uv_future: concurrent.futures.Future[dict[str, Any]] | None = None
        osv_future: concurrent.futures.Future[dict[str, Any]] | None = None

        if include_py:
            py_specs = collect_python_specs(root)
            uv_locked = parse_uv_lock(root)
            py_futures = [
                pool.submit(query_pypi_package, item, uv_locked.get(item["name"]))
                for item in py_specs
            ]
            if not args.no_uv_dry_run:
                uv_future = pool.submit(run_uv_dry_run, root)

        if include_web:
            web_specs, npm_locked = collect_web_specs(root)
            web_futures = [
                pool.submit(query_npm_package, item, npm_locked.get(item["name"]))
                for item in web_specs
            ]

        if not args.no_vulns:
            osv_future = pool.submit(query_osv_vulnerabilities, uv_locked, npm_locked)

        shims = scan_shims(root)

        if include_py:
            report["python"] = {
                "packages": [f.result() for f in py_futures],
                "uv_dry_run": uv_future.result() if uv_future else None,
            }
        if include_web:
            report["web"] = {
                "packages": [f.result() for f in web_futures],
            }
        if osv_future is not None:
            report["security"] = osv_future.result()
        report["shims"] = shims

    if args.format == "json":
        print(json.dumps(report, indent=2))
    else:
        print(render_markdown(report))
    if args.fail_on_vulns and (report.get("security") or {}).get("vulnerabilities"):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
