"""Discovery metadata and optional interface defaults for offline and legacy surfaces."""

from __future__ import annotations

from dataclasses import dataclass
from importlib.util import find_spec
from typing import Any, Literal

ComponentFidelity = Literal["full", "degraded"]
UIComponentCategory = Literal[
    "layout",
    "content",
    "inputs",
    "data",
    "charts",
    "geo",
    "diagrams",
]


@dataclass(frozen=True, slots=True)
class _ComponentDoc:
    name: str
    category: UIComponentCategory
    catalog: str
    summary: str
    keywords: tuple[str, ...]
    notes: str = ""
    example: dict[str, Any] | None = None


# The standalone runtime has no dependency on a renderer. The workspace also
# installs the interfaces' data package for older clients and persisted surfaces.
if find_spec("ara.ui_catalog") is not None:
    from ara.ui_catalog import COMPONENTS, REPLAY_CATALOGS, VISUALS
else:
    from a2ui.core.basic_catalog.v1_0 import BasicCatalog

    COMPONENTS = {name: schema.schema for name, schema in BasicCatalog().components.items()}
    VISUALS = {}
    REPLAY_CATALOGS = ()

CONTROL_NAMES = frozenset({"Show", "ActionForm", "DataGrid", "RecordView", "LogStream"})
DEFAULT_VISUALS = VISUALS.get("components", {})


def _default_doc(name: str, schema: dict[str, Any]) -> _ComponentDoc:
    examples = schema.get("examples") or [None]
    return _ComponentDoc(
        name=name,
        category=schema.get("x-ara-category", schema.get("category", "data")),
        catalog="ara" if name in CONTROL_NAMES or name in DEFAULT_VISUALS else "basic",
        summary=schema.get("description") or name,
        keywords=tuple(schema.get("x-ara-keywords", schema.get("keywords", ()))),
        notes=schema.get("x-ara-notes", schema.get("notes", "")),
        example=schema.get("example", examples[0]),
    )


_COMPONENT_DOCS = tuple(
    _default_doc(name, schema)
    for name, schema in {**dict.fromkeys(sorted(CONTROL_NAMES), {}), **COMPONENTS, **DEFAULT_VISUALS}.items()
)
BUILTIN_COMPONENT_NAMES = tuple(doc.name for doc in _COMPONENT_DOCS)
