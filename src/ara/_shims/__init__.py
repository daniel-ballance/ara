"""Quarantined compatibility shims for upstream gaps in Harness, Pax, and Click/Typer.

Each module under `main/` or `cli/` isolates one upstream limitation so it can be
audited or deleted cleanly (`git rm`) when upstream catches up. Every shim here
and every small co-located workaround elsewhere in `src/ara/` carries a
`SHIM(<upstream>):` tag—run `rg "SHIM\\(" src/` for the live index.
"""
