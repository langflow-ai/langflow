"""Credential checks for Ollama discovery and model construction."""

import re

from langchain_ollama._utils import parse_url_with_auth
from lfx.base.models.provider_ssrf import ensure_credential_endpoint_allowed

_CLOUD_ROOT = re.compile(r"https://ollama\.com(?::443)?/*", re.ASCII | re.IGNORECASE)


def validate_ollama_endpoint(api_key: str | None, base_url: str | None, *, sdk: bool = False) -> str:
    """Check the credential the client will send and return the URL it must use."""
    # Ollama picks its default port from a case-sensitive scheme comparison.
    # Give the SDK the same HTTPS root that passes the credential check.
    if _CLOUD_ROOT.fullmatch(base_url or ""):
        base_url = "https://ollama.com"

    fallback = None
    if sdk and not (api_key and api_key.strip()):
        # Both LangChain clients use this parser to set Basic auth. Ollama
        # reads OLLAMA_API_KEY only when there is no Authorization header.
        _, headers = parse_url_with_auth(base_url)
        if not (headers and headers.get("Authorization")):
            fallback = "OLLAMA_API_KEY"
        api_key = None
    ensure_credential_endpoint_allowed(api_key, base_url, default_url="https://ollama.com", sdk_env_fallback=fallback)
    return base_url or ""
