"""Negative and positive tests for executable architecture rules in `scripts/hygiene-check.py`."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load_hygiene_module():
    spec = importlib.util.spec_from_file_location("ara_hygiene_check", ROOT / "scripts" / "hygiene-check.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_hygiene_bans_cliapp_asdict_and_ara_mcp_shims() -> None:
    hygiene = _load_hygiene_module()
    scan = hygiene.Scan()

    scan.check_python("ara-core/src/ara/sample.py", "from dataclasses import asdict\nfrom pydantic_settings import CliApp\n")
    assert any("dataclasses.asdict" in issue for issue in scan.issues)
    assert any("pydantic_settings.CliApp" in issue for issue in scan.issues)

    scan.issues.clear()
    scan.check_shims("ara-mcp/src/ara/mcp/demo.py", ["# SHIM(fastmcp): workaround", "# Remove when: upstream"])
    assert any("shim-free" in issue for issue in scan.issues)


def test_hygiene_enforces_js_package_boundaries() -> None:
    hygiene = _load_hygiene_module()
    scan = hygiene.Scan()

    hygiene.check_js_boundaries(scan, "ara-ui/src/bad.ts", "import x from 'ara-web/src/lib/x';\n")
    hygiene.check_js_boundaries(scan, "ara-app/src/bad.ts", "import y from '../../ara-web/src/App.svelte';\n")
    hygiene.check_js_boundaries(scan, "ara-web/src/bad.svelte", "import G from '@ara/ui/operational/grid';\n")
    hygiene.check_js_boundaries(scan, "ara-web/src/good.svelte", "const load = () => import('@ara/ui/operational/host');\n")

    assert any("ara-ui must not import app/web" in i for i in scan.issues)
    assert any("ara-app must not import ara-web" in i for i in scan.issues)
    assert any("must lazy-load operational" in i for i in scan.issues)
    assert not any("good.svelte" in i for i in scan.issues)


def test_hygiene_enforces_manifest_and_tla_view_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hygiene = _load_hygiene_module()
    monkeypatch.setattr(hygiene, "ROOT", tmp_path)

    (tmp_path / "ara-core").mkdir()
    (tmp_path / "ara-core/pyproject.toml").write_text(
        '[project]\ndependencies = ["textual>=8.0", "fastmcp>=4.0"]\n'
        '[project.optional-dependencies]\nmcp = ["fastmcp>=4.0"]\nall = ["ara-core"]\n',
        encoding="utf-8",
    )
    (tmp_path / "ara-mcp").mkdir()
    (tmp_path / "ara-mcp/pyproject.toml").write_text(
        '[project]\ndependencies = ["ara-core"]\n',
        encoding="utf-8",
    )
    (tmp_path / "ara-web").mkdir()
    (tmp_path / "ara-web/package.json").write_text(
        '{"dependencies": {"fast-check": "^4.0.0"}}\n',
        encoding="utf-8",
    )
    tla_dir = tmp_path / "verification/tla/demo"
    tla_dir.mkdir(parents=True)
    (tla_dir / "view.mjs").write_text(
        "export const title = 'x';\nexport const sourceLines = {};\nexport default {};\n",
        encoding="utf-8",
    )

    scan = hygiene.Scan()
    hygiene.check_manifests(scan)
    hygiene.check_tla_views(scan)

    assert any("textual>=8.0" in i for i in scan.issues)
    assert any("fastmcp>=4.0" in i for i in scan.issues)
    assert any("missing from [project.optional-dependencies].all" in i for i in scan.issues)
    assert any("ara-mcp must stay standalone" in i for i in scan.issues)
    assert any("fast-check" in i for i in scan.issues)
    assert any("export default" in i for i in scan.issues)
    assert any("sourceLines" in i for i in scan.issues)


def test_hygiene_resolves_protocol_get_args_and_catches_literal_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ast

    hygiene = _load_hygiene_module()
    monkeypatch.setattr(hygiene, "ROOT", tmp_path)
    (tmp_path / "ara-ui/src").mkdir(parents=True)
    (tmp_path / "ara-ui/src/protocol.ts").write_text(
        "export const EXPORT_FORMATS = ['html', 'jsonl'] as const;\n",
        encoding="utf-8",
    )

    derived_py = (
        "from typing import Literal, get_args\n"
        'ExportFormat = Literal["html", "jsonl"]\n'
        "EXPORT_FORMATS: tuple[str, ...] = get_args(ExportFormat)\n"
    )
    scan_ok = hygiene.Scan()
    scan_ok.protocol = ast.parse(derived_py)
    hygiene.check_protocol(scan_ok)
    assert scan_ok.issues == []

    drifted_py = (
        "from typing import Literal\n"
        'ExportFormat = Literal["html", "jsonl", "md"]\n'
        'EXPORT_FORMATS: tuple[str, ...] = ("html", "jsonl")\n'
    )
    scan_drift = hygiene.Scan()
    scan_drift.protocol = ast.parse(drifted_py)
    hygiene.check_protocol(scan_drift)
    assert any("drifts from wire constant EXPORT_FORMATS" in i for i in scan_drift.issues)


def test_hygiene_bans_closedby_spread_cast_and_makefile_preserves_extras() -> None:
    hygiene = _load_hygiene_module()
    scan = hygiene.Scan()

    hygiene.check_js_boundaries(
        scan,
        "ara-web/src/components/BadDialog.svelte",
        "<dialog {...{ closedby: 'any' } as Record<string, string>}></dialog>\n",
    )
    hygiene.check_js_boundaries(
        scan,
        "ara-web/src/components/GoodDialog.svelte",
        '<dialog closedby="any"></dialog>\n',
    )
    assert any("closedby" in i for i in scan.issues)
    assert not any("GoodDialog.svelte" in i for i in scan.issues)

    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert "$(UV) run --extra $(EXTRAS) pytest" in makefile
    assert "$(UV) run --extra $(EXTRAS) -- python3 scripts/hygiene-check.py" in makefile
    assert "$(UV) run --extra $(EXTRAS) ruff check" in makefile


def test_hygiene_catches_http_response_contract_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hygiene = _load_hygiene_module()
    monkeypatch.setattr(hygiene, "ROOT", tmp_path)
    (tmp_path / "ara-core/src/ara/core/http").mkdir(parents=True)
    (tmp_path / "ara-ui/src/protocol").mkdir(parents=True)
    (tmp_path / "ara-core/src/ara/core/http/responses.py").write_text(
        'from pydantic import BaseModel, Field\n'
        'class ThreadSurfacesProjectionResponse(BaseModel):\n'
        '    thread_id: str = Field(alias="threadId")\n'
        '    surfaces: list[dict]\n'
        'class ModuleSurfacesResponse(BaseModel):\n'
        '    ok: bool\n'
        '    surfaces: dict\n'
        'class MountModuleResponse(BaseModel):\n'
        '    ok: bool\n'
        '    surfaces: dict\n',
        encoding="utf-8",
    )
    (tmp_path / "ara-ui/src/protocol/canvas.ts").write_text(
        'export interface ThreadSurfacesProjection { threadId: string; surfaces: unknown[]; }\n'
        'export interface ModuleSurfacesResponse { ok: true; driftedKey: unknown; }\n'
        'export interface MountModuleResponse { ok: true; surfaces: unknown; }\n',
        encoding="utf-8",
    )
    scan = hygiene.Scan()
    hygiene.check_response_contracts(scan)
    assert any("ModuleSurfacesResponse" in issue and "drift" in issue for issue in scan.issues)
