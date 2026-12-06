"""Zero-subprocess Git repository and branch metadata lookup.

Pure stdlib leaf module — shared by `ara.core.server`, `ara.core.projects`, and `ara.tui`.
"""

from __future__ import annotations

from pathlib import Path


def resolve_git_metadata(workspace_dir: Path) -> tuple[str, str | None]:
    """Resolve `(workspace_name, git_branch)` by reading `.git/HEAD` without spawning git.

    Inside a linked Git worktree (`.git` file pointing at `.../<repo>/.git/worktrees/<id>`),
    recovers the underlying repository directory name rather than an opaque worktree hash.
    """
    current = workspace_dir.resolve()
    workspace_name = current.name or "ara"
    for candidate in (current, *current.parents):
        dot_git = candidate / ".git"
        git_dir: Path | None = None
        if dot_git.is_dir():
            git_dir = dot_git
            workspace_name = candidate.name or workspace_name
        elif dot_git.is_file():
            try:
                raw_ptr = dot_git.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                return workspace_name, None
            if raw_ptr.lower().startswith("gitdir:"):
                target = raw_ptr.split(":", 1)[1].strip()
                resolved = Path(target)
                git_dir = resolved if resolved.is_absolute() else (candidate / resolved).resolve()
                commondir_file = git_dir / "commondir"
                if commondir_file.is_file():
                    try:
                        rel_common = commondir_file.read_text(encoding="utf-8", errors="replace").strip()
                        common_git = (git_dir / rel_common).resolve()
                        if common_git.name == ".git" and common_git.parent.name:
                            workspace_name = common_git.parent.name
                    except OSError:
                        pass
                elif git_dir.parent.name == "worktrees" and git_dir.parent.parent.name == ".git":
                    workspace_name = git_dir.parent.parent.parent.name or workspace_name
        if git_dir is None:
            continue
        head_file = git_dir / "HEAD"
        if not head_file.is_file():
            return workspace_name, None
        try:
            head_text = head_file.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return workspace_name, None
        if head_text.startswith("ref:"):
            ref = head_text.split(":", 1)[1].strip()
            return workspace_name, ref.removeprefix("refs/heads/") or ref
        return workspace_name, (head_text[:7] if head_text else None)
    return workspace_name, None


def detect_git_branch(workspace_dir: Path | None = None) -> str | None:
    """Return the current Git branch or short commit SHA for `workspace_dir`, or `None`."""
    try:
        _, branch = resolve_git_metadata(workspace_dir or Path.cwd())
        return branch
    except OSError:
        return None
