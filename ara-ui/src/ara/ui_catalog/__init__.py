"""Data shared by the web, desktop and terminal renderers."""

import json
from copy import deepcopy
from importlib.resources import files
from typing import Any

COMPONENTS = json.loads(files(__name__).joinpath("components.json").read_text(encoding="utf-8"))
VISUALS = json.loads(files(__name__).joinpath("visuals.json").read_text(encoding="utf-8"))


def _terminal_visuals() -> dict[str, Any]:
    """The terminal draws only the first series as horizontal bars."""
    schemas = deepcopy(VISUALS["components"])
    for name, description in {
        "GeoMap": "List values or categories for up to 12 regions in plain text.",
        "Diagram": "Display the supplied Mermaid source as text in the terminal.",
        "Table": "Show up to 50 rows of aligned data in a static table.",
        "CodeBlock": "Display syntax-highlighted code with an optional filename.",
    }.items():
        schemas[name]["description"] = description
        schemas[name].pop("x-ara-notes", None)
    if chart := schemas.get("Chart"):
        chart["description"] = "Compare a single series with horizontal bars in the terminal."
        chart["x-ara-keywords"] = ["bar", "comparison", "ranking"]
        chart["x-ara-notes"] = "Only the first series is displayed."
        chart["properties"]["chartType"]["enum"] = ["horizontalBar"]
        chart["properties"]["series"]["maxItems"] = 1
    return {**VISUALS, "catalogId": "urn:ara:tui:visuals:1", "components": schemas}


TERMINAL_VISUALS = _terminal_visuals()
REPLAY_CATALOGS = (VISUALS, TERMINAL_VISUALS)
