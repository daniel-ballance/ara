"""Quarantined compatibility shims for upstream gaps in Pydantic AI, Harness, and MCP.

Each module under `main/` or `mcp/` isolates one upstream limitation so it can be
audited or deleted cleanly (`git rm`) when upstream catches up. Every shim here
and every small co-located workaround elsewhere in `ara-core/src/ara/` carries a
`SHIM(<upstream>):` tag—run `rg "SHIM\\(" src/` for the live index.
"""
