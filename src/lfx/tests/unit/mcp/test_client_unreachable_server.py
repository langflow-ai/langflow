"""A call to a Langflow that does not answer names the address it tried, so the agent can tell the person."""

import asyncio
import socket

import pytest
from lfx.mcp.client import LangflowClient


@pytest.fixture
def closed_port() -> int:
    """A port that was just released, so nothing listens on it and a connection is refused."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _call(client: LangflowClient, method: str):
    calls = {
        "GET": lambda: client.get("/flows/"),
        "POST": lambda: client.post("/flows/", json_data={}),
        "PATCH": lambda: client.patch("/flows/x", json_data={}),
        "DELETE": lambda: client.delete("/flows/x"),
        "GET bytes": lambda: client.get_bytes("/files/x", max_bytes=10),
        "POST files": lambda: client.post_files("/files/", files=[("file", ("a.txt", b"a", "text/plain"))]),
    }
    return calls[method]()


@pytest.mark.parametrize("method", ["GET", "POST", "PATCH", "DELETE", "GET bytes", "POST files"])
async def test_a_refused_connection_names_the_server_address(method, closed_port):
    client = LangflowClient(server_url=f"http://127.0.0.1:{closed_port}", api_key="lf-test-key")

    with pytest.raises(RuntimeError) as caught:
        await _call(client, method)

    message = str(caught.value)
    assert message.startswith(f"{method.split()[0]} /")
    assert f"Langflow at http://127.0.0.1:{closed_port} did not answer" in message
    assert "LANGFLOW_SERVER_URL" in message
    assert "lf-test-key" not in message
    await client.aclose()


async def test_login_to_a_refused_server_names_the_server_address(closed_port):
    url = f"http://127.0.0.1:{closed_port}"
    client = LangflowClient(server_url=url, use_env_api_key=False)

    with pytest.raises(RuntimeError, match=f"^Login failed: Langflow at {url} did not answer"):
        await client.login("someone", "not-a-password")
    await client.aclose()


async def test_the_address_leaves_out_credentials_in_the_url(closed_port):
    url = f"http://admin:url-secret@127.0.0.1:{closed_port}/prefix?token=t1"
    client = LangflowClient(server_url=url, api_key="k")

    with pytest.raises(RuntimeError) as caught:
        await client.get("/flows/")

    message = str(caught.value)
    assert f"Langflow at http://127.0.0.1:{closed_port}/prefix did not answer" in message
    assert "url-secret" not in message
    assert "t1" not in message
    await client.aclose()


async def test_a_server_that_never_replies_is_reported_as_not_answering():
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    url = f"http://127.0.0.1:{listener.getsockname()[1]}"
    client = LangflowClient(server_url=url, api_key="k")
    try:
        with pytest.raises(RuntimeError) as caught:
            await client.post("/flows/", json_data={}, timeout=0.2)
    finally:
        await client.aclose()
        await asyncio.to_thread(listener.close)

    message = str(caught.value)
    assert message.startswith("POST /flows/ failed: ")
    assert f"Langflow at {url} did not answer (ReadTimeout)" in message
