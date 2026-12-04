"""Credential isolation through the real WebRouter client, with HTTP kept offline."""

from __future__ import annotations

import os
from unittest.mock import patch

import httpx
import pytest
from pydantic import SecretStr

pytest.importorskip("web_router")

from lfx_bundles.webrouter.webrouter_common import call_router
from lfx_bundles.webrouter.webrouter_extract import WebRouterExtractComponent
from lfx_bundles.webrouter.webrouter_search import WebRouterSearchComponent

ENV_KEY = "synthetic-env-only-credential"  # pragma: allowlist secret
COMPONENT_KEY = "synthetic-component-credential"  # pragma: allowlist secret
PAGE_URL = "https://example.com/page"


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path):
    with patch.dict(
        os.environ,
        {"HOME": str(tmp_path), "EXA_API_KEY": ENV_KEY, "FIRECRAWL_API_KEY": ENV_KEY, "JINA_API_KEY": ENV_KEY},
        clear=True,
    ):
        yield


@pytest.fixture
def requests(monkeypatch):
    captured = []

    def respond(request):
        captured.append(request)
        if request.url.host == "api.exa.ai":
            return httpx.Response(200, json={"results": [{"url": PAGE_URL, "title": "Example", "text": "A result."}]})
        if request.url.host == "r.jina.ai":
            return httpx.Response(200, json={"data": {"url": PAGE_URL, "title": "Example", "content": "# Example"}})
        return httpx.Response(
            200,
            json={"success": True, "data": {"markdown": "# Example", "metadata": {"sourceURL": PAGE_URL}}},
        )

    original_init = httpx.Client.__init__

    def offline_init(self, *args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(respond)
        original_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.Client, "__init__", offline_init)
    return captured


@pytest.mark.unit
@pytest.mark.parametrize("getter", ["get_provider", "get_extract_provider"])
def test_automatic_chain_does_not_enroll_environment_key(getter) -> None:
    members = call_router(None, None, lambda router, _provider: getattr(router, getter)("auto").members)

    assert "exa" not in members
    assert members


@pytest.mark.unit
@pytest.mark.parametrize("method", ["search", "extract"])
def test_keyed_provider_does_not_use_environment_key(requests, method: str) -> None:
    if method == "search":
        component = WebRouterSearchComponent()
        component.set(query="example", provider="exa")
    else:
        component = WebRouterExtractComponent()
        component.set(urls=PAGE_URL, provider="firecrawl")

    rows = getattr(component, method)()

    assert requests == []
    assert "error" in rows[0].data
    assert ENV_KEY not in str(rows)
    assert ENV_KEY not in str(component.status)


@pytest.mark.unit
def test_extract_uses_keyless_endpoint_despite_environment_key(requests) -> None:
    component = WebRouterExtractComponent()
    component.set(urls=PAGE_URL, provider="jina")

    rows = component.extract()

    assert rows[0].data["content"] == "# Example"
    assert len(requests) == 1
    assert "authorization" not in requests[0].headers
    assert ENV_KEY not in str(requests[0].headers)
    assert ENV_KEY not in requests[0].content.decode()


@pytest.mark.unit
@pytest.mark.parametrize("method", ["search", "extract"])
def test_explicit_secret_is_used_instead_of_environment_key(requests, method: str) -> None:
    if method == "search":
        component = WebRouterSearchComponent()
        component.set(query="example", provider="exa", api_key=SecretStr(COMPONENT_KEY))
        header, expected = "x-api-key", COMPONENT_KEY
    else:
        component = WebRouterExtractComponent()
        component.set(urls=PAGE_URL, provider="firecrawl", api_key=SecretStr(COMPONENT_KEY))
        header, expected = "authorization", f"Bearer {COMPONENT_KEY}"

    rows = getattr(component, method)()

    assert "error" not in rows[0].data
    assert len(requests) == 1
    assert requests[0].headers[header] == expected
    assert ENV_KEY not in str(requests[0].headers)
    assert ENV_KEY not in requests[0].content.decode()
