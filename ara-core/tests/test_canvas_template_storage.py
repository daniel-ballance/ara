"""Unit, API, plugin, and Hypothesis property tests for Declarative Canvas Templates."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ara.core.canvas_templates import (
    CanvasTemplateError,
    CanvasTemplateSpec,
    CanvasTemplateTile,
    delete_canvas_template_file,
    save_canvas_template_file,
)


def _simple_components(text_path: str = "/headline", *, with_button: bool = False) -> list[dict[str, Any]]:
    children = ["heading"]
    comps: list[dict[str, Any]] = [
        {"id": "root", "component": "Column", "children": children},
        {"id": "heading", "component": "Text", "text": {"@path": text_path}},
    ]
    if with_button:
        children.append("btn")
        comps.extend(
            [
                {"id": "btn_label", "component": "Text", "text": "Bump"},
                {
                    "id": "btn",
                    "component": "Button",
                    "child": "btn_label",
                    "action": {"event": {"name": "bump"}},
                },
            ]
        )
    return comps


def test_delete_canvas_template_file_cleans_up(tmp_path: Path) -> None:
    spec = CanvasTemplateSpec(
        name="temp-board",
        tiles=[CanvasTemplateTile(id="t1", components=_simple_components())],
    )
    path = save_canvas_template_file(spec, scope="workspace", workspace_dir=tmp_path)
    assert path.is_file()
    deleted = delete_canvas_template_file("temp-board", scope="workspace", workspace_dir=tmp_path)
    assert deleted == path
    assert not path.exists()


def _spec(name: str = "sample", **kwargs) -> CanvasTemplateSpec:
    return CanvasTemplateSpec(
        name=name, tiles=[CanvasTemplateTile(id="body", components=[{"id": "root", "component": "Text", "text": "OK"}])],
        **kwargs,
    )


def test_template_storage_rejects_symlinks_and_non_regular_files(tmp_path: Path) -> None:
    import os

    from ara.core.canvas_templates import discover_canvas_templates, dump_canvas_template_yaml

    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "sample.yaml"
    text = dump_canvas_template_yaml(_spec())
    target.write_text(text)
    workspace = tmp_path / "workspace"
    canvas = workspace / ".ara" / "canvases"
    canvas.mkdir(parents=True)
    (canvas / "sample.yaml").symlink_to(target)
    os.mkfifo(canvas / "pipe.yaml")
    loaded, errors = discover_canvas_templates(workspace, include_packages=False)
    assert "sample" not in loaded
    assert {Path(error.source).name for error in errors} >= {"sample.yaml", "pipe.yaml"}
    with pytest.raises(CanvasTemplateError, match="Unsafe or invalid"):
        save_canvas_template_file(_spec(), scope="workspace", workspace_dir=workspace, overwrite=True)
    assert target.read_text() == text

    other_workspace = tmp_path / "other"
    (other_workspace / ".ara").mkdir(parents=True)
    (other_workspace / ".ara" / "canvases").symlink_to(outside, target_is_directory=True)
    with pytest.raises(CanvasTemplateError, match="Cannot access Canvas template storage"):
        save_canvas_template_file(_spec(), scope="workspace", workspace_dir=other_workspace, overwrite=True)
    assert target.read_text() == text


def test_template_read_closes_descriptor_for_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import errno
    import os

    from ara.core.canvas_templates import load_canvas_template_file

    directory = tmp_path / "directory.yaml"
    directory.mkdir()
    real_open = os.open
    descriptors = []

    def track_open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        if path == directory.name:
            descriptors.append(fd)
        return fd

    monkeypatch.setattr(os, "open", track_open)
    for _ in range(3):
        with pytest.raises(CanvasTemplateError, match="must be a regular file"):
            load_canvas_template_file(directory)
    assert len(descriptors) == 3
    for fd in descriptors:
        with pytest.raises(OSError) as exc:
            os.fstat(fd)
        assert exc.value.errno == errno.EBADF


def test_invalid_sibling_does_not_block_storage_and_overwrite_can_repair_yaml(tmp_path: Path) -> None:
    from ara.core.canvas import CanvasError
    from ara.core.canvas_templates import load_canvas_template_file

    scope = tmp_path / ".ara" / "canvases"
    scope.mkdir(parents=True)
    broken = scope / "broken.yaml"
    broken.write_text("tiles: [{id: tile, components: [{id: root, component: UnknownComponent}]}]")
    with pytest.raises(CanvasError) as exc:
        load_canvas_template_file(broken)
    assert type(exc.value) is CanvasError
    saved = save_canvas_template_file(_spec(), scope="workspace", workspace_dir=tmp_path)
    assert delete_canvas_template_file("sample", scope="workspace", workspace_dir=tmp_path) == saved
    with pytest.raises(CanvasTemplateError, match="Unsafe or invalid"):
        save_canvas_template_file(_spec("broken"), scope="workspace", workspace_dir=tmp_path)
    broken.write_text("tiles: [")
    assert save_canvas_template_file(_spec("broken"), scope="workspace", workspace_dir=tmp_path, overwrite=True) == broken
    assert load_canvas_template_file(broken).spec.name == "broken"


def test_template_read_limits_block_deep_wide_aliased_or_oversized_documents(tmp_path: Path) -> None:
    from ara.core.canvas_templates import MAX_TEMPLATE_FILE_BYTES, load_canvas_template_file

    cases = {
        "deep.yaml": "tiles: " + "[" * 51 + "0" + "]" * 51,
        "deep.json": '{"tiles":' + "[" * 51 + "0" + "]" * 51 + "}",
        "wide.yaml": "tiles: [" + "0," * 31_000 + "0]",
        "alias.yaml": "tiles: &tiles [*tiles]",
        "large.yaml": " " * (MAX_TEMPLATE_FILE_BYTES + 1),
    }
    for filename, body in cases.items():
        path = tmp_path / filename
        path.write_text(body)
        with pytest.raises(CanvasTemplateError):
            load_canvas_template_file(path)
    with pytest.raises(CanvasTemplateError, match="exceeds"):
        save_canvas_template_file(
            _spec(description="x" * MAX_TEMPLATE_FILE_BYTES), scope="workspace", workspace_dir=tmp_path,
        )


def test_template_schema_uses_local_refs_and_blocks_network_refs(monkeypatch: pytest.MonkeyPatch) -> None:
    from ara.core.canvas_templates import resolve_template_tiles_and_data

    def unexpected_url(*_args, **_kwargs):
        pytest.fail("Template schema attempted network access.")

    monkeypatch.setattr("urllib.request.urlopen", unexpected_url)
    local = _spec(inputs_schema={"$defs": {"arguments": {"type": "object"}}, "$ref": "#/$defs/arguments"})
    assert resolve_template_tiles_and_data(local, data={"answer": 42})[0][1] == {"answer": 42}
    remote = _spec(inputs_schema={"$ref": "https://example.invalid/schema"})
    with pytest.raises(CanvasTemplateError, match="unresolved") as error:
        resolve_template_tiles_and_data(remote, data={"answer": 42})
    assert error.value.code == "invalid_inputs"
    with pytest.raises(CanvasTemplateError, match="Forbidden") as error:
        resolve_template_tiles_and_data(local, data={"nested": [{"__proto__": {"x": 1}}]})
    assert error.value.code == "invalid_inputs"


def test_template_legacy_filename_protects_human_provenance_and_deletes_by_declared_name(tmp_path: Path) -> None:
    from ara.core.canvas_templates import dump_canvas_template_yaml

    scope = tmp_path / ".ara" / "canvases"
    scope.mkdir(parents=True)
    legacy = scope / "legacy.yml"
    legacy.write_text(dump_canvas_template_yaml(_spec("named-template")))
    with pytest.raises(CanvasTemplateError) as error:
        save_canvas_template_file(
            _spec("named-template", authored_by="model"), scope="workspace", overwrite=True, workspace_dir=tmp_path,
        )
    assert error.value.code == "already_exists"
    assert legacy.is_file()
    assert delete_canvas_template_file("named-template", scope="workspace", workspace_dir=tmp_path) == legacy
    assert not legacy.exists()


def test_concurrent_template_creates_without_overwrite_admit_exactly_one_writer(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from ara.core.canvas_templates import load_canvas_template_file

    start = Barrier(2)

    def write(description: str) -> str:
        start.wait(timeout=5)
        try:
            save_canvas_template_file(_spec(description=description), scope="workspace", workspace_dir=tmp_path)
        except CanvasTemplateError as exc:
            assert exc.code == "already_exists"
            return ""
        return description

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(write, ["left", "right"]))
    winners = [result for result in results if result]
    assert len(winners) == 1
    saved = load_canvas_template_file(tmp_path / ".ara" / "canvases" / "sample.yaml")
    assert saved.spec.description == winners[0]


@settings(max_examples=40, derandomize=True)
@given(st.from_regex(r"[a-z][a-z0-9]{0,7}", fullmatch=True), st.sampled_from(["../", "sub/", "..\\", "/", "~"]))
def test_template_save_rejects_scope_escaping_names(stem: str, prefix: str) -> None:
    from tempfile import TemporaryDirectory

    with TemporaryDirectory() as temp:
        root = Path(temp)
        workspace = root / "project"
        workspace.mkdir()
        spec = _spec().model_copy(update={"name": prefix + stem})
        with pytest.raises(CanvasTemplateError, match="Invalid canvas template name"):
            save_canvas_template_file(spec, scope="workspace", workspace_dir=workspace)
        assert list(root.iterdir()) == [workspace]
        assert list(workspace.iterdir()) == []
