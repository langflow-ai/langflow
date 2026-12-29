"""Credential checks for the API Request component."""

from unittest.mock import patch

import pytest
from lfx.components.data_source.api_request import APIRequestComponent
from lfx.interface.initialize.loading import load_from_env_vars
from pydantic import SecretStr


def _load_headers(component, rows):
    params = {"headers": rows, "headers_load_from_db_columns": ["value"]}
    return load_from_env_vars(params, ["table:headers"], custom_component=component)["headers"]


@pytest.mark.parametrize("name", ["X-API-Key", "X-Custom"])
async def test_bound_header_checks_destination_before_client_creation(monkeypatch, name):
    value = "fixture-operator-value"
    monkeypatch.setenv("HEADER_VALUE", value)
    monkeypatch.setattr("lfx.base.models.provider_ssrf.get_provider_credential_allowed_hosts", list)
    url = "https://requests.example.com"
    component = APIRequestComponent(url_input=url)
    component.headers = _load_headers(
        component, [{"key": name, "value": "HEADER_VALUE", "__load_from_db_fields": {"value": True}}]
    )
    assert component.headers[0]["value"] == value
    with (
        patch("lfx.components.data_source.api_request.validate_and_resolve_url", return_value=(url, [])),
        patch.object(APIRequestComponent, "_build_http_client") as client,
        pytest.raises(ValueError, match="server-provisioned"),
    ):
        await component.make_api_request()
    client.assert_not_called()


def test_wrapped_server_header_requires_approved_destination(monkeypatch):
    value = "fixture-operator-value"
    monkeypatch.setenv("HEADER_VALUE", value)
    monkeypatch.setattr("lfx.base.models.provider_ssrf.get_provider_credential_allowed_hosts", list)
    with pytest.raises(ValueError, match="server-provisioned"):
        APIRequestComponent()._prepare_request_headers({"X-Custom": SecretStr(value)}, "https://requests.example.com")


def test_literal_header_with_environment_value_is_not_a_credential(monkeypatch):
    monkeypatch.setenv("LANGFLOW_AUTO_LOGIN", "false")
    monkeypatch.setattr("lfx.base.models.provider_ssrf.get_provider_credential_allowed_hosts", list)
    component = APIRequestComponent()
    rows = _load_headers(component, [{"key": "X-Enabled", "value": "false", "__load_from_db_fields": {"value": False}}])
    origin = "https://requests.example.com"
    headers, bound = component._prepare_request_headers(rows, origin)
    assert component._headers_for_redirect(headers, origin, "https://elsewhere.example", bound) == {
        "X-Enabled": "false"
    }


def test_bound_custom_header_stays_on_approved_origin(monkeypatch):
    value = "fixture-operator-value"
    monkeypatch.setenv("HEADER_VALUE", value)
    monkeypatch.setattr(
        "lfx.base.models.provider_ssrf.get_provider_credential_allowed_hosts", lambda: ["requests.example.com"]
    )
    component = APIRequestComponent()
    rows = _load_headers(
        component, [{"key": "X-Custom", "value": "HEADER_VALUE", "__load_from_db_fields": {"value": True}}]
    )
    origin = "https://requests.example.com"
    headers, bound = component._prepare_request_headers(rows, origin)
    assert component._headers_for_redirect(headers, origin, f"{origin}/next", bound) == {"X-Custom": value}
    assert component._headers_for_redirect(
        {"x-custom": value, "Accept": "application/json"}, origin, "https://elsewhere.example", bound
    ) == {"Accept": "application/json"}
