"""Reach the voice models of a provider with the caller's own credentials."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

import httpx

from lfx.base.models.provider_ssrf import ensure_credential_endpoint_allowed, provider_httpx_client_kwargs
from lfx.base.models.voice_constants import VOICE_MODELS_DETAILED
from lfx.utils.secrets import secret_value_to_str
from lfx.utils.util import transform_localhost_url

OPENAI_API_BASE = "https://api.openai.com/v1"
_CHECK_TIMEOUT_S = 15.0


@dataclass(frozen=True)
class VoiceEndpoint:
    """Where a voice request goes, and the pinned client options that take it there."""

    base_url: str
    headers: dict[str, str] = field(repr=False)
    client_kwargs: dict[str, Any] = field(repr=False)
    async_client_kwargs: dict[str, Any] = field(repr=False)


def resolve_voice_endpoint(variables: dict[str, str]) -> VoiceEndpoint:
    """Build the endpoint from the provider variables, under the same policy as a flow's OpenAI calls.

    Raises:
        ValueError: If there is no API key, or the base URL may not receive it.
    """
    api_key = secret_value_to_str(variables.get("OPENAI_API_KEY"), strip=True)
    if not api_key:
        msg = "Enter the OpenAI API key."
        raise ValueError(msg)
    configured = (variables.get("OPENAI_BASE_URL") or "").strip()
    base_url = ((transform_localhost_url(configured) or configured) if configured else OPENAI_API_BASE).rstrip("/")
    ensure_credential_endpoint_allowed(api_key, base_url, default_url=OPENAI_API_BASE)
    client_kwargs, async_client_kwargs = provider_httpx_client_kwargs(base_url, default_url=OPENAI_API_BASE)
    return VoiceEndpoint(
        base_url=base_url,
        headers={"Authorization": f"Bearer {api_key}"},
        client_kwargs=client_kwargs,
        async_client_kwargs=async_client_kwargs,
    )


def validate_voice_model_key(provider: str, variables: dict[str, str], model_name: str | None) -> None:
    """Check that the key can use a voice model, without opening a billed voice session."""
    offered = [row["name"] for row in VOICE_MODELS_DETAILED if row["provider"] == provider]
    if model_name is None or model_name not in offered:
        msg = f"{provider} has no voice model by that name."
        raise ValueError(msg)
    endpoint = resolve_voice_endpoint(variables)
    options: dict[str, Any] = {**endpoint.client_kwargs, "timeout": _CHECK_TIMEOUT_S}
    try:
        with httpx.Client(**options) as client:
            response = client.get(
                f"{endpoint.base_url}/models/{quote(model_name, safe='')}",
                headers=endpoint.headers,
            )
    except httpx.HTTPError as exc:
        msg = f"Could not reach {provider} to check the voice model."
        raise ValueError(msg) from exc
    if response.status_code == httpx.codes.UNAUTHORIZED:
        msg = f"{provider} refused the API key."
        raise ValueError(msg)
    if not response.is_success:
        msg = f"This {provider} API key has no access to {model_name}."
        raise ValueError(msg)
