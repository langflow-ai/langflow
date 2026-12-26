"""Data rules: keys typed into the flow, secrets and personal data in text, risky URLs."""

from __future__ import annotations

from typing import Any

import pytest
from lfx.mcp.flow_scan.scanner import scan_flow

from tests.unit.mcp.flow_scan.flows import agent, field, flow, node


def fake_key() -> str:
    return "sk-" + "proj-" + ("Ab3" * 12)


def findings(flow_json: dict[str, Any], rule: str) -> list[dict[str, Any]]:
    return [finding for finding in scan_flow(flow_json)["findings"] if finding["rule"] == rule]


def model(**template: dict[str, Any]) -> dict[str, Any]:
    return node("OpenAIModel", class_name="OpenAIModelComponent", name="OpenAI", template=template)


def test_a_literal_key_in_a_password_field_is_high_and_never_echoed() -> None:
    key = fake_key()

    report = scan_flow(flow([model(api_key=field(key, password=True, load_from_db=False))]))

    [finding] = [f for f in report["findings"] if f["rule"] == "secret-stored-in-flow"]
    assert finding["severity"] == "high"
    assert finding["field"] == "api_key"
    assert key not in str(report)


def test_a_key_in_an_unmasked_field_named_like_a_secret_is_critical() -> None:
    custom = node("MyTool", class_name="MyToolComponent", template={"api_key": field(fake_key())})

    [finding] = findings(flow([custom]), "secret-stored-in-flow")

    assert finding["severity"] == "critical"


@pytest.mark.parametrize(
    "spec",
    [
        field("OPENAI_API_KEY", password=True, load_from_db=True),
        field("My OpenAI key", password=True, load_from_db=True),
        field("OPENAI_API_KEY", password=True, load_from_db=False),
        field("", password=True),
        field(None, password=True),
        field("test", password=True, load_from_db=False),
        field("changeme", password=True, load_from_db=False),
        field("{api_key}", password=True, load_from_db=False),
    ],
)
def test_global_variables_and_empty_fields_are_not_typed_keys(spec: dict[str, Any]) -> None:
    assert findings(flow([model(api_key=spec)]), "secret-stored-in-flow") == []


def test_a_secret_written_in_a_prompt_is_critical_and_masked() -> None:
    key = fake_key()
    owner = agent(system_prompt=f"Call the billing API with {key} when asked.")

    report = scan_flow(flow([owner]))

    [finding] = [f for f in report["findings"] if f["rule"] == "secret-in-text"]
    assert finding["severity"] == "critical"
    assert finding["field"] == "system_prompt"
    assert key not in str(report)


def test_stock_component_code_is_not_scanned_but_edited_code_is() -> None:
    code = "API = '" + fake_key() + "'"
    stock = node("Parser", class_name="ParserComponent", template={"code": field(code)})
    edited = node("Parser", class_name="ParserComponent", template={"code": field(code)}, edited=True)

    assert findings(flow([stock]), "secret-in-text") == []
    assert findings(flow([edited]), "secret-in-text")


def test_personal_data_severity_depends_on_the_kind() -> None:
    emails = agent(system_prompt="Escalate to joana.lima@empresa.com.br.")
    documents = agent(system_prompt="The VIP customer has CPF 529.982.247-25.")

    [low] = findings(flow([emails]), "personal-data-in-flow")
    [medium] = findings(flow([documents]), "personal-data-in-flow")

    assert low["severity"] == "low"
    assert medium["severity"] == "medium"
    assert "529.982.247-25" not in medium["evidence"]


def test_personal_data_in_table_rows_is_found() -> None:
    table = node(
        "CreateList", class_name="CreateListComponent", template={"rows": field([{"email": "rui.alves@gmail.com"}])}
    )

    assert findings(flow([table]), "personal-data-in-flow")


def test_a_credential_in_an_mcp_server_header_is_found_and_masked() -> None:
    token = "a1B2" * 6
    config = {"url": "https://mcp.example.org/mcp", "headers": {"Authorization": "Bear" + "er " + token}}
    tools = node(
        "MCPTools", class_name="MCPToolsComponent", template={"mcp_server": field({"name": "x", "config": config})}
    )

    report = scan_flow(flow([tools]))

    assert [f for f in report["findings"] if f["rule"] == "secret-in-text"]
    assert token not in str(report)


def test_a_url_with_a_token_is_flagged() -> None:
    request = node(
        "APIRequest",
        class_name="APIRequestComponent",
        template={"url_input": field("https://api.example.org/data?access_" + "token=" + "Ab3Ab3Ab3Ab3")},
    )

    [finding] = findings(flow([request]), "credential-in-url")

    assert finding["evidence"] == "'access_token' query parameter"


def test_a_fetch_component_calling_cloud_metadata_is_flagged() -> None:
    request = node(
        "APIRequest",
        class_name="APIRequestComponent",
        template={"url_input": field("http://169.254.169.254/latest/meta-data/")},
    )

    [finding] = findings(flow([request]), "request-to-internal-host")

    assert finding["evidence"] == "169.254.169.254"


def test_an_internal_url_mentioned_in_a_prompt_is_not_a_request() -> None:
    owner = agent(system_prompt="Docs live at http://10.0.0.5/wiki")

    assert findings(flow([owner]), "request-to-internal-host") == []


def test_a_real_key_pasted_over_a_variable_binding_is_found() -> None:
    key = fake_key()

    [finding] = findings(flow([model(api_key=field(key, password=True, load_from_db=True))]), "secret-stored-in-flow")

    assert key not in str(finding)


def test_personal_data_in_a_flow_anyone_can_read_is_one_level_higher() -> None:
    emails = agent(system_prompt="Escalate to joana.lima@empresa.com.br.")
    documents = agent(system_prompt="The VIP customer has CPF 529.982.247-25.")

    [email] = findings(flow([emails], access_type="PUBLIC"), "personal-data-in-flow")
    [cpf] = findings(flow([documents], access_type="PUBLIC"), "personal-data-in-flow")

    assert (email["severity"], cpf["severity"]) == ("medium", "high")
    assert "anyone with the link" in email["evidence"]
