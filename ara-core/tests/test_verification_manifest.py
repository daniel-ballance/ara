"""Executable integrity checks for `verification/manifest.json` and TLA+ view exports."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "verification" / "manifest.json"
TLA_ROOT = ROOT / "verification" / "tla"
ALLOWED_VIEW_EXPORTS = frozenset({"state", "step", "group", "colors", "title"})
EXPORT_RE = re.compile(
    r"^\s*export\s+(?:async\s+)?(?:const|let|var|function|class)\s+([A-Za-z_$][\w$]*)",
    re.MULTILINE,
)
EXPORT_BRACE_RE = re.compile(r"^\s*export\s*\{([^}]*)\}", re.MULTILINE)


def test_verification_manifest_schema_files_and_tla_coverage() -> None:
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert data["version"] == 1
    areas = data["areas"]
    assert isinstance(areas, list) and areas

    seen_names: set[str] = set()
    declared_tla_dirs: set[str] = set()
    for area in areas:
        name = area["name"]
        assert name not in seen_names, f"duplicate verification area: {name}"
        seen_names.add(name)

        commit = area["sync_commit"]
        assert re.fullmatch(r"[0-9a-f]{7,40}", commit), f"invalid sync_commit in {name}: {commit}"
        check = subprocess.run(
            ["git", "-C", str(ROOT), "cat-file", "-e", f"{commit}^{{commit}}"],
            capture_output=True,
        )
        assert check.returncode == 0, f"{name}: sync_commit {commit} not found in git history"

        covered = area["covered"]
        assert isinstance(covered, list) and covered, f"{name}: missing covered files"
        for rel in covered:
            assert (ROOT / rel).is_file(), f"{name}: covered file does not exist: {rel}"

        commands = area["commands"]
        assert isinstance(commands, list) and commands, f"{name}: missing verify commands"

        tla_dir = area.get("tla_dir")
        if tla_dir is not None:
            declared_tla_dirs.add(tla_dir)
            d = TLA_ROOT / tla_dir
            assert d.is_dir(), f"{name}: missing verification/tla/{tla_dir}"
            assert list(d.glob("*.tla")), f"{name}: no .tla file in {d}"
            assert list(d.glob("*.cfg")), f"{name}: no .cfg file in {d}"
            assert (d / "view.mjs").is_file(), f"{name}: missing view.mjs in {d}"

    actual_tla_dirs = {p.name for p in TLA_ROOT.iterdir() if p.is_dir()}
    assert declared_tla_dirs == actual_tla_dirs, (
        f"Every verification/tla/* model must be tracked in manifest.json: "
        f"declared={sorted(declared_tla_dirs)} actual={sorted(actual_tla_dirs)}"
    )


def test_tla_view_modules_export_only_statechart_allowed_symbols() -> None:
    views = sorted(TLA_ROOT.glob("*/view.mjs"))
    assert views, "Expected at least one TLA+ view.mjs"
    for view in views:
        text = view.read_text(encoding="utf-8")
        exports = set(EXPORT_RE.findall(text))
        for group in EXPORT_BRACE_RE.findall(text):
            for part in group.split(","):
                item = part.strip()
                if not item:
                    continue
                exports.add(item.split(" as ")[-1].strip())
        assert "export default" not in text, f"{view}: default export is not allowed for /statechart"
        illegal = exports - ALLOWED_VIEW_EXPORTS
        assert not illegal, f"{view}: disallowed /statechart exports {sorted(illegal)}"
        assert {"state", "step"} <= exports, f"{view}: must export at least state and step"
