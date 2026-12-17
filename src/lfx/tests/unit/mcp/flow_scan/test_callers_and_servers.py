"""Who can start a run on which server: refusals per channel, A2A and shares, settings, and flows run as tools."""

from __future__ import annotations

from typing import Any

import pytest
from lfx.mcp.flow_scan.scanner import scan_flow

from tests.unit.mcp.flow_scan.flows import (
    agent,
    chat_input,
    chat_output,
    edge,
    field,
    flow,
    gmail_send,
    node,
    tool_edge,
)


def findings(flow_json: dict[str, Any], rule: str, **scan: Any) -> list[dict[str, Any]]:
    return [finding for finding in scan_flow(flow_json, **scan)["findings"] if finding["rule"] == rule]


def repl() -> dict[str, Any]:
    return node("PythonREPLComponent", class_name="PythonREPLComponent", name="Python REPL")


def webhook() -> dict[str, Any]:
    return node("Webhook", class_name="WebhookComponent", name="Webhook")


def slack() -> dict[str, Any]:
    return node("ext:slack:SlackSendMessage@official", class_name="SlackSendMessageComponent", name="Slack")


def gmail_reader() -> dict[str, Any]:
    return node("ext:google:GmailLoaderComponent@official", class_name="GmailLoaderComponent", name="Inbox")


def coding_agent(**settings: Any) -> dict[str, Any]:
    source, owner, tool = chat_input(), agent(), repl()
    return flow([source, owner, tool], [edge(source, owner, "input_value"), tool_edge(tool, owner)], **settings)


@pytest.mark.parametrize(("version", "severity"), [("1.11.4", "critical"), ("1.11.5", "high")])
def test_open_mcp_projects_refuse_code_from_1_11_5(version: str, severity: str) -> None:
    exposed = coding_agent(mcp_enabled=True)

    [finding] = findings(exposed, "code-runs-on-server", version=version, project_auth="none")

    assert finding["severity"] == severity


@pytest.mark.parametrize(("version", "severity"), [("1.11.1", "critical"), ("1.11.2", "high")])
def test_open_a2a_projects_refuse_code_from_1_11_2(version: str, severity: str) -> None:
    exposed = coding_agent(a2a_enabled=True)
    on = {"a2a_enabled": True}

    [finding] = findings(exposed, "code-runs-on-server", version=version, project_auth="unset", config=on)

    assert finding["severity"] == severity


@pytest.mark.parametrize(
    ("project_auth", "config", "exposure"),
    [
        ("unset", {"a2a_enabled": True}, ["A2A agent"]),
        ("none", {"a2a_enabled": True}, ["MCP tool", "A2A agent"]),
        ("unset", {"a2a_enabled": False}, ["owner only"]),
        ("apikey", {"a2a_enabled": True}, ["owner only"]),
    ],
)
def test_a2a_is_open_when_the_project_sets_no_authentication_and_the_server_serves_it(
    project_auth: str, config: dict[str, Any], exposure: list[str]
) -> None:
    report = scan_flow(flow([agent()], mcp_enabled=True, a2a_enabled=True), project_auth=project_auth, config=config)

    assert report["flow"]["exposure"] == exposure


@pytest.mark.parametrize(
    ("access_type", "share", "version", "exposure", "unknown"),
    [
        ("PRIVATE", "execute", "1.11.6", ["owner only"], False),
        ("PUBLIC", "execute", "1.11.6", ["public link"], False),
        ("PRIVATE", "execute", "1.13.3", ["public link"], False),
        ("PRIVATE", "execute", "1.13.4", ["owner only"], True),
        ("PRIVATE", "read", "1.13.3", ["owner only"], False),
        ("PRIVATE", "execute", "1.14.0", ["owner only"], True),
        ("PRIVATE", "execute", "1.15.0", ["owner only"], True),
        ("PRIVATE", "execute", None, ["owner only"], True),
        ("PUBLIC", "read", "1.15.0", ["owner only"], False),
        ("PUBLIC", "admin", "1.15.0", ["public link"], False),
        ("PUBLIC", None, "1.15.0", ["public link"], False),
    ],
)
def test_a_public_share_decides_the_link_while_it_is_in_force(
    access_type: str, share: str | None, version: str | None, exposure: list[str], *, unknown: bool
) -> None:
    report = scan_flow(flow([agent()], access_type=access_type), public_share=share, version=version)

    assert report["flow"]["exposure"] == exposure
    assert any("has a public share" in limit for limit in report["limits"]) is unknown


def test_a_flow_anyone_can_read_but_not_run_still_exposes_its_personal_data() -> None:
    emails = agent(system_prompt="Escalate to joana.lima@empresa.com.br.")

    report = scan_flow(flow([emails], access_type="PUBLIC"), public_share="read", version="1.15.0")

    [finding] = [f for f in report["findings"] if f["rule"] == "personal-data-in-flow"]
    assert finding["severity"] == "medium"


@pytest.mark.parametrize(("version", "refused"), [("1.11.0", True), ("1.10.1", False)])
def test_webhooks_refuse_a_flow_that_pauses_for_a_person(version: str, *, refused: bool) -> None:
    approved = [{"name": "send_email", "status": True, "approval_actions": ["approve", "reject"]}]
    hook, owner, mail = webhook(), agent(), gmail_send(tool_actions=approved)
    hooked = flow([hook, owner, mail], [edge(hook, owner, "input_value"), tool_edge(mail, owner)], webhook=True)

    report = scan_flow(hooked, version=version)

    limits = [limit for limit in report["limits"] if "pauses for a person" in limit]
    assert bool(limits) is refused


def test_with_custom_components_off_the_server_runs_no_code() -> None:
    restricted = {"allow_custom_components": False}
    edited = node("Parser", class_name="ParserComponent", edited=True)
    reader, owner, tool = gmail_reader(), agent(), repl()
    wired = flow([reader, owner, tool, edited], [tool_edge(reader, owner), tool_edge(tool, owner)])

    report = scan_flow(wired, config=restricted)

    rules = {finding["rule"] for finding in report["findings"]}
    assert not rules & {"code-runs-on-server", "custom-component-code", "lethal-trifecta", "actions-without-approval"}
    assert {"code-runs-on-server", "lethal-trifecta"} <= {f["rule"] for f in scan_flow(wired)["findings"]}


def test_admin_only_code_and_unread_settings_are_named_in_the_limits() -> None:
    admin_only = scan_flow(coding_agent(), config={"custom_component_admin_only": True})["limits"]
    unread = scan_flow(coding_agent())["limits"]

    assert any("only administrators can run code" in limit for limit in admin_only)
    assert any("settings could not be read" in limit for limit in unread)
    assert not any("settings could not be read" in limit for limit in admin_only)


def test_an_inbound_webhook_trigger_delivers_each_event_in_its_own_session() -> None:
    def triggered(*, share: bool) -> dict[str, Any]:
        trigger = node(
            "InboundWebhookTrigger", class_name="InboundWebhookTrigger", template={"share_session": field(share)}
        )
        owner, out, send = agent(), chat_output(), slack()
        wired = [edge(trigger, owner, "input_value"), edge(owner, out, "input_value"), tool_edge(send, owner)]
        return flow([trigger, owner, out, send], wired)

    assert scan_flow(triggered(share=False))["flow"]["exposure"] == ["external event trigger"]
    assert findings(triggered(share=False), "shared-conversation-memory") == []
    [shared] = findings(triggered(share=True), "shared-conversation-memory")
    assert shared["severity"] == "high"


def test_what_a_flow_run_as_a_tool_does_counts_for_the_agent_that_runs_it() -> None:
    child_id = "11111111-2222-3333-4444-555555555555"
    reader, result = gmail_reader(), node("ChatOutput", class_name="ChatOutput")
    child = flow([reader, result], [edge(reader, result, "input_value")])
    hook, owner, send = webhook(), agent(), slack()
    runner = node(
        "RunFlow", class_name="RunFlowComponent", name="Inbox lookup", template={"flow_id_selected": field(child_id)}
    )
    parent = flow(
        [hook, owner, runner, send],
        [edge(hook, owner, "input_value"), tool_edge(runner, owner), tool_edge(send, owner)],
        webhook=True,
    )

    [finding] = findings(parent, "lethal-trifecta", called_flows={child_id: child})
    unread = scan_flow(parent)

    assert finding["severity"] == "critical"
    assert not [f for f in unread["findings"] if f["rule"] == "lethal-trifecta"]
    assert any("could not be read, so what they do was not counted" in limit for limit in unread["limits"])


def test_smart_transform_is_no_way_out_unless_it_runs_old_code() -> None:
    files = node("File", class_name="FileComponent", name="File")
    save = node("SaveToFile", class_name="SaveToFileComponent")

    def transform(code: str) -> dict[str, Any]:
        template = {"code": field(code), "llm": field(None)}
        smart = node("Smart Transform", class_name="LambdaFilterComponent", template=template)
        return flow([files, smart, save], [edge(files, smart, "data"), edge(smart, save, "input")])

    assert findings(transform("eval(lambda_text, {'__builtins__': safe_builtins()})"), "lethal-trifecta") == []
    assert findings(transform("result = eval(lambda_text)"), "lethal-trifecta")


def test_toolguard_policies_run_code_written_from_your_policy_text() -> None:
    policies, owner = node("Policies", class_name="PoliciesComponent"), agent()

    [finding] = findings(flow([policies, owner], [tool_edge(policies, owner)]), "code-runs-on-server")

    assert finding["severity"] == "low"


def test_refusal_reasons_name_custom_components_and_local_mcp_servers() -> None:
    custom = node("CustomComponent", class_name="CustomComponent", name="My step")
    local = node("MCPTools", class_name="MCPToolsComponent", name="Local tools")
    local["data"]["node"]["template"]["mcp_server"] = field({"name": "s", "config": {"command": "uvx", "args": ["x"]}})

    custom_limits = scan_flow(flow([custom, agent()], access_type="PUBLIC"), version="1.15.0")["limits"]
    local_limits = scan_flow(flow([local, agent()], access_type="PUBLIC"), version="1.15.0")["limits"]

    assert any("My step is a custom component" in limit for limit in custom_limits)
    assert any("Local tools starts a local MCP server" in limit for limit in local_limits)


def test_a_refusal_limit_masks_the_component_name() -> None:
    named = node("PythonREPLComponent", class_name="PythonREPLComponent", name="Atendimento 529.982.247-25")

    limits = scan_flow(flow([named, agent()], access_type="PUBLIC"), version="1.15.0")["limits"]

    assert any("refuses to run this flow" in limit for limit in limits)
    assert not any("529.982.247-25" in limit for limit in limits)
