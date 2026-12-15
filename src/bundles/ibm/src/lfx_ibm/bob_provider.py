"""Model catalog and credential checks for IBM Bob hosted inference."""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
from lfx.base.models.model_metadata import ModelMetadata, create_model_metadata
from lfx.utils.secrets import secret_value_to_str
from lfx.utils.ssrf_httpx import ssrf_safe_httpx_get

if TYPE_CHECKING:
    from pydantic import SecretStr


BOB_BASE_URL = "https://api.us-east.bob.ibm.com/inference/v1"
BOB_USER_AGENT = "langflow-ibm-bob"


def load_models() -> list[ModelMetadata]:
    """Offer Bob's hosted chat tier without using credentials or sending requests."""
    return [create_model_metadata(provider="IBM Bob", name="premium", icon="IBMBob", tool_calling=True, default=True)]


def bob_auth_headers(key: SecretStr | str) -> dict[str, str]:
    """Build headers shared by the model-info and chat-completions routes."""
    token = secret_value_to_str(key)
    if not token or not token.isascii() or not token.isprintable() or " " in token:
        msg = "Enter an IBM Bob Inference API key without spaces or control characters."
        raise ValueError(msg)
    return {"Authorization": f"Apikey {token}", "User-Agent": BOB_USER_AGENT}


def validate_credentials(
    provider: str,  # noqa: ARG001 - registry validator contract
    variables: dict[str, str],
    model_name: str | None = None,
) -> None:
    """Check the key against Bob's authenticated model catalog without running inference."""
    if model_name and model_name != "premium":
        msg = "The IBM Bob provider supports the premium model."
        raise ValueError(msg)
    headers = bob_auth_headers(variables.get("BOB_API_KEY", ""))
    try:
        response = ssrf_safe_httpx_get(
            f"{BOB_BASE_URL}/model/info", headers=headers, follow_redirects=False, timeout=5.0
        )
    except (httpx.HTTPError, ValueError):
        msg = "Could not reach IBM Bob to check the Inference API key."
        raise ValueError(msg) from None

    if response.status_code in {401, 403}:
        msg = "IBM Bob denied access. Check your Inference API key and subscription permissions."
        raise ValueError(msg)
    if response.status_code != httpx.codes.OK:
        msg = f"IBM Bob could not verify the Inference API key (HTTP {response.status_code})."
        raise ValueError(msg)
    try:
        catalog = response.json()
    except ValueError:
        catalog = None
    models = catalog.get("data") if isinstance(catalog, dict) else None
    if not isinstance(models, list):
        msg = "IBM Bob returned an unexpected model catalog."
        raise ValueError(msg)  # noqa: TRY004 - the provider validator reports remote errors as ValueError
    if not any(isinstance(model, dict) and model.get("model_name") == "premium" for model in models):
        msg = "The IBM Bob catalog does not list the premium model for this Inference API key."
        raise ValueError(msg)
