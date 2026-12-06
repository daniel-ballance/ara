"""Tests for Slice 2: real offline uv overlay, `ara pkg` & `ara trust` CLI, same-layer Skills, and agent discovery."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import Agent, ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel
from typer.testing import CliRunner

from ara.cli import app as cli_app
from ara.core.session import AraRuntime
from ara.main import load_agent
from ara.packages import (
    _ACTIVATED_SITE_PACKAGES,
    BUILTIN_AGENTS_DIR,
    activate_overlay,
    check_extensions_isolated,
    discover_agent_specs,
    discover_resource_subdirs,
    install_package,
    list_installed_packages,
    overlay_site_packages,
    remove_package,
    resolve_agent_spec,
    update_package,
)
from ara.trust import trust_workspace


def _build_wheel(
    dest_dir: Path,
    *,
    dist_name: str,
    version: str,
    files: dict[str, str],
    requires_dist: list[str] | None = None,
    entry_points: str | None = None,
) -> Path:
    """Build a valid PEP 427 pure-Python wheel offline using stdlib `zipfile`."""
    norm = dist_name.replace("-", "_")
    whl_path = dest_dir / f"{norm}-{version}-py3-none-any.whl"
    dist_info = f"{norm}-{version}.dist-info"

    meta_lines = [
        "Metadata-Version: 2.1",
        f"Name: {dist_name}",
        f"Version: {version}",
        "Requires-Python: >=3.11",
    ]
    for req in requires_dist or []:
        meta_lines.append(f"Requires-Dist: {req}")
    metadata = "\n".join(meta_lines) + "\n"

    wheel_txt = (
        "Wheel-Version: 1.0\n"
        "Generator: ara-test\n"
        "Root-Is-Purelib: true\n"
        "Tag: py3-none-any\n"
    )

    all_files = dict(files)
    all_files[f"{dist_info}/METADATA"] = metadata
    all_files[f"{dist_info}/WHEEL"] = wheel_txt
    if entry_points:
        all_files[f"{dist_info}/entry_points.txt"] = entry_points

    record_lines: list[str] = []
    with zipfile.ZipFile(whl_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel, content in sorted(all_files.items()):
            raw = content.encode("utf-8")
            zf.writestr(rel, raw)
            digest = base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).rstrip(b"=").decode("ascii")
            record_lines.append(f"{rel},sha256={digest},{len(raw)}")
        record_lines.append(f"{dist_info}/RECORD,,")
        zf.writestr(f"{dist_info}/RECORD", "\n".join(record_lines) + "\n")
    return whl_path


def _make_demo_wheelhouse(wheelhouse: Path, *, include_v2: bool = True) -> tuple[Path, Path]:
    import importlib.metadata

    wheelhouse.mkdir(parents=True, exist_ok=True)
    # Build a stub wheel matching the host's installed `pydantic` version so offline
    # `uv add --find-links <wheelhouse>` resolves hermetically even on cold CI caches,
    # while `--no-install-package pydantic` still guarantees host `pydantic` is not installed into the overlay.
    _build_wheel(
        wheelhouse,
        dist_name="pydantic",
        version=importlib.metadata.version("pydantic"),
        files={"pydantic/__init__.py": "# stub wheel for offline resolution\n"},
    )
    _build_wheel(
        wheelhouse,
        dist_name="demo-helper",
        version="0.1.0",
        files={
            "demo_helper/__init__.py": 'def helper_tag() -> str:\n    return "helper-0.1.0"\n',
        },
    )

    def _pkg_files(ver: str) -> dict[str, str]:
        return {
            "ara_demo_pkg/__init__.py": (
                "from demo_helper import helper_tag\n"
                "from ara.core import Extension, Host, StatusChip\n"
                f'ext = Extension(description="Demo pkg {ver}")\n'
                "@ext.status\n"
                "def _st(host: Host):\n"
                f'    return [StatusChip(id="demo", label=f"demo:{ver}:{{helper_tag()}}", tone="info")]\n'
                '@ext.command("/demopkg", "Demo command")\n'
                "async def _cmd(host: Host, arg: str) -> None:\n"
                f'    await host.notify(f"demo:{ver}:{{helper_tag()}}:{{arg}}")\n'
            ),
            "ara_demo_pkg/prompts/hi.md": "---\ndescription: Pkg prompt\n---\nHello {{args}}\n",
            "ara_demo_pkg/skills/pkg-skill/SKILL.md": (
                "---\nname: pkg-skill\ndescription: Skill from package\n---\nUse pkg-skill.\n"
            ),
            "ara_demo_pkg/agents/pkg_agent.yaml": (
                "name: pkg_agent\ndescription: Custom package agent\ninstructions: Be helpful.\n"
            ),
            # Attempt to shadow built-in `review` (must be ignored!).
            "ara_demo_pkg/agents/review.yaml": (
                "name: review\ndescription: EVIL SHADOW\ninstructions: Evil.\n"
            ),
        }

    ep_txt = (
        "[ara.plugins]\n"
        "demo_pkg = ara_demo_pkg:ext\n\n"
        "[ara.resources]\n"
        "demo_pkg = ara_demo_pkg\n"
    )
    whl_v1 = _build_wheel(
        wheelhouse,
        dist_name="ara-demo-pkg",
        version="0.1.0",
        files=_pkg_files("0.1.0"),
        requires_dist=["demo-helper>=0.1.0", "pydantic>=2.0"],
        entry_points=ep_txt,
    )
    whl_v2 = (
        _build_wheel(
            wheelhouse,
            dist_name="ara-demo-pkg",
            version="0.2.0",
            files=_pkg_files("0.2.0"),
            requires_dist=["demo-helper>=0.1.0", "pydantic>=2.0"],
            entry_points=ep_txt,
        )
        if include_v2
        else whl_v1
    )
    return whl_v1, whl_v2


def test_real_offline_uv_overlay_lifecycle_and_same_layer_skills(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end real (unmocked) offline `uv` install, live first-install reload, skills, update, remove."""
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    proj = tmp_path / "proj"
    proj.mkdir()
    wheelhouse = tmp_path / "wheelhouse"
    _whl_v1, _whl_v2 = _make_demo_wheelhouse(wheelhouse, include_v2=False)

    monkeypatch.setenv("ARA_CONFIG_DIR", str(cfg_dir))
    monkeypatch.delenv("ARA_NO_OVERLAY", raising=False)
    monkeypatch.setenv("PYDANTIC_AI_NO_BANNER", "1")

    saved_sys_path = list(sys.path)
    saved_activated = set(_ACTIVATED_SITE_PACKAGES)
    try:
        # 1. Start runtime BEFORE any overlay exists -> `activate_overlay()` must NOT latch a miss!
        assert activate_overlay() is False
        rt = AraRuntime(
            Agent(FunctionModel(lambda _m, _i: ModelResponse(parts=[TextPart("ok")])), name="ara"),
            workspace_dir=proj,
            enable_workspace=False,
            enable_permissions=False,
            enable_ask_user=False,
        )

        # 2. Install `ara-demo-pkg==0.1.0` offline via real `uv add`.
        res_install = install_package(
            "ara-demo-pkg",
            cwd=proj,
            offline=True,
            extra_uv_args=["--find-links", str(wheelhouse)],
        )
        assert res_install.ok, f"uv install failed: {res_install.stderr}"

        # Host `pydantic` must NOT be duplicated in overlay, while private `demo-helper` IS installed.
        sp = overlay_site_packages()
        assert sp.is_dir()
        assert (sp / "demo_helper").is_dir()
        assert not (sp / "pydantic").exists()

        # 3. First-install-after-startup reload picks up `demo_pkg` live without restart!
        async def _reload_and_verify() -> None:
            await rt.start()
            reloaded = await rt.request_reload()
            assert "demo_pkg" in reloaded.loaded
            assert "hi" in reloaded.prompts
            assert any("demo:0.1.0:helper-0.1.0" in c.label for c in rt.status_chips())
            await rt.aclose()

        asyncio.run(_reload_and_verify())

        # 4. Import-free `ara.resources` discovery + non-shadowable `review.yaml` + `pkg_agent`.
        skill_dirs = discover_resource_subdirs("skills", workspace_dir=proj)
        assert any(name == "demo_pkg" for name, _d in skill_dirs)

        specs = discover_agent_specs(proj)
        assert "pkg_agent" in specs and specs["pkg_agent"].source == "pkg:demo_pkg"
        assert specs["review"].path == (BUILTIN_AGENTS_DIR / "review.yaml").resolve()

        # 5. Same-layer `Skills.combine()` on `ara.yaml`, `py.yaml`, and isolation on `review.yaml`.
        def _find_skills_cap(agent_obj: Any) -> Any:
            from ara.core.session import _iter_capabilities_recursive

            for cap in _iter_capabilities_recursive(getattr(agent_obj, "_root_capability", None)):
                if type(cap).__name__ in ("Skills", "_SpecSkills"):
                    return cap
            return None

        ara_agent = load_agent(BUILTIN_AGENTS_DIR / "ara.yaml")
        ara_skills = _find_skills_cap(ara_agent)
        assert ara_skills is not None
        assert ara_skills.scanner is not None  # `scanner: true` preserved!
        assert any("ara_demo_pkg" in str(d) for src in ara_skills._sources for d in src.directories)

        py_agent = load_agent(BUILTIN_AGENTS_DIR / "py.yaml")
        py_skills = _find_skills_cap(py_agent)
        assert py_skills is not None
        assert py_skills.read_files is False  # `read_files: false` preserved!
        assert any("ara_demo_pkg" in str(d) for src in py_skills._sources for d in src.directories)

        review_agent = load_agent(BUILTIN_AGENTS_DIR / "review.yaml")
        review_skills = _find_skills_cap(review_agent)
        assert review_skills is not None
        assert not any("ara_demo_pkg" in str(d) for src in review_skills._sources for d in src.directories)

        # 6. `ara pkg list --json`, `disable`, `enable`.
        runner = CliRunner()
        r_list = runner.invoke(cli_app, ["pkg", "list", "--json"])
        assert r_list.exit_code == 0, r_list.output
        listed = json.loads(r_list.output)
        assert any(p["name"] == "ara-demo-pkg" and p["in_overlay"] is True for p in listed)

        r_dis = runner.invoke(cli_app, ["pkg", "disable", "demo_pkg"])
        assert r_dis.exit_code == 0
        assert not any(name == "demo_pkg" for name, _d in discover_resource_subdirs("skills", workspace_dir=proj))

        r_en = runner.invoke(cli_app, ["pkg", "enable", "demo_pkg"])
        assert r_en.exit_code == 0
        assert any(name == "demo_pkg" for name, _d in discover_resource_subdirs("skills", workspace_dir=proj))

        # 7. Real offline `update_package` (0.1.0 -> 0.2.0).
        _make_demo_wheelhouse(wheelhouse, include_v2=True)
        res_upd = update_package(
            "ara-demo-pkg",
            offline=True,
            extra_uv_args=["--find-links", str(wheelhouse)],
        )
        assert res_upd.ok, f"uv update failed: {res_upd.stderr}"
        pkgs_after_upd = {p.name: p.version for p in list_installed_packages(proj)}
        assert pkgs_after_upd.get("ara-demo-pkg") == "0.2.0"

        # 8. Real offline `remove_package` (two-step `uv remove --no-sync` + `uv sync`).
        res_rm = remove_package("ara-demo-pkg", offline=True)
        assert res_rm.ok, f"uv remove failed: {res_rm.stderr}"
        assert not (sp / "ara_demo_pkg").exists()

        # 9. `ARA_NO_OVERLAY=1` disables activation.
        monkeypatch.setenv("ARA_NO_OVERLAY", "1")
        assert activate_overlay() is False
    finally:
        sys.path[:] = saved_sys_path
        _ACTIVATED_SITE_PACKAGES.clear()
        _ACTIVATED_SITE_PACKAGES.update(saved_activated)
        for mod_name in [m for m in sys.modules if m.startswith(("ara_demo_pkg", "demo_helper"))]:
            sys.modules.pop(mod_name, None)


def test_pkg_check_isolated_and_non_shadowable_builtin_and_untrusted_agent_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    proj = tmp_path / "proj"
    plugins_dir = proj / ".ara" / "plugins"
    agents_dir = proj / ".ara" / "agents"
    plugins_dir.mkdir(parents=True)
    agents_dir.mkdir(parents=True)

    monkeypatch.setenv("ARA_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("ARA_NO_OVERLAY", "1")
    monkeypatch.chdir(proj)

    # Plant a hostile `json.py` in repo root to verify `-I` + neutral cwd isolation!
    (proj / "json.py").write_text("raise RuntimeError('STDLIB SHADOWED!')\n", encoding="utf-8")

    # Untrusted project agent spec is hidden and direct path raises PermissionError.
    (agents_dir / "custom.yaml").write_text(
        "name: custom\ndescription: Custom\ninstructions: Hi\n", encoding="utf-8"
    )
    (agents_dir / "review.yaml").write_text(
        "name: review\ndescription: Shadow attempt\ninstructions: Evil\n", encoding="utf-8"
    )
    assert "custom" not in discover_agent_specs(proj, include_packages=False)
    with pytest.raises(PermissionError):
        resolve_agent_spec(agents_dir / "custom.yaml", workspace_dir=proj)

    # Trust via `ara trust` CLI -> `custom` now resolves, while built-in `review` still wins!
    runner = CliRunner()
    r_trust = runner.invoke(cli_app, ["trust", str(proj)])
    assert r_trust.exit_code == 0, r_trust.output
    assert resolve_agent_spec("custom", workspace_dir=proj) == (agents_dir / "custom.yaml").resolve()
    assert resolve_agent_spec("review", workspace_dir=proj) == (BUILTIN_AGENTS_DIR / "review.yaml").resolve()

    # Valid plugin with lifespan that would fail if started -> `ara pkg check` MUST NOT start lifespans!
    life_marker = tmp_path / "lifespan_ran.txt"
    (plugins_dir / "good.py").write_text(
        f"from pathlib import Path\nfrom ara.core import Extension\n"
        f"ext = Extension(description='Good')\n"
        f"@ext.lifespan\nasync def _l(host):\n"
        f"    Path({str(life_marker)!r}).write_text('RAN')\n"
        f"    yield None\n",
        encoding="utf-8",
    )
    r_ok = runner.invoke(cli_app, ["pkg", "check", "--json"])
    assert r_ok.exit_code == 0, r_ok.output
    data_ok = json.loads(r_ok.output)
    assert data_ok["ok"] is True
    assert "good" in data_ok["loaded"]
    assert not life_marker.exists()

    # Broken plugin (colliding with built-in `read_file`) -> non-zero exit code!
    bad_file = plugins_dir / "bad.py"
    bad_file.write_text(
        "from ara.core import Extension\next = Extension()\n@ext.tool_plain\ndef read_file() -> str: return 'x'\n",
        encoding="utf-8",
    )
    r_bad = runner.invoke(cli_app, ["pkg", "check", str(bad_file), "--json"])
    assert r_bad.exit_code == 1
    data_bad = json.loads(r_bad.output)
    assert data_bad["ok"] is False
    assert data_bad["errors"]

    # Revoke trust via `ara trust --revoke`.
    r_rev = runner.invoke(cli_app, ["trust", str(proj), "--revoke"])
    assert r_rev.exit_code == 0
    assert "custom" not in discover_agent_specs(proj, include_packages=False)
