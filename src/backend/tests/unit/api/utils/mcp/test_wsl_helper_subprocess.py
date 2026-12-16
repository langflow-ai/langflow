"""The WSL helpers read their child's output, and kill and reap the child when the request is cancelled.

``CancelledError`` is not an ``OSError``, so the helpers' ``except OSError`` let it through and the
child kept running with its pipes open: each cancelled call leaked a process and three descriptors.
"""

import asyncio
import sys
from pathlib import Path

import pytest
from langflow.api.utils.mcp import config_utils
from langflow.api.v1 import mcp_projects

WSL_UNAME = type("Uname", (), {"release": "5.15.153.1-microsoft-standard-WSL2"})()
SLOW_CHILD = "import time; time.sleep(30)"


@pytest.fixture
async def wsl_children(monkeypatch):
    """Run the helpers as on WSL, with each command replaced by a real Python child running ``script``."""
    spawned: list[asyncio.subprocess.Process] = []
    script = {"code": SLOW_CHILD}
    real_exec = asyncio.create_subprocess_exec

    async def child_exec(*_args, **kwargs):
        proc = await real_exec(sys.executable, "-c", script["code"], **kwargs)
        spawned.append(proc)
        return proc

    monkeypatch.setattr(config_utils.platform, "system", lambda: "Linux")
    monkeypatch.setattr(config_utils.platform, "uname", lambda: WSL_UNAME)
    for module in (config_utils, mcp_projects):
        monkeypatch.setattr(module, "create_subprocess_exec", child_exec)
    yield spawned, script
    for proc in spawned:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


@pytest.mark.parametrize(
    "call",
    [
        lambda: config_utils.get_url_by_os("localhost", 7860, "http://localhost:7860/api/v1/mcp/project/p1/streamable"),
        lambda: mcp_projects.get_config_path("claude"),
    ],
    ids=["get_url_by_os", "get_config_path"],
)
async def test_a_cancelled_wsl_helper_kills_and_reaps_its_child(wsl_children, call):
    spawned, _ = wsl_children

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(call(), timeout=0.5)

    assert len(spawned) == 1
    assert spawned[0].returncode is not None, "the child must not outlive the cancelled request"


async def test_get_url_by_os_uses_the_wsl_ip_the_child_prints(wsl_children):
    _, script = wsl_children
    script["code"] = "print('172.20.1.5 10.0.0.2')"

    url = await config_utils.get_url_by_os("localhost", 7860, "http://localhost:7860/api/v1/mcp/project/p1/streamable")

    assert url == "http://172.20.1.5:7860/api/v1/mcp/project/p1/streamable"


async def test_get_config_path_uses_the_windows_user_the_child_prints(wsl_children):
    _, script = wsl_children
    script["code"] = "print('alice')"

    path = await mcp_projects.get_config_path("claude")

    assert path == Path("/mnt/c/Users/alice/AppData/Roaming/Claude/claude_desktop_config.json")
