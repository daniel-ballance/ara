"""Ara's standalone Textual TUI powered by AG-UI 1.0 (`ara tui`).

Keep top-level imports zero-cost so `ara --help` and `ara list` never load
Textual or `ag-ui-protocol` until `ara tui` is actually invoked.
"""

__all__ = ["launch_tui"]


def __getattr__(name: str) -> object:
    if name == "launch_tui":
        from ara.tui.app import launch_tui

        return launch_tui
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
