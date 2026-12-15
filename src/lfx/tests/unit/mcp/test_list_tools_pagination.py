"""Regression: the MCP clients must follow ``nextCursor`` when listing tools.

``tools/list`` is paginated in the MCP spec. ``_PooledSessionClient._list_tools``
sent one request and kept only the first page, so a server that pages its tools
lost every tool after page one, on both stdio and Streamable HTTP.

The real-server cases run the official SDK server over each transport. The
guard cases use a fake session: a server that repeats a cursor or never stops
paging cannot be told apart from a slow one without a bound.
"""

import asyncio
import shlex
import socket
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("mcp")

from lfx.base.mcp.util import MCPSessionManager, MCPStdioClient, MCPStreamableHttpClient

TOOL_NAMES = [f"tool_{i}" for i in range(1, 6)]

SERVER = """
import sys

import anyio
import mcp.types as types
from mcp.server.lowlevel import Server

server = Server("paged")
TOOLS = [
    types.Tool(name=f"tool_{i}", description="paged", inputSchema={"type": "object", "properties": {}})
    for i in range(1, 6)
]


@server.list_tools()
async def list_tools(request: types.ListToolsRequest) -> types.ListToolsResult:
    cursor = request.params.cursor if request.params else None
    start = int(cursor) if cursor else 0
    nxt = str(start + 2) if start + 2 < len(TOOLS) else None
    return types.ListToolsResult(tools=TOOLS[start : start + 2], nextCursor=nxt)


def run_http(port):
    import uvicorn
    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

    manager = StreamableHTTPSessionManager(app=server, json_response=True)

    async def app(scope, receive, send):
        if scope["type"] == "lifespan":
            async with manager.run():
                while True:
                    msg = await receive()
                    if msg["type"] == "lifespan.startup":
                        await send({"type": "lifespan.startup.complete"})
                    elif msg["type"] == "lifespan.shutdown":
                        await send({"type": "lifespan.shutdown.complete"})
                        return
        await manager.handle_request(scope, receive, send)

    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


async def run_stdio():
    from mcp.server.stdio import stdio_server

    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    if sys.argv[1] == "http":
        run_http(int(sys.argv[2]))
    else:
        anyio.run(run_stdio)
"""


@pytest.fixture
def server_script(tmp_path: Path) -> Path:
    script = tmp_path / "paged_server.py"
    script.write_text(SERVER, encoding="utf-8")
    return script


@pytest.fixture
async def manager() -> AsyncIterator[MCPSessionManager]:
    session_manager = MCPSessionManager()
    yield session_manager
    await session_manager.cleanup_all()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def _wait_until_listening(port: int) -> None:
    for _ in range(100):
        try:
            _, writer = await asyncio.open_connection("127.0.0.1", port)
        except OSError:
            await asyncio.sleep(0.1)
            continue
        writer.close()
        await writer.wait_closed()
        return
    msg = f"MCP server did not start on port {port}"
    raise RuntimeError(msg)


@pytest.fixture
def http_server(server_script: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[int]:
    from lfx.services.deps import get_settings_service

    monkeypatch.setattr(get_settings_service().settings, "ssrf_allowed_hosts", ["127.0.0.1"])
    port = _free_port()
    process = subprocess.Popen([sys.executable, str(server_script), "http", str(port)])  # noqa: S603
    try:
        yield port
    finally:
        process.terminate()
        process.wait(timeout=10)


async def test_should_return_every_page_of_tools_when_stdio_server_paginates(
    manager: MCPSessionManager, server_script: Path
) -> None:
    client = MCPStdioClient()
    client._get_session_manager = lambda: manager  # type: ignore[method-assign]

    tools = await client.connect_to_server(shlex.join([sys.executable, str(server_script), "stdio"]))

    assert [tool.name for tool in tools] == TOOL_NAMES
    await client.disconnect()


async def test_should_return_every_page_of_tools_when_http_server_paginates(
    manager: MCPSessionManager, http_server: int
) -> None:
    await _wait_until_listening(http_server)
    client = MCPStreamableHttpClient()
    client._get_session_manager = lambda: manager  # type: ignore[method-assign]

    tools = await client.connect_to_server(f"http://127.0.0.1:{http_server}/mcp")

    assert [tool.name for tool in tools] == TOOL_NAMES
    await client.disconnect()


class _PagedSession:
    """Answers ``list_tools`` from a fixed cursor table: ``cursor -> (tools, next_cursor)``."""

    def __init__(self, pages: dict[str | None, tuple[list[str], str | None]]) -> None:
        self._pages = pages
        self.cursors: list[str | None] = []

    async def list_tools(self, cursor: str | None = None, *, params=None) -> SimpleNamespace:
        requested = params.cursor if params is not None else cursor
        self.cursors.append(requested)
        names, next_cursor = self._pages[requested]
        return SimpleNamespace(tools=[SimpleNamespace(name=n) for n in names], nextCursor=next_cursor)


def _client_with(session: _PagedSession) -> MCPStdioClient:
    client = MCPStdioClient()

    async def _session() -> _PagedSession:
        return session

    client._get_or_create_session = _session  # type: ignore[method-assign]
    return client


async def test_should_send_each_next_cursor_back_until_the_server_stops_paging() -> None:
    session = _PagedSession({None: (["a"], "p2"), "p2": (["b"], "p3"), "p3": (["c"], None)})

    tools = await _client_with(session)._list_tools()

    assert [tool.name for tool in tools] == ["a", "b", "c"]
    assert session.cursors == [None, "p2", "p3"]


async def test_should_raise_when_server_repeats_a_cursor() -> None:
    session = _PagedSession({None: (["a"], "p2"), "p2": (["b"], "p2")})

    with pytest.raises(ValueError, match="repeated"):
        await _client_with(session)._list_tools()

    assert session.cursors == [None, "p2"]


async def test_should_raise_when_server_never_stops_paging() -> None:
    pages = {None: (["t0"], "1")} | {str(i): ([f"t{i}"], str(i + 1)) for i in range(1, 200)}
    session = _PagedSession(pages)

    with pytest.raises(ValueError, match="pages"):
        await _client_with(session)._list_tools()

    assert len(session.cursors) == 100
