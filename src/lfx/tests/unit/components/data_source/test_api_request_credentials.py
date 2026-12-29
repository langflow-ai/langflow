"""Credential checks for the API Request component."""

from unittest.mock import patch

import pytest
from lfx.components.data_source.api_request import APIRequestComponent


@pytest.mark.parametrize("name", ["X-API-Key", "X-Custom"])
async def test_bound_header_checks_destination_before_client_creation(monkeypatch, name):
    value = "fixture-operator-value"
    monkeypatch.setenv("HEADER_VALUE", value)
    monkeypatch.setattr("lfx.base.models.provider_ssrf.get_provider_credential_allowed_hosts", list)
    url = "https://requests.example.com"
    component = APIRequestComponent(url_input=url, headers=[{"key": name, "value": value}])
    with (
        patch("lfx.components.data_source.api_request.validate_and_resolve_url", return_value=(url, [])),
        patch.object(APIRequestComponent, "_build_http_client") as client,
        pytest.raises(ValueError, match="server-provisioned"),
    ):
        await component.make_api_request()
    client.assert_not_called()


def test_bound_custom_header_stays_on_approved_origin(monkeypatch):
    value = "fixture-operator-value"
    monkeypatch.setenv("HEADER_VALUE", value)
    headers = {"X-Custom": value, "Accept": "application/json"}
    origin = "https://requests.example.com"
    assert APIRequestComponent._headers_for_redirect(headers, origin, f"{origin}/next") == headers
    assert APIRequestComponent._headers_for_redirect(headers, origin, "https://elsewhere.example") == {
        "Accept": "application/json"
    }
