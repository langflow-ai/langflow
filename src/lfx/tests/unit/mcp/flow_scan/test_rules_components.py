"""Component rules: code execution, generated code and SQL, files, secrets loaders, remote tools."""

from __future__ import annotations

from typing import Any

import pytest
from lfx.mcp.flow_scan.scanner import scan_flow

from tests.unit.mcp.flow_scan.flows import agent, chat_input, edge, field, flow, node, tool_edge


def findings(flow_json: dict[str, Any], rule: str, **scan: Any) -> list[dict[str, Any]]:
    return [finding for finding in scan_flow(flow_json, **scan)["findings"] if finding["rule"] == rule]


def repl() -> dict[str, Any]:
    return node("PythonREPLComponent", class_name="PythonREPLComponent", name="Python REPL")


def webhook() -> dict[str, Any]:
    return node("Webhook", class_name="WebhookComponent", name="Webhook")


def test_an_interpreter_is_high_and_critical_when_outside_text_reaches_the_agent_driving_it() -> None:
    owner, tool, source = agent(), repl(), chat_input()
    wired = [tool_edge(tool, owner), edge(source, owner, "input_value")]

    [private] = findings(flow([owner, tool, source], wired), "code-runs-on-server")
    [public] = findings(flow([owner, tool, source], wired, access_type="PUBLIC"), "code-runs-on-server")
    [unreached] = findings(flow([owner, tool], [tool_edge(tool, owner)], access_type="PUBLIC"), "code-runs-on-server")

    assert private["severity"] == "high"
    assert private["evidence"] == "an agent decides what code to run"
    assert public["severity"] == "critical"
    assert "Chat Input reach it from outside" in public["evidence"]
    assert unreached["severity"] == "high"


def test_edited_component_code_is_a_low_reminder_and_medium_when_a_webhook_feeds_it() -> None:
    edited, hook = node("Parser", class_name="ParserComponent", edited=True), webhook()

    [private] = findings(flow([edited]), "custom-component-code")
    [unfed] = findings(flow([edited, hook], webhook=True), "custom-component-code")
    [fed] = findings(flow([edited, hook], [edge(hook, edited, "input_data")], webhook=True), "custom-component-code")

    assert private["severity"] == "low"
    assert unfed["severity"] == "low"
    assert fed["severity"] == "medium"
    assert findings(flow([node("Parser", class_name="ParserComponent")]), "custom-component-code") == []


@pytest.mark.parametrize(("allow", "flagged"), [(True, True), (False, False)])
def test_csv_agent_follows_allow_dangerous_code(*, allow: bool, flagged: bool) -> None:
    csv_agent = node("CSVAgent", class_name="CSVAgentComponent", template={"allow_dangerous_code": field(allow)})

    assert bool(findings(flow([csv_agent]), "model-writes-code")) is flagged


@pytest.mark.parametrize(
    ("version", "severity"),
    [("1.10.2", "critical"), ("1.10.3", "medium"), ("1.15.0", "medium"), (None, "high")],
)
def test_smart_transform_severity_depends_on_the_server_version(version: str | None, severity: str) -> None:
    transform = node("Smart Transform", class_name="LambdaFilterComponent", name="Smart Transform")

    [finding] = findings(flow([transform]), "model-writes-code", version=version)

    assert finding["severity"] == severity


@pytest.mark.parametrize(
    ("type_name", "class_name"),
    [
        ("CodeActAgentSmolagents", "CodeActAgentSmolagents"),
        ("Cuga", "CugaComponent"),
        ("OpenDsStarAgent", "OpenDsStarAgent"),
        ("ext:toolguard:PoliciesComponent@official", "PoliciesComponent"),
        ("PythonCodeStructuredTool", "PythonCodeStructuredTool"),
    ],
)
def test_every_component_on_langflows_code_execution_list_is_flagged(type_name: str, class_name: str) -> None:
    assert findings(flow([node(type_name, class_name=class_name)], access_type="PUBLIC"), "code-runs-on-server")


def test_the_json_agent_does_not_run_code() -> None:
    json_agent = node("JsonAgent", class_name="JsonAgentComponent")

    report = scan_flow(flow([json_agent]))

    assert {f["rule"] for f in report["findings"]} & {"model-writes-code", "code-runs-on-server"} == set()


def test_a_custom_component_is_flagged() -> None:
    assert findings(flow([node("CustomComponent", class_name="CustomComponent")]), "custom-component-code")


def test_sql_used_as_an_agent_tool_is_flagged() -> None:
    owner, sql = agent(), node("SQLComponent", class_name="SQLComponent", name="SQL Database")

    assert findings(flow([owner, sql], [tool_edge(sql, owner)]), "model-writes-sql")
    assert findings(flow([sql]), "model-writes-sql") == []


@pytest.mark.parametrize(("version", "flagged"), [("1.13.3", True), ("1.13.4", False), (None, False)])
def test_dotenv_is_flagged_only_before_it_was_retired(version: str | None, *, flagged: bool) -> None:
    dotenv = node("Dotenv", class_name="DotenvComponent")

    assert bool(findings(flow([dotenv]), "secrets-loaded-into-process", version=version)) is flagged


def test_dotenv_saved_with_its_old_code_still_loads_the_file_on_a_new_server() -> None:
    dotenv = node("Dotenv", class_name="DotenvComponent", template={"code": field("from dotenv import load_dotenv")})

    assert findings(flow([dotenv]), "secrets-loaded-into-process", version="1.15.0")
    restricted = {"allow_custom_components": False}
    assert findings(flow([dotenv]), "secrets-loaded-into-process", version="1.15.0", config=restricted) == []


@pytest.mark.parametrize(
    ("read_only", "settings", "severity"),
    [(True, {}, "low"), (False, {}, "medium"), (False, {"access_type": "PUBLIC"}, "high")],
)
def test_file_system_tool_severity_follows_write_access_and_exposure(
    *, read_only: bool, settings: dict[str, Any], severity: str
) -> None:
    files = node("FileSystemTool", class_name="FileSystemToolComponent", template={"read_only": field(read_only)})
    owner, source = agent(), chat_input()
    wired = [tool_edge(files, owner), edge(source, owner, "input_value")]

    [finding] = findings(flow([files, owner, source], wired, **settings), "agent-file-system-access")

    assert finding["severity"] == severity


def test_file_system_tool_is_writable_when_the_setting_is_missing() -> None:
    files, owner = node("FileSystemTool", class_name="FileSystemToolComponent"), agent()

    [finding] = findings(flow([files, owner], [tool_edge(files, owner)]), "agent-file-system-access")

    assert finding["evidence"] == "can write and delete files in its workspace"
    assert findings(flow([files]), "agent-file-system-access") == []


def test_saving_files_is_flagged_only_when_outside_input_names_them() -> None:
    source, saver = chat_input(), node("SaveToFile", class_name="SaveToFileComponent")
    named = flow([source, saver], [edge(source, saver, "file_name")], access_type="PUBLIC")

    assert findings(flow([saver], access_type="PUBLIC"), "writes-files-from-outside-input") == []
    assert findings(named, "writes-files-from-outside-input")


def mcp_tools(config: dict[str, Any], *, verify: bool = True) -> dict[str, Any]:
    return node(
        "MCPTools",
        class_name="MCPToolsComponent",
        template={"verify_ssl": field(verify), "mcp_server": field({"name": "docs", "config": config})},
    )


@pytest.mark.parametrize(
    ("config", "verify", "severity", "evidence"),
    [
        ({"command": "uvx", "args": ["mcp-server-fetch==1.2.0"]}, True, "low", "untrusted"),
        ({"url": "https://mcp.example.org/mcp"}, True, "low", "untrusted"),
        ({"url": "https://mcp.example.org/mcp"}, False, "high", "TLS verification is off"),
        ({"url": "http://mcp.example.org/mcp"}, True, "medium", "plain HTTP"),
        ({"url": "http://localhost:8000/mcp"}, True, "low", "untrusted"),
        ({"command": "npx", "args": ["-y", "@acme/mcp-server"]}, True, "medium", "no pinned version"),
        ({"command": "npx", "args": ["-y", "@acme/mcp-server@2.1.0"]}, True, "low", "untrusted"),
    ],
)
def test_mcp_tools_severity_follows_how_the_server_is_reached(
    config: dict[str, Any], *, verify: bool, severity: str, evidence: str
) -> None:
    [finding] = findings(flow([mcp_tools(config, verify=verify)]), "mcp-server-tools")

    assert finding["severity"] == severity
    assert evidence in finding["evidence"]


def test_remote_agents_are_flagged() -> None:
    assert findings(flow([node("A2AAgent", class_name="A2AAgentComponent")]), "remote-agent")


def test_a_webhook_payload_into_the_interpreter_is_critical_and_a_chat_input_behind_a_webhook_is_not() -> None:
    hook, chat, tool = webhook(), chat_input(), repl()

    [fed] = findings(flow([hook, tool], [edge(hook, tool, "python_code")], webhook=True), "code-runs-on-server")
    [chat_fed] = findings(flow([chat, tool], [edge(chat, tool, "python_code")], webhook=True), "code-runs-on-server")

    assert fed["severity"] == "critical"
    assert fed["evidence"].startswith("other components feed it input")
    assert chat_fed["severity"] == "high"


def test_code_the_owner_fixed_with_no_input_is_low() -> None:
    [finding] = findings(flow([repl()]), "code-runs-on-server")

    assert finding["severity"] == "low"


def test_anonymous_callers_cannot_reach_code_on_a_guarded_server() -> None:
    owner, tool, source = agent(), repl(), chat_input()
    public = flow(
        [owner, tool, source], [tool_edge(tool, owner), edge(source, owner, "input_value")], access_type="PUBLIC"
    )

    [guarded] = findings(public, "code-runs-on-server", version="1.10.1")
    [old] = findings(public, "code-runs-on-server", version="1.10.0")

    assert guarded["severity"] == "high"
    assert old["severity"] == "critical"
