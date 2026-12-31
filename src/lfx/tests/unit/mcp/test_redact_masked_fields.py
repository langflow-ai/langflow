"""Values the UI masks stay out of the MCP read tools."""

import pytest
from lfx.mcp.redact import holds_secret


@pytest.mark.parametrize(
    ("name", "field", "secret"),
    [
        ("api_key", {}, True),
        ("token", {"password": True, "value": "AstraCS:x"}, True),
        ("connection_params", {"password": True}, True),
        ("token", {"password": True, "load_from_db": True, "value": "ASTRA_TOKEN"}, False),
        ("max_tokens", {"value": 5}, False),
        ("code", None, False),
    ],
)
def test_a_masked_field_is_a_secret_whatever_its_name(name, field, secret):
    assert holds_secret(name, field) is secret
