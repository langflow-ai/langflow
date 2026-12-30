import copy
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import langflow
import pytest
from jsonschema import Draft202012Validator
from langflow.helpers.flow import json_schema_from_flow


@pytest.mark.parametrize("method", ["patch", "put"])
@pytest.mark.parametrize("enabled", [True, False])
async def test_save_returns_mcp_warnings_without_blocking(client, logged_in_headers, method, enabled):
    starter = Path(langflow.__file__).parent / "initial_setup" / "starter_projects" / "Basic Prompting.json"
    original = json.loads(starter.read_text(encoding="utf-8"))["data"]
    draft = copy.deepcopy(original)
    chat_input = next(node for node in draft["nodes"] if node["id"].startswith("ChatInput-"))
    chat_input["data"]["node"]["template"]["input_value"]["required"] = True
    old_schema = json_schema_from_flow(SimpleNamespace(data=original))
    new_schema = json_schema_from_flow(SimpleNamespace(data=draft))
    assert "input_value" not in old_schema["required"]
    assert "input_value" in new_schema["required"]

    name = f"mcp-schema-{uuid4()}"
    created = await client.post(
        "api/v1/flows/", json={"name": name, "data": original, "mcp_enabled": enabled}, headers=logged_in_headers
    )
    assert created.status_code == 201, created.text
    flow_id = created.json()["id"]
    assert not created.json().get("mcp_schema_warnings")
    payload = {"data": draft}
    if method == "put":
        payload["name"] = name
    saved = await getattr(client, method)(f"api/v1/flows/{flow_id}", json=payload, headers=logged_in_headers)
    assert saved.status_code == 200, saved.text
    warnings = saved.json().get("mcp_schema_warnings", [])
    if enabled:
        assert len(warnings) == 1
        warning = warnings[0]
        assert warning["field"] == "input_value"
        assert warning["kind"] == "optional_to_required"
        assert Draft202012Validator(old_schema).is_valid(warning["witness"])
        assert not Draft202012Validator(new_schema).is_valid(warning["witness"])
    else:
        assert not warnings

    read = await client.get(f"api/v1/flows/{flow_id}", headers=logged_in_headers)
    assert read.status_code == 200, read.text
    assert json_schema_from_flow(SimpleNamespace(data=read.json()["data"])) == new_schema
    assert not read.json().get("mcp_schema_warnings")
    repeated = await getattr(client, method)(f"api/v1/flows/{flow_id}", json=payload, headers=logged_in_headers)
    assert repeated.status_code == 200, repeated.text
    assert not repeated.json().get("mcp_schema_warnings")
