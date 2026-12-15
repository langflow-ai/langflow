"""Catalog tools: the models a flow can use and the names of the user's global variables.

Variable values never leave the server: only names and types are returned, and
configure_component's use_variable option binds a field to a name.
"""

from __future__ import annotations

from typing import Any, Literal

from lfx.mcp.server import _get_client, _tracked, mcp
from lfx.mcp.tool_meta import tool_kwargs
from lfx.mcp.tools._common import ToolCallError, ToolInputError, call_api

_MODEL_TYPES = {"llm": "llm", "embeddings": "embeddings"}
_ENABLED_MODELS = "/models/enabled_models"


async def _fetch_enabled_models() -> dict[str, Any] | None:
    """The user's model on/off map, or None when it cannot be read and every model stays listed."""
    try:
        enabled = await call_api(_get_client().get(_ENABLED_MODELS))
    except (ToolCallError, RuntimeError):
        return None
    return enabled if isinstance(enabled, dict) else None


def _provider_switches(enabled: dict[str, Any] | None, entry: dict[str, Any], model_type: str) -> dict[str, Any] | None:
    """The provider's on/off map read as the model picker reads it, or None to keep every model.

    The server marks every model of a provider without credentials off, so only set-up providers are filtered.
    """
    if not enabled or not entry.get("is_configured"):
        return None
    # The server marks embedding models off by default, while a knowledge base accepts any configured one.
    if model_type != "llm":
        return None
    provider = entry.get("provider")
    typed = (enabled.get("enabled_models_by_type") or {}).get(provider)
    if typed is not None:
        return typed.get(model_type) or {}
    return (enabled.get("enabled_models") or {}).get(provider)


def _model_rows(entry: dict[str, Any], switches: dict[str, Any] | None) -> list[dict[str, Any]]:
    return [
        {"name": model.get("model_name"), "tool_calling": bool((model.get("metadata") or {}).get("tool_calling"))}
        for model in entry.get("models") or []
        if switches is None or switches.get(model.get("model_name")) is True
    ]


async def fetch_variable_names() -> list[dict[str, Any]]:
    """Return ``{"name", "type"}`` for each global variable the caller can see; values are dropped."""
    variables = await call_api(_get_client().get("/variables/"))
    return [
        {"name": item.get("name"), "type": item.get("type")}
        for item in variables or []
        if isinstance(item, dict) and item.get("name")
    ]


@mcp.tool(**tool_kwargs("list_models"))
@_tracked
async def list_models(
    model_type: Literal["llm", "embeddings"] = "llm",
    provider: str = "",
    *,
    configured_only: bool = True,
) -> dict[str, Any]:
    """List the language or embedding models a flow can use, grouped by provider.

    Use for a model field or a knowledge base's embedding model. Not for component
    types (search_component_types).

    Args:
        model_type: "llm" for language models, "embeddings" for embedding models.
        provider: Optional provider name, e.g. "OpenAI".
        configured_only: Only providers with credentials set up (default true).
    """
    if model_type not in _MODEL_TYPES:
        msg = 'model_type must be "llm" or "embeddings"'
        raise ToolInputError(msg)
    params: dict[str, Any] = {"model_type": _MODEL_TYPES[model_type]}
    if provider:
        params["provider"] = provider
    catalog = await call_api(_get_client().get("/models", params=params))
    if provider and not catalog:
        # Langflow matches the provider name exactly; agents often lowercase it.
        everything = await call_api(_get_client().get("/models", params={"model_type": params["model_type"]}))
        wanted = provider.strip().casefold()
        catalog = [entry for entry in everything or [] if str(entry.get("provider") or "").casefold() == wanted]
    enabled = await _fetch_enabled_models() if catalog else None
    providers = []
    for entry in catalog or []:
        if configured_only and not entry.get("is_configured"):
            continue
        models = _model_rows(entry, _provider_switches(enabled, entry, params["model_type"]))
        providers.append(
            {"provider": entry.get("provider"), "configured": bool(entry.get("is_configured")), "models": models}
        )
    result: dict[str, Any] = {"model_type": model_type, "providers": providers}
    if not providers and configured_only:
        result["note"] = (
            f'No configured provider is named "{provider}". Omit provider to list every configured provider.'
            if provider
            else "No provider is configured. Set up a provider in Langflow Settings > Model Providers."
        )
    return result


@mcp.tool(**tool_kwargs("list_variable_names"))
@_tracked
async def list_variable_names(type: Literal["Credential", "Generic"] | None = None) -> dict[str, Any]:  # noqa: A002
    """List the names and types of the user's global variables. Values are never returned.

    Bind a component field to one of these names with configure_component's use_variable.

    Args:
        type: Optional filter: "Credential" (secrets) or "Generic".
    """
    names = await fetch_variable_names()
    if type:
        names = [item for item in names if item.get("type") == type]
    return {"variables": names}
