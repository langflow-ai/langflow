"""Agent tool-catalog row settings are scrubbed by their component's field metadata, like node fields."""

from __future__ import annotations

import json
from copy import deepcopy
from importlib.resources import files

import pytest
from langflow.utils.flow_secrets import (
    UncarriedCredentialError,
    restore_redacted_flow_values,
    restore_request_variable_references,
    strip_flow_secrets,
    strip_secret_field_values,
    strip_secret_field_values_in_place,
)
from lfx.interface.components import component_cache

OWNER_KEY = "AKIAOWNERLITERAL0001"  # pragma: allowlist secret


def _read_file_entry() -> dict:
    index = json.loads((files("lfx") / "_assets" / "component_index.json").read_text())
    return next(components["File"] for _, components in index["entries"] if "File" in components)


@pytest.fixture
def registry(monkeypatch):
    """Publish the real Read File registry entry, as the server cache holds it after startup."""
    monkeypatch.setattr(component_cache, "all_types_dict", {"files_and_knowledge": {"File": _read_file_entry()}})
    monkeypatch.setattr(component_cache, "all_types_ready", True)


def _flow(settings: dict, *, component_type: str = "File", load_from_db: list | None = None) -> dict:
    row = {
        "id": "row-1",
        "component_type": component_type,
        "display_name": "Read File",
        "label": "Read File",
        "status": True,
        "settings": settings,
        "settings_load_from_db": load_from_db or [],
        "actions": [{"name": "load_files", "tags": ["load_files"], "status": True}],
    }
    template = {"tool_catalog": {"type": "tool_catalog", "_input_type": "ToolCatalogInput", "value": [row]}}
    return {"nodes": [{"id": "Agent-1", "data": {"id": "Agent-1", "type": "Agent", "node": {"template": template}}}]}


def _scrub(flow: dict) -> dict:
    scrubbed = strip_secret_field_values(flow)
    assert scrubbed is not None
    return scrubbed


def _settings(flow: dict) -> dict:
    return flow["nodes"][0]["data"]["node"]["template"]["tool_catalog"]["value"][0]["settings"]


@pytest.mark.usefixtures("registry")
def test_should_null_password_setting_literal_when_name_is_not_secret_shaped():
    flow = _flow({"aws_access_key_id": OWNER_KEY, "service_account_key": '{"k": 1}', "bucket_name": "docs"})

    settings = _settings(_scrub(flow))

    assert settings == {"aws_access_key_id": None, "service_account_key": None, "bucket_name": "docs"}
    assert _settings(flow)["aws_access_key_id"] == OWNER_KEY


@pytest.mark.usefixtures("registry")
def test_should_null_password_setting_in_export_envelope():
    envelope = {"name": "f", "data": _flow({"aws_access_key_id": OWNER_KEY, "aws_region": "us-east-1"})}

    settings = _settings(strip_flow_secrets(envelope, known_variable_names={"AWS_KEY"})["data"])

    assert settings == {"aws_access_key_id": None, "aws_region": "us-east-1"}


@pytest.mark.usefixtures("registry")
def test_should_keep_known_variable_reference_and_null_unknown_one_on_export():
    flow = _flow(
        {"aws_access_key_id": "NOT_A_VARIABLE", "aws_secret_access_key": "AWS_KEY"},
        load_from_db=["aws_access_key_id", "aws_secret_access_key"],
    )

    settings = _settings(strip_flow_secrets({"data": flow}, known_variable_names={"AWS_KEY"})["data"])

    assert settings == {"aws_access_key_id": None, "aws_secret_access_key": "AWS_KEY"}


@pytest.mark.usefixtures("registry")
def test_should_keep_secret_named_variable_reference_on_export():
    flow = _flow({"token": "MY_TOKEN_VAR"}, load_from_db=["token"])

    settings = _settings(strip_flow_secrets({"data": flow}, known_variable_names={"MY_TOKEN_VAR"})["data"])

    assert settings == {"token": "MY_TOKEN_VAR"}


@pytest.mark.usefixtures("registry")
def test_should_null_variable_reference_on_public_read():
    flow = _flow({"aws_access_key_id": "AWS_KEY"}, load_from_db=["aws_access_key_id"])

    assert _settings(_scrub(flow)) == {"aws_access_key_id": None}


@pytest.mark.usefixtures("registry")
def test_should_null_string_settings_when_component_type_is_unknown():
    flow = _flow({"google_cse_id": "cse-literal", "k": 4, "enabled": True}, component_type="NoSuchComponent")

    assert _settings(_scrub(flow)) == {"google_cse_id": None, "k": 4, "enabled": True}


def test_should_null_string_settings_when_registry_is_not_loaded(monkeypatch):
    monkeypatch.setattr(component_cache, "all_types_ready", False)
    flow = _flow({"aws_access_key_id": OWNER_KEY, "bucket_name": "docs"})

    assert _settings(_scrub(flow)) == {"aws_access_key_id": None, "bucket_name": None}


@pytest.mark.usefixtures("registry")
def test_should_null_setting_not_in_component_template():
    flow = _flow({"bucket_name": "docs", "stale_setting": "maybe-secret"})

    assert _settings(_scrub(flow)) == {"bucket_name": "docs", "stale_setting": None}


@pytest.mark.usefixtures("registry")
def test_should_restore_owner_secret_when_shared_editor_saves_scrubbed_flow():
    stored = _flow({"aws_access_key_id": OWNER_KEY, "bucket_name": "docs"})
    incoming = _scrub(stored)
    incoming["nodes"][0]["position"] = {"x": 5, "y": 5}
    assert _settings(incoming)["aws_access_key_id"] is None

    restored = restore_redacted_flow_values(incoming, stored)

    assert _settings(restored) == {"aws_access_key_id": OWNER_KEY, "bucket_name": "docs"}


@pytest.mark.usefixtures("registry")
def test_should_keep_editor_value_when_shared_editor_replaces_scrubbed_secret():
    stored = _flow({"aws_access_key_id": OWNER_KEY})
    incoming = _scrub(stored)
    assert _settings(incoming)["aws_access_key_id"] is None
    _settings(incoming)["aws_access_key_id"] = "AKIAEDITOROWN0000001"  # pragma: allowlist secret

    restored = restore_redacted_flow_values(incoming, stored)

    assert _settings(restored)["aws_access_key_id"] == "AKIAEDITOROWN0000001"  # pragma: allowlist secret


@pytest.mark.usefixtures("registry")
def test_should_refuse_packaging_password_setting_literal():
    flow = _flow({"aws_access_key_id": OWNER_KEY})

    with pytest.raises(UncarriedCredentialError):
        strip_secret_field_values_in_place(
            deepcopy(flow), variable_references=set(), known_variable_names=set(), reject_unknown_bindings=True
        )


@pytest.mark.usefixtures("registry")
def test_should_leave_flow_without_tool_catalog_unchanged():
    flow = {
        "nodes": [
            {
                "id": "Agent-1",
                "data": {"node": {"template": {"system_prompt": {"type": "str", "value": "be brief"}}}},
            }
        ]
    }

    assert strip_secret_field_values(flow) == flow


KEYED_TEMPLATE = {
    "api_key": {"name": "api_key", "password": True, "load_from_db": True, "value": "CATALOG_KEYED_DEFAULT"},
    "service_token": {"name": "service_token", "type": "str", "value": ""},
    "database_name": {"name": "database_name", "type": "str", "value": "default_db"},
    "query": {"name": "query", "tool_mode": True, "password": True, "value": "tool-filled"},
}


@pytest.fixture
def keyed_registry(monkeypatch):
    """A tool whose API key defaults to a global-variable name, as Cohere's and Bedrock's do."""
    monkeypatch.setattr(component_cache, "all_types_dict", {"tools": {"KeyedTool": {"template": KEYED_TEMPLATE}}})
    monkeypatch.setattr(component_cache, "all_types_ready", True)


def _keyed_flow(settings: dict, load_from_db: list | None = None) -> dict:
    return _flow(settings, component_type="KeyedTool", load_from_db=load_from_db)


@pytest.mark.usefixtures("keyed_registry")
def test_should_null_secret_default_of_unset_setting_on_public_read_as_a_node_field_is():
    flow = _keyed_flow({"database_name": "prod"})

    assert _settings(_scrub(flow)) == {"database_name": "prod", "api_key": None}
    assert _settings(flow) == {"database_name": "prod"}


@pytest.mark.usefixtures("keyed_registry")
def test_should_null_secret_named_setting_literal_like_a_node_field():
    flow = _keyed_flow({"service_token": "tok-literal", "database_name": "prod", "api_key": "sk-literal"})

    assert _settings(_scrub(flow)) == {"service_token": None, "database_name": "prod", "api_key": None}


@pytest.mark.usefixtures("keyed_registry")
def test_should_not_add_secret_default_on_export():
    flow = _keyed_flow({"database_name": "prod"})

    assert _settings(strip_flow_secrets({"data": flow})["data"]) == {"database_name": "prod"}


@pytest.mark.usefixtures("keyed_registry")
def test_should_drop_scrubber_null_when_shared_editor_saves_unset_setting_unchanged():
    stored = _keyed_flow({"database_name": "prod"})
    incoming = _scrub(stored)
    incoming["nodes"][0]["position"] = {"x": 5, "y": 5}

    restored = restore_redacted_flow_values(incoming, stored)

    assert _settings(restored) == {"database_name": "prod"}


@pytest.mark.usefixtures("keyed_registry")
def test_should_restore_listed_reference_only_when_request_supplies_it():
    stored = _keyed_flow({"api_key": "REQ_KEY"}, load_from_db=["api_key"])

    supplied, missing = _scrub(stored), _scrub(stored)
    restore_request_variable_references(stored, supplied, {"REQ_KEY": "caller-value"})
    restore_request_variable_references(stored, missing, {"OTHER": "caller-value"})

    assert _settings(supplied)["api_key"] == "REQ_KEY"
    assert _settings(missing)["api_key"] is None


@pytest.mark.usefixtures("keyed_registry")
def test_should_not_restore_unlisted_literal_even_when_request_names_it():
    stored = _keyed_flow({"api_key": "sk-literal-shaped-like-a-name"})
    sanitized = _scrub(stored)

    restore_request_variable_references(stored, sanitized, {"sk-literal-shaped-like-a-name": "x"})

    assert _settings(sanitized)["api_key"] is None


@pytest.mark.usefixtures("keyed_registry")
def test_should_not_restore_reference_into_a_row_with_another_id():
    stored = _keyed_flow({"api_key": "REQ_KEY"}, load_from_db=["api_key"])
    sanitized = _scrub(stored)
    sanitized["nodes"][0]["data"]["node"]["template"]["tool_catalog"]["value"][0]["id"] = "row-2"

    restore_request_variable_references(stored, sanitized, {"REQ_KEY": "caller-value"})

    assert _settings(sanitized)["api_key"] is None


@pytest.mark.usefixtures("keyed_registry")
@pytest.mark.parametrize(
    ("request_variables", "expected"), [({"CATALOG_KEYED_DEFAULT": "v"}, {}), ({}, {"api_key": None})]
)
def test_should_unset_secret_default_only_when_request_supplies_it(request_variables, expected):
    stored = _keyed_flow({})
    sanitized = _scrub(stored)

    restore_request_variable_references(stored, sanitized, request_variables)

    assert _settings(sanitized) == expected
