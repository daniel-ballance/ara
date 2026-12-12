"""Guard Ara's direct FastMCP client dependency against pydantic/pydantic-ai#15175."""

import os
import sys
from types import SimpleNamespace

import pytest

from ara.core.mcp_config import MCPServerConfig
from ara.core.mcp_connection import _ServerConnection


@pytest.mark.anyio
@pytest.mark.skipif(os.name != "posix", reason="signal zero probes process existence on POSIX")
async def test_stdio_server_exits_on_reconnect_and_close(tmp_path):
    marker = tmp_path / "pid"
    server = tmp_path / "server.py"
    server.write_text(
        "import os, sys\n"
        "from pathlib import Path\n"
        "from fastmcp import FastMCP\n"
        "Path(sys.argv[1]).write_text(str(os.getpid()))\n"
        "app = FastMCP('lifecycle')\n"
        "@app.tool\ndef ping() -> bool: return True\n"
        "app.run()\n"
    )
    config = MCPServerConfig(name="lifecycle", command=sys.executable, args=[str(server), str(marker)])
    state = SimpleNamespace(host=SimpleNamespace(can_ask_user=True), schedule_status_refresh=lambda: None)
    conn = _ServerConnection(config, state)
    try:
        assert await conn.ensure_connected(), conn.last_error
        assert conn.tool_count == 1
        assert conn.client.transport.keep_alive is False
        first = int(marker.read_text())
        assert await conn.reconnect(), conn.last_error
        second = int(marker.read_text())
        with pytest.raises(ProcessLookupError):
            os.kill(first, 0)
    finally:
        await conn.aclose()
    with pytest.raises(ProcessLookupError):
        os.kill(second, 0)
