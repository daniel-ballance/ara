"""Content-addressed, trust-gated Web CSS/ESM & theme asset index for `ara-web`.

Serves `GET /customizations` and `GET /ext/{asset_id}` over HTTP (including
Hub `/p/{project_id}/*` workers). Project-local `.ara/web/*.{css,js,mjs}` files
are strictly gated by `is_workspace_trusted(project_dir)`.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ara.packages import discover_resource_subdirs
from ara.plugin_config import is_plugin_enabled, read_plugin_configs
from ara.themes import discover_themes
from ara.trust import discover_untrusted_project_items, is_workspace_trusted


@dataclass(frozen=True, slots=True)
class WebAsset:
    asset_id: str
    name: str
    kind: str  # "style" | "script"
    source: str  # "workspace" | "user" | "pkg:<name>"
    media_type: str
    content: bytes


class WebAssetIndex:
    """In-memory snapshot of active `ara-web` themes, CSS stylesheets, and ESM scripts."""

    def __init__(
        self,
        workspace_dir: Path,
        *,
        allow_extensions: bool = True,
        load_packages: bool = True,
    ) -> None:
        self._workspace_dir = workspace_dir.resolve()
        self._allow_extensions = allow_extensions
        self._load_packages = load_packages
        self._revision: str = ""
        self._assets: dict[str, WebAsset] = {}
        self._manifest: dict[str, Any] = {
            "revision": "",
            "themes": [],
            "styles": [],
            "scripts": [],
            "untrusted": [],
        }
        self.refresh()

    @property
    def revision(self) -> str:
        return self._revision

    def manifest(self) -> dict[str, Any]:
        return dict(self._manifest)

    def get_asset(self, asset_id: str) -> WebAsset | None:
        return self._assets.get(asset_id)

    def refresh(self) -> dict[str, Any]:
        """Re-scan themes and web assets, updating content-addressed IDs and revision hash."""
        trusted = self._allow_extensions and is_workspace_trusted(self._workspace_dir)
        configs = read_plugin_configs(self._workspace_dir, trusted=trusted)
        untrusted_items = (
            discover_untrusted_project_items(self._workspace_dir)
            if (self._allow_extensions and not trusted)
            else []
        )

        # 1. Unified themes (strictly hex/slug validated; ungated pure data).
        themes_map, _theme_errs = discover_themes(
            self._workspace_dir,
            include_packages=self._allow_extensions and self._load_packages,
        )
        themes_payload = [t.to_web_metadata() for _, t in sorted(themes_map.items())]

        # 2. Web CSS & ESM scripts: workspace `.ara/web/` (trusted only) > `~/.ara/web/` > packages.
        scan_dirs: list[tuple[Path, str]] = []
        if self._allow_extensions:
            if trusted:
                scan_dirs.append((self._workspace_dir / ".ara" / "web", "workspace"))
            scan_dirs.append((Path.home() / ".ara" / "web", "user"))
            if self._load_packages:
                for pkg_name, wdir in discover_resource_subdirs(
                    "web", workspace_dir=self._workspace_dir
                ):
                    scan_dirs.append((wdir, f"pkg:{pkg_name}"))

        assets: dict[str, WebAsset] = {}
        styles_meta: list[dict[str, Any]] = []
        scripts_meta: list[dict[str, Any]] = []
        seen_keys: set[tuple[str, str]] = set()  # (kind, stem) precedence dedupe

        rev_hasher = hashlib.sha256()
        for t_meta in themes_payload:
            rev_hasher.update(str(t_meta["id"]).encode("utf-8"))
            rev_hasher.update(str(t_meta["css"]).encode("utf-8"))

        for directory, src in scan_dirs:
            if not directory.is_dir():
                continue
            for path in sorted(directory.iterdir()):
                if not path.is_file() or path.name.startswith("_"):
                    continue
                suffix = path.suffix.lower()
                if suffix == ".css":
                    kind = "style"
                    media_type = "text/css; charset=utf-8"
                elif suffix in (".js", ".mjs"):
                    kind = "script"
                    media_type = "text/javascript; charset=utf-8"
                else:
                    continue

                stem = path.stem
                if not is_plugin_enabled(stem, configs):
                    continue
                if (kind, stem) in seen_keys:
                    continue

                try:
                    raw = path.read_bytes()
                except OSError:
                    continue
                seen_keys.add((kind, stem))

                digest = hashlib.sha256(
                    f"{kind}\0{src}\0{stem}\0".encode("utf-8") + raw
                ).hexdigest()[:20]
                asset_id = f"{kind[0]}-{digest}"
                asset = WebAsset(
                    asset_id=asset_id,
                    name=stem,
                    kind=kind,
                    source=src,
                    media_type=media_type,
                    content=raw,
                )
                assets[asset_id] = asset
                rev_hasher.update(asset_id.encode("utf-8"))

                entry = {
                    "id": asset_id,
                    "name": stem,
                    "source": src,
                    "url": f"/ext/{asset_id}",
                }
                if kind == "style":
                    styles_meta.append(entry)
                else:
                    scripts_meta.append(entry)

        for item in untrusted_items:
            rev_hasher.update(item.encode("utf-8"))

        revision = rev_hasher.hexdigest()[:16]
        self._revision = revision
        self._assets = assets
        self._manifest = {
            "revision": revision,
            "themes": themes_payload,
            "styles": styles_meta,
            "scripts": scripts_meta,
            "untrusted": untrusted_items,
        }
        return self.manifest()
