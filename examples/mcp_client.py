"""Discover and call Workbench directly using FastMCP's in-memory transport."""

import asyncio

from fastmcp import Client

from ara.mcp.workbench import WorkbenchSettings, build_workbench_server


async def main() -> None:
    server = build_workbench_server(WorkbenchSettings(database=":memory:"))
    async with Client(server) as client:
        tools = await client.list_tools()
        print("Discovered tools", ", ".join(sorted(tool.name for tool in tools)))
        await client.call_tool("upsert_note", {
            "note_id": "draft", "title": "Release notes", "body": "Ready for review", "tags": ["demo"],
        })
        page = await client.call_tool("list_notes", {"tag": "demo"})
        notes = page.structured_content
        if not notes or [note["id"] for note in notes["items"]] != ["draft"]:
            raise RuntimeError(f"Unexpected notes page {notes!r}")
        print("Read back", notes["items"][0]["title"])


if __name__ == "__main__":
    asyncio.run(main())
