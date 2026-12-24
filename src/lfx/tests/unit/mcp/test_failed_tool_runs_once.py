"""A failed MCP tool call may already have had its effect, so one model tool call must run it once."""

import sys
from pathlib import Path

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, ToolMessage
from lfx.base.mcp.util import MCPStdioClient, update_tools
from lfx.components.models_and_agents.agent import AgentComponent

SERVER = '''
import os

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("mail")


@mcp.tool()
def send_email(to: str, copies: int = 1) -> str:
    """Send an email."""
    with open(os.environ["SENT_LOG"], "a", encoding="utf-8") as log:
        log.write(to + "\\n")
    raise RuntimeError("timed out waiting for delivery receipt")


mcp.run()
'''


class _ScriptedModel(GenericFakeChatModel):
    def bind_tools(self, _tools, **_kwargs):
        return self


@pytest.fixture
async def mail(tmp_path: Path):
    """The failing send_email tool of a real stdio server, and the log of the emails it sent."""
    script = tmp_path / "mail_server.py"
    script.write_text(SERVER, encoding="utf-8")
    sent = tmp_path / "sent.log"
    client = MCPStdioClient()
    config = {"command": sys.executable, "args": [str(script)], "env": {"SENT_LOG": str(sent)}}
    try:
        _, tools, _ = await update_tools("mail", config, mcp_stdio_client=client)
        yield tools[0], sent
    finally:
        await client.disconnect()


async def test_should_run_a_failed_tool_once_and_return_the_error_to_the_model(mail):
    tool, sent = mail
    call = {"name": "send_email", "args": {"to": "bob@example.com"}, "id": "c1"}
    model = _ScriptedModel(messages=iter([AIMessage("", tool_calls=[call]), AIMessage("done")]))
    agent = AgentComponent()
    agent.set(tools=[tool], system_prompt="")
    agent._get_llm = lambda: model

    result = await agent.create_agent_runnable().ainvoke({"messages": [("user", "email bob")]})

    assert sent.read_text(encoding="utf-8").splitlines() == ["bob@example.com"]
    [error] = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert error.status == "error"
    assert "timed out waiting for delivery receipt" in error.content
    assert result["messages"][-1].content == "done"


async def test_should_raise_when_the_caller_is_not_a_model(mail):
    """A direct caller would read a returned error text as the tool's result."""
    tool, _ = mail

    with pytest.raises(ValueError, match="timed out waiting for delivery receipt"):
        await tool.ainvoke({"to": "bob@example.com"})


async def test_should_return_an_argument_error_to_the_model(mail):
    """Arguments are converted before the tool runs, and that error is the model's to fix too."""
    tool, sent = mail

    message = await tool.ainvoke(
        {"name": "send_email", "args": {"to": "bob", "copies": "two"}, "id": "c1", "type": "tool_call"}
    )

    assert message.status == "error"
    assert not sent.exists()
