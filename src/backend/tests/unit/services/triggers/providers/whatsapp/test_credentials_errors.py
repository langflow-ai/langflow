"""Expected WhatsApp setup failures retain guidance without echoing provider data."""

from types import SimpleNamespace

import httpx
import pytest
from langflow.services.connection import service
from langflow.services.connection.slack_credentials import ManualCredentialError
from langflow.services.database.models.connection.schemas import ConnectionCreate
from langflow.services.triggers.providers import registry
from langflow.services.triggers.providers.whatsapp.credentials import validate_manual_credential
from lfx.integrations.errors import ConnectionNotAuthorizedError
from lfx_whatsapp._messages import SERVER_CONFIGURATION_HINT

from .support import operator

__all__ = ["operator"]
pytestmark = [pytest.mark.no_blockbuster, pytest.mark.usefixtures("operator")]


@pytest.mark.parametrize(
    "hint",
    [
        "Use this app's system-user token with both WhatsApp permissions.",
        "The configured phone must belong to the configured WABA.",
    ],
)
async def test_expected_whatsapp_validation_hint_reaches_connection_response(monkeypatch, hint):
    async def reject(_self):
        raise ConnectionNotAuthorizedError(provider="whatsapp", hint=hint)

    monkeypatch.setattr("lfx_whatsapp._client.WhatsAppClient.verify_account", reject)
    monkeypatch.setattr(service, "deployment_context", lambda: "self_managed")
    monkeypatch.setattr(
        registry,
        "get_provider",
        lambda _provider: SimpleNamespace(
            validate_manual_credential=validate_manual_credential, manual_token_requires_expiry=False
        ),
    )
    payload = ConnectionCreate.model_validate(
        {
            "provider_key": "whatsapp",
            "name": "business",
            "display_name": "Business",
            "executing_identity": {"identity": "service"},
            "credentials": {"access_token": "synthetic-private-token"},
        }
    )
    with pytest.raises(ManualCredentialError) as caught:
        await service._validate_manual_credentials(payload)
    assert str(caught.value) == hint
    assert "synthetic-private-token" not in str(caught.value)


@pytest.mark.parametrize("response", [(401, {}), (400, {"error": {"code": 190}})], ids=["unauthorized", "code-190"])
async def test_rejected_app_credential_points_at_server_settings(monkeypatch, response):
    """The app ID and secret sign the token check, so its rejection is not blamed on the pasted token."""
    status, body = response
    monkeypatch.setattr(
        "lfx_whatsapp._client.httpx.AsyncHTTPTransport",
        lambda **_kwargs: httpx.MockTransport(lambda _request: httpx.Response(status, json=body)),
    )
    monkeypatch.setattr(service, "deployment_context", lambda: "self_managed")
    monkeypatch.setattr(
        registry,
        "get_provider",
        lambda _provider: SimpleNamespace(
            validate_manual_credential=validate_manual_credential, manual_token_requires_expiry=False
        ),
    )
    payload = ConnectionCreate.model_validate(
        {
            "provider_key": "whatsapp",
            "name": "business",
            "display_name": "Business",
            "executing_identity": {"identity": "service"},
            "credentials": {"access_token": "synthetic-private-token"},
        }
    )
    with pytest.raises(ManualCredentialError) as caught:
        await service._validate_manual_credentials(payload)
    assert str(caught.value) == SERVER_CONFIGURATION_HINT
    assert "synthetic-private-token" not in str(caught.value)


async def test_unsupported_whatsapp_context_explains_server_requirement():
    payload = ConnectionCreate.model_validate(
        {
            "provider_key": "whatsapp",
            "name": "business",
            "display_name": "Business",
            "executing_identity": {"identity": "service"},
            "credentials": {"access_token": "synthetic-private-token"},
        }
    )
    with pytest.raises(ManualCredentialError, match="hosted or self-managed server"):
        await validate_manual_credential(payload, context="desktop")
