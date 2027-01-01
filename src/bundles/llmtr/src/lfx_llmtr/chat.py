"""ChatOpenAI wrapper pinned to LLMTR's fixed API root."""

from __future__ import annotations

from typing import Any

import httpx
from langchain_openai import ChatOpenAI

from lfx_llmtr.constants import LLMTR_BASE_URL


def _explicit_api_key(kwargs: dict[str, Any]) -> str | None:
    """Return the explicit nonempty ``api_key`` or ``openai_api_key`` value."""
    for field in ("api_key", "openai_api_key"):
        value = kwargs.get(field)
        if value is None:
            continue
        if hasattr(value, "get_secret_value"):
            value = value.get_secret_value()
        if isinstance(value, str) and value.strip():
            return value
    return None


class LLMTRChatOpenAI(ChatOpenAI):
    """``ChatOpenAI`` configured for LLMTR's fixed OpenAI-compatible endpoint.

    The base URL is always fixed to :data:`LLMTR_BASE_URL`; caller overrides and
    OpenAI base-URL environment variables cannot redirect the credential to a
    different host. An explicit nonempty API key is required so a direct
    construction never inherits an unrelated host ``OPENAI_API_KEY``. Default
    HTTP clients disable redirects so an upstream redirect cannot forward the
    Authorization header to another origin.
    """

    def __init__(self, **kwargs: Any) -> None:
        api_key = _explicit_api_key(kwargs)
        if api_key is None:
            msg = "LLMTR requires an explicit API key; configure LLMTR_API_KEY."
            raise ValueError(msg)
        # Pass exactly one explicit key: a None alias would let the OpenAI SDK
        # fall back to the host OPENAI_API_KEY environment variable.
        kwargs.pop("api_key", None)
        kwargs.pop("openai_api_key", None)
        kwargs["api_key"] = api_key
        kwargs["base_url"] = LLMTR_BASE_URL
        kwargs.pop("openai_api_base", None)
        # Never inherit OPENAI_PROXY alongside the fixed HTTP clients.
        kwargs["openai_proxy"] = None
        if "http_client" not in kwargs:
            kwargs["http_client"] = httpx.Client(follow_redirects=False)
        if "http_async_client" not in kwargs:
            kwargs["http_async_client"] = httpx.AsyncClient(follow_redirects=False)
        super().__init__(**kwargs)
