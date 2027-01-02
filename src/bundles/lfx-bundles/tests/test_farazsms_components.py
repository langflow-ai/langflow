"""Contract tests for the Faraz SMS components."""

import json

import httpx
import pytest
import respx

pytest.importorskip("lfx_bundles")

from lfx.custom.utils import build_custom_component_template_from_inputs
from lfx_bundles.farazsms import (
    FarazSmsAccountComponent,
    FarazSmsSendPatternComponent,
    FarazSmsSendSMSComponent,
)
from lfx_bundles.farazsms.farazsms_common import normalize_phone

BASE = "https://api.farazsms.com"
KEY = "test-faraz-key"
SUCCESS = {"status": "success", "message": "", "data": {"id": 6976329, "type": "simple", "status": "in-queue"}}


def simple(**overrides):
    values = {
        "api_key": f" {KEY} ",
        "line_number": "3000505",
        "number_format": "english",
        "recipients": "+989120000000, 09120000002",
        "text": "Your order has been shipped.",
    }
    values.update(overrides)
    return FarazSmsSendSMSComponent(**values)


@respx.mock
async def test_simple_sms_sends_expected_request():
    route = respx.post(BASE + "/ws/v1/sms/simple").mock(return_value=httpx.Response(200, json=SUCCESS))
    component = simple()
    result = await component.build_output()
    assert result.data["value"] == SUCCESS
    assert component.status == SUCCESS
    request = route.calls[0].request
    assert request.headers["Api-Key"] == KEY
    assert json.loads(request.content) == {
        "line_number": "3000505",
        "text": "Your order has been shipped.",
        "recipients": ["09120000000", "09120000002"],
        "number_format": "english",
    }


@pytest.mark.parametrize(
    ("phone", "expected"),
    [
        ("09120000000", "09120000000"),
        ("+98 912 000 0000", "09120000000"),
        ("00989120000000", "09120000000"),
        ("989120000000", "09120000000"),
        ("9120000000", "09120000000"),
        ("۰۹۱۲۰۰۰۰۰۰۰", "09120000000"),
    ],
)
def test_normalize_phone(phone, expected):
    assert normalize_phone(phone) == expected


@respx.mock
async def test_pattern_sms_sends_template_attributes():
    route = respx.post(BASE + "/ws/v1/sms/pattern").mock(return_value=httpx.Response(200, json=SUCCESS))
    component = FarazSmsSendPatternComponent(
        api_key=KEY,
        line_number="3000505",
        number_format="persian",
        recipient="09120000000",
        pattern_code="SJ3FgPrE0C",
        attributes='{"code": 482915}',
    )
    result = await component.build_output()
    assert result.data["value"] == SUCCESS
    assert route.calls[0].request.headers["Api-Key"] == KEY
    assert json.loads(route.calls[0].request.content) == {
        "code": "SJ3FgPrE0C",
        "attributes": {"code": "482915"},
        "recipient": "09120000000",
        "line_number": "3000505",
        "number_format": "persian",
    }


@respx.mock
@pytest.mark.parametrize(
    ("operation", "path", "data"),
    [
        ("Balance", "/ws/v1/account/balance", {"balanceAmount": 5000, "balanceCount": 25}),
        ("Sender Lines", "/ws/v1/lines/accessible", [{"number": "3000505"}]),
    ],
)
async def test_account(operation, path, data):
    payload = {"status": "success", "data": data}
    route = respx.get(BASE + path).mock(return_value=httpx.Response(200, json=payload))
    result = await FarazSmsAccountComponent(api_key=KEY, operation=operation).build_output()
    assert result.data["value"] == payload
    assert route.calls[0].request.headers["Api-Key"] == KEY


@respx.mock
@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (httpx.Response(401, json={"status": "error", "message": "Invalid test-faraz-key"}), "HTTP error (401)"),
        (httpx.Response(200, json={"status": "error", "message": "Insufficient credit"}), "Insufficient credit"),
        (httpx.Response(200, text="not-json"), "not JSON"),
        (httpx.Response(200, json=[]), "unexpected response shape"),
        (httpx.ConnectError("connection failed"), "request failed"),
    ],
)
async def test_failures_are_returned_as_data(response, expected):
    route = respx.post(BASE + "/ws/v1/sms/simple")
    if isinstance(response, Exception):
        route.mock(side_effect=response)
    else:
        route.mock(return_value=response)
    result = await simple().build_output()
    error = result.data["value"]["error"]
    assert expected in error
    assert KEY not in error


@respx.mock
@pytest.mark.parametrize(
    "overrides",
    [
        {"recipients": ""},
        {"recipients": "+14155550100"},
        {"text": " "},
        {"api_key": ""},
        {"line_number": ""},
        {"number_format": "unknown"},
    ],
)
async def test_invalid_simple_input_does_not_send(overrides):
    route = respx.post(BASE + "/ws/v1/sms/simple").mock(return_value=httpx.Response(200, json=SUCCESS))
    result = await simple(**overrides).build_output()
    assert "error" in result.data["value"]
    assert not route.called


@respx.mock
@pytest.mark.parametrize("attributes", ["not-json", "[]", '{"code": null}'])
async def test_invalid_pattern_attributes_do_not_send(attributes):
    route = respx.post(BASE + "/ws/v1/sms/pattern").mock(return_value=httpx.Response(200, json=SUCCESS))
    component = FarazSmsSendPatternComponent(
        api_key=KEY,
        line_number="3000505",
        number_format="english",
        recipient="09120000000",
        pattern_code="SJ3FgPrE0C",
        attributes=attributes,
    )
    result = await component.build_output()
    assert "error" in result.data["value"]
    assert not route.called


@pytest.mark.parametrize(
    "component_class",
    [FarazSmsSendSMSComponent, FarazSmsSendPatternComponent, FarazSmsAccountComponent],
)
def test_components_build_templates(component_class):
    frontend_node, _ = build_custom_component_template_from_inputs(component_class())
    assert frontend_node["template"]["api_key"]["password"] is True
