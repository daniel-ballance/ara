import errno
import os

import httpx2
import pytest
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel

from ara._shims.main._spec import load_agent_spec
from ara.agent_spec import AGENTS_DIR, WorkspaceSpecBinding, bind_agent_spec
from ara.core.context_store import MAX_FILE_BYTES, sync_uploads_mirror
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime


def test_workspace_spec_binding(tmp_path):
    workspace = tmp_path / "work"
    state = tmp_path / "state"
    binding = WorkspaceSpecBinding("chat", workspace, state)
    spec = load_agent_spec(AGENTS_DIR / "ara.yaml")
    original = {cap.name: cap.arguments for cap in spec.capabilities}
    bound = {cap.name: cap.arguments for cap in bind_agent_spec(spec, binding=binding).capabilities}
    assert bound["Memory"] == {**original["Memory"], "database": str(state / "memory.db")}
    assert bound["Planning"] == {**original["Planning"], "database": str(state / "plan.db")}
    assert bound["StepPersistence"]["database"] == bound["ConversationSearch"]["database"] == str(state / "steps.db")
    assert bound["StepPersistence"]["capture_frontier"] is True
    assert bound["StepPersistence"]["max_snapshots_per_run"] == 16
    assert bound["RepoContext"]["walk_up"] is None
    for root in (workspace, state):
        protected = str(root / "uploads").lstrip("/")
        assert protected in bound["FileSystem"]["read_only_patterns"]
        assert f"{protected}/**" in bound["FileSystem"]["read_only_patterns"]
    for name in ("py", "review"):
        spec = load_agent_spec(AGENTS_DIR / f"{name}.yaml")
        assert {c.name for c in spec.capabilities} == {c.name for c in bind_agent_spec(spec, binding=binding).capabilities}


def test_upload_mirror_permissions_symlinks_and_tampering(tmp_path):
    canonical = tmp_path / "canonical"
    canonical.mkdir()
    (canonical / "reference.txt").write_text("original")
    mirror = tmp_path / "uploads"
    other = tmp_path / "other"
    other.mkdir()
    (other / "secret").write_text("secret")
    mirror.symlink_to(other)
    sync_uploads_mirror(canonical, mirror)
    assert not mirror.is_symlink()
    assert mirror.stat().st_mode & 0o777 == 0o500
    target = mirror / "reference.txt"
    assert target.stat().st_mode & 0o777 == 0o400
    target.chmod(0o600)
    target.write_text("tampered")
    sync_uploads_mirror(canonical, mirror)
    assert target.read_text() == "original"
    assert (other / "secret").read_text() == "secret"


@pytest.fixture
async def context_api(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    runtime = AraRuntime(
        Agent(TestModel()), workspace_dir=workspace, state_dir=tmp_path / "state",
        project_mode="chat", allow_extensions=False,
    )
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=create_agui_app(runtime, serve_web=False)),
        base_url="http://ara.local",
    ) as client:
        yield runtime, client
    await runtime.aclose()


@pytest.mark.anyio
async def test_context_instructions_revisions_and_size(context_api):
    runtime, client = context_api
    assert (await client.get("/context")).json()["instructionsRevision"] == "empty"
    response = await client.patch("/context/instructions", json={"content": "Hello", "expectedRevision": "empty"})
    assert response.status_code == 200
    stale = await client.patch("/context/instructions", json={"content": "stale", "expectedRevision": "empty"})
    assert stale.status_code == 409
    assert stale.json()["currentRevision"] == response.json()["revision"]
    assert stale.json()["content"] == "Hello"
    too_large = await client.patch("/context/instructions", json={"content": "é" * (128 * 1024 + 1)})
    assert too_large.status_code == 413
    assert runtime.state_layout.instructions_file.stat().st_mode & 0o777 == 0o600
    runtime.project_mode = "code"
    for method, path in (("GET", "/context"), ("GET", "/context/artifacts"), ("PATCH", "/context/instructions")):
        assert (await client.request(method, path)).status_code == 404


@pytest.mark.anyio
async def test_streamed_uploads_limits_conflicts_and_artifact_safety(context_api, tmp_path):
    runtime, client = context_api

    async def oversize():
        chunk = b"x" * (1024 * 1024)
        for _ in range(51):
            yield chunk

    url = "/context/uploads?filename=sample.txt"
    assert (await client.post(url, content=oversize())).status_code == 413
    assert (await client.post(url, content=b"", headers={"Content-Length": str(MAX_FILE_BYTES + 1)})).status_code == 413
    assert (await client.post(url, content=b"first")).status_code == 201
    renamed = await client.post(url, content=b"second")
    assert renamed.json()["name"] == "sample (1).txt"
    assert (await client.post(f"{url}&onConflict=error", content=b"new")).status_code == 409
    assert (await client.post(f"{url}&onConflict=replace", content=b"new")).status_code == 201
    download = await client.get("/context/uploads/sample.txt")
    assert download.content == b"new"
    assert download.headers["x-content-type-options"] == "nosniff"
    assert download.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert download.headers["cache-control"] == "no-store"
    assert download.headers["content-disposition"] == 'attachment; filename="sample.txt"'
    assert (await client.delete("/context/uploads/sample.txt")).json() == {"deleted": True}

    artifacts = runtime.workspace_dir / "artifacts"
    artifacts.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret")
    (artifacts / "linked-dir").symlink_to(outside)
    (artifacts / "linked.txt").symlink_to(outside / "secret.txt")
    os.mkfifo(artifacts / "pipe")
    (artifacts / "generated.html").write_text("<h1>source</h1>")
    (artifacts / "vector.svg").write_text("<svg/>")
    entries = (await client.get("/context/artifacts")).json()["artifacts"]
    assert {entry["name"]: entry["previewKind"] for entry in entries} == {
        "generated.html": "code", "vector.svg": "code",
    }
    for unsafe in ("linked-dir/secret.txt", "linked.txt", "pipe"):
        assert (await client.get(f"/context/artifacts/{unsafe}")).status_code == 404


@pytest.mark.anyio
async def test_delegate_upload_guards_cover_inline_referenced_and_disk_agents(tmp_path):
    from pydantic_ai import ModelRetry
    from pydantic_ai.agent.spec import AgentSpec
    from pydantic_ai.capabilities import Hooks
    from pydantic_ai.messages import ToolCallPart
    from pydantic_ai.tools import ToolDefinition
    from pydantic_ai_harness.file_system._access import AccessPatterns

    from ara.agent_spec import construct_agent_from_spec
    from ara._shims.main.dynamic_workflow import _LazyWorkflowAgent

    binding = WorkspaceSpecBinding("chat", tmp_path / "workspace", tmp_path / "state")
    spec = AgentSpec.from_dict({
        "name": "parent",
        "capabilities": [
            {"DynamicWorkflow": {"agents": [
                {"name": "inline", "description": "Inline agent", "capabilities": [
                    {"FileSystem": {"root_dir": "/"}},
                ]},
                {"spec": "py"},
            ]}},
            {"SubAgents": {"agent_folders": [str(tmp_path / "agents")]}},
        ],
    })
    agent = construct_agent_from_spec(bind_agent_spec(spec, binding=binding), model=TestModel(), binding=binding)
    from pydantic_ai_harness.dynamic_workflow import DynamicWorkflow
    from pydantic_ai_harness.sub_agents import SubAgents

    workflow = next(c for c in agent.root_capability.capabilities if isinstance(c, DynamicWorkflow))
    subagents = next(c for c in agent.root_capability.capabilities if isinstance(c, SubAgents))
    for entry in workflow._catalog:
        assert isinstance(entry.agent, _LazyWorkflowAgent)
        assert entry.agent._binding == binding
        file_system = next(c for c in entry.agent._spec.capabilities if c.name == "FileSystem")
        access = AccessPatterns(allowed=(), denied=(), read_only=tuple(file_system.arguments["read_only_patterns"]))
        for root in binding.upload_dirs:
            with pytest.raises(PermissionError):
                access.check((root / "ref").as_posix().lstrip("/"), write=True)

    hook = next(cap for cap in subagents.shared_capabilities if isinstance(cap, Hooks))
    for tool in ("write_file", "edit_file", "create_directory"):
        for target in ["uploads/ref", str(binding.state_dir / "uploads" / "ref")]:
            args = {"path": target}
            with pytest.raises(ModelRetry, match="read-only"):
                await hook.before_tool_execute(
                    None, call=ToolCallPart(tool, args), tool_def=ToolDefinition(name=tool), args=args,
                )


def test_sync_uploads_mirror_preserves_preexisting_user_uploads(tmp_path):
    """P0-1 regression: registering an existing folder with uploads/ never deletes user files."""
    canonical = tmp_path / "state" / "uploads"
    workspace_uploads = tmp_path / "research" / "uploads"
    (workspace_uploads / "thesis").mkdir(parents=True)
    (workspace_uploads / "thesis" / "ch1.md").write_text("Chapter 1", encoding="utf-8")
    (workspace_uploads / "notes.txt").write_text("Personal notes", encoding="utf-8")

    # Turn 1 with empty canonical uploads leaves preexisting user directory untouched.
    sync_uploads_mirror(canonical, workspace_uploads)
    assert (workspace_uploads / "thesis" / "ch1.md").read_text(encoding="utf-8") == "Chapter 1"
    assert (workspace_uploads / "notes.txt").read_text(encoding="utf-8") == "Personal notes"
    assert os.access(workspace_uploads, os.W_OK)

    # Uploading a canonical file adds only that file, never touching preexisting user files.
    canonical.mkdir(parents=True, exist_ok=True)
    (canonical / "ref.txt").write_text("Reference", encoding="utf-8")
    sync_uploads_mirror(canonical, workspace_uploads)
    assert (workspace_uploads / "ref.txt").read_text(encoding="utf-8") == "Reference"
    assert (workspace_uploads / "thesis" / "ch1.md").read_text(encoding="utf-8") == "Chapter 1"
    assert (workspace_uploads / "notes.txt").read_text(encoding="utf-8") == "Personal notes"

    # Deleting the canonical upload removes only Ara's mirrored file, preserving user files.
    (canonical / "ref.txt").unlink()
    sync_uploads_mirror(canonical, workspace_uploads)
    assert not (workspace_uploads / "ref.txt").exists()
    assert (workspace_uploads / "thesis" / "ch1.md").read_text(encoding="utf-8") == "Chapter 1"
    assert (workspace_uploads / "notes.txt").read_text(encoding="utf-8") == "Personal notes"


def test_sync_uploads_mirror_does_not_follow_child_symlink(tmp_path):
    """P1-3 regression: cleaning extraneous entries unlinks symlinks without touching targets."""
    canonical = tmp_path / "state" / "uploads"
    canonical.mkdir(parents=True)
    (canonical / "doc.txt").write_text("ok", encoding="utf-8")
    workspace_uploads = tmp_path / "ws" / "uploads"
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "precious.txt"
    victim.write_text("keep me", encoding="utf-8")

    sync_uploads_mirror(canonical, workspace_uploads)
    # Simulate an extraneous symlink placed inside the mirror directory.
    workspace_uploads.chmod(0o700)
    (workspace_uploads / "escape").symlink_to(outside)
    sync_uploads_mirror(canonical, workspace_uploads)

    assert not (workspace_uploads / "escape").exists()
    assert victim.read_text(encoding="utf-8") == "keep me"


def test_uploads_file_blocks_mirroring_without_being_removed(tmp_path):
    canonical = tmp_path / "state" / "uploads"
    canonical.mkdir(parents=True)
    (canonical / "reference").write_text("canonical")
    mirror = tmp_path / "uploads"
    mirror.write_text("user document")
    sync_uploads_mirror(canonical, mirror)
    assert mirror.read_text() == "user document"


def test_replaced_uploads_directory_does_not_inherit_ownership(tmp_path):
    canonical = tmp_path / "state" / "uploads"
    canonical.mkdir(parents=True)
    (canonical / "reference").write_text("canonical")
    mirror = tmp_path / "uploads"
    sync_uploads_mirror(canonical, mirror)
    mirror.rename(tmp_path / "old-mirror")
    mirror.mkdir(mode=0o700)
    (mirror / "reference").write_text("user replacement")
    (mirror / "notes").write_text("user file")

    sync_uploads_mirror(canonical, mirror)

    assert mirror.stat().st_mode & 0o777 == 0o700
    assert (mirror / "notes").read_text() == "user file"
    assert (mirror / "reference").read_text() == "user replacement"
    assert (tmp_path / "old-mirror" / "reference").read_text() == "canonical"


@pytest.mark.parametrize("replacement_is_dir", [True, False])
@pytest.mark.parametrize("remove_canonical", [True, False])
def test_unowned_mirror_relinquishes_replaced_entries(tmp_path, replacement_is_dir, remove_canonical):
    canonical = tmp_path / "state" / "uploads"
    canonical.mkdir(parents=True)
    source = canonical / "reference"
    source.write_text("canonical")
    mirror = tmp_path / "uploads"
    mirror.mkdir()
    (mirror / "notes").write_text("user file")
    sync_uploads_mirror(canonical, mirror)

    replacement = mirror / "reference"
    replacement.rename(tmp_path / "old-reference")
    if replacement_is_dir:
        replacement.mkdir()
        replacement /= "user-document"
    replacement.write_text("user replacement")
    if remove_canonical:
        source.unlink()
    sync_uploads_mirror(canonical, mirror)
    source.unlink(missing_ok=True)
    sync_uploads_mirror(canonical, mirror)

    assert replacement.read_text() == "user replacement"
    assert (mirror / "notes").read_text() == "user file"


@pytest.mark.parametrize(("hard_links", "raced"), [(True, True), (False, True), (False, False)])
@pytest.mark.parametrize("owned_dir", [True, False])
def test_mirror_first_publication_never_replaces_a_racing_user_file(tmp_path, monkeypatch, hard_links, raced, owned_dir):
    canonical = tmp_path / "state" / "uploads"
    canonical.mkdir(parents=True)
    source = canonical / "reference"
    source.write_text("canonical")
    mirror = tmp_path / "uploads"
    if not owned_dir:
        mirror.mkdir()
    link = os.link

    def publish(src, dest, **kwargs):
        if raced:
            fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=kwargs["dst_dir_fd"])
            with os.fdopen(fd, "w") as user_file:
                user_file.write("user won")
        if not hard_links:
            raise OSError(errno.ENOTSUP, "hard links are unavailable")
        return link(src, dest, **kwargs)

    monkeypatch.setattr(os, "link", publish)
    sync_uploads_mirror(canonical, mirror)
    assert (mirror / "reference").read_text() == ("user won" if raced else "canonical")
    assert {path.name for path in mirror.iterdir()} == {"reference"}
    source.unlink()
    sync_uploads_mirror(canonical, mirror)
    assert (mirror / "reference").exists() == raced


def test_bind_agent_spec_binds_bare_sqlite_capabilities_and_preserves_absolute(tmp_path):
    """P2-3 regression: bare ConversationSearch/Planning/StepPersistence bind to state_dir; absolute stays."""
    from pydantic_ai.agent.spec import AgentSpec

    binding = WorkspaceSpecBinding("code", tmp_path / "ws", tmp_path / "state")
    abs_mem = str((tmp_path / "custom-memory.db").resolve())
    spec = AgentSpec.from_dict({
        "name": "custom",
        "capabilities": [
            "ConversationSearch",
            "Planning",
            "StepPersistence",
            {"Memory": {"backend": "sqlite", "database": abs_mem}},
        ],
    })
    bound = bind_agent_spec(spec, binding=binding)
    by_name = {c.name: c.arguments for c in bound.capabilities}
    assert by_name["ConversationSearch"]["database"] == str(binding.state_dir / "steps.db")
    assert by_name["StepPersistence"]["database"] == str(binding.state_dir / "steps.db")
    assert by_name["Planning"]["database"] == str(binding.state_dir / "plan.db")
    assert by_name["Memory"]["database"] == abs_mem


@pytest.mark.anyio
async def test_workspace_context_capability_degrades_on_corrupt_instructions(tmp_path):
    """P2-12 regression: invalid UTF-8 instructions.md degrades cleanly without failing the turn."""
    from ara.core.context_store import WorkspaceContextCapability
    from ara.state_paths import StateLayout

    layout = StateLayout(tmp_path / "state")
    layout.ensure()
    layout.instructions_file.write_bytes(b"\xff\xfe\x00invalid")
    cap = WorkspaceContextCapability(layout=layout)
    result = await cap.for_run(None)
    assert "uploads/" in result.instructions
    assert "could not load workspace instructions" in result.instructions
