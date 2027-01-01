"""Live chat-model discovery for the LLMTR provider.

LLMTR publishes a public, unauthenticated ``/v1/models`` catalog with
per-model ``supported_operations`` and ``supported_parameters`` metadata. The
catalog is used only for model discovery; it is not credential verification,
and the request never carries ``LLMTR_API_KEY`` or any other credential.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.base.models.model_metadata import ModelMetadata, create_model_metadata
from lfx.base.models.model_utils import MIN_DEFAULT_MODELS
from lfx.log.logger import logger
from lfx.utils.ssrf_httpx import ssrf_safe_httpx_get

from lfx_llmtr.constants import LLMTR_ICON, LLMTR_MODELS_URL, LLMTR_PROVIDER

if TYPE_CHECKING:
    from uuid import UUID

_TIMEOUT_SECONDS = 5.0
_CHAT_COMPLETIONS = "CHAT_COMPLETIONS"
_TOOLS_PARAMETER = "tools"


def _parse_model_entries(data: object) -> dict[str, bool]:
    """Return ``{model_id: tool_calling}`` for valid LLMTR chat models."""
    if not isinstance(data, dict):
        return {}
    entries = data.get("data")
    if not isinstance(entries, list):
        return {}

    capabilities: dict[str, bool] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw_id = entry.get("id")
        if not isinstance(raw_id, str):
            continue
        model_id = raw_id.strip()
        if not model_id:
            continue

        operations = entry.get("supported_operations")
        if not isinstance(operations, list) or _CHAT_COMPLETIONS not in operations:
            continue

        parameters = entry.get("supported_parameters", [])
        if not isinstance(parameters, list):
            continue
        tool_calling = _TOOLS_PARAMETER in parameters
        capabilities[model_id] = capabilities.get(model_id, False) or tool_calling

    return capabilities


def fetch_live_llmtr_models(user_id: UUID | str | None, model_type: str = "llm") -> list[ModelMetadata]:  # noqa: ARG001
    """Return LLMTR chat models for the language-model picker.

    Only ``model_type == "llm"`` is supported; embeddings and other model types
    return an empty list. The public catalog is fetched without credentials and
    without following redirects. Any transport, HTTP, or payload error degrades
    to no live models instead of raising.
    """
    if model_type != "llm":
        return []

    try:
        response = ssrf_safe_httpx_get(
            LLMTR_MODELS_URL,
            timeout=_TIMEOUT_SECONDS,
            follow_redirects=False,
        )
        response.raise_for_status()
        payload: Any = response.json()
    except Exception:  # noqa: BLE001 - degrade to "no live models" on any transport/parse error
        logger.debug(f"Could not fetch live LLMTR models from {LLMTR_MODELS_URL}")
        return []

    capabilities = _parse_model_entries(payload)
    return [
        create_model_metadata(
            provider=LLMTR_PROVIDER,
            name=name,
            icon=LLMTR_ICON,
            model_type="llm",
            tool_calling=capabilities[name],
            default=index < MIN_DEFAULT_MODELS,
        )
        for index, name in enumerate(sorted(capabilities))
    ]
