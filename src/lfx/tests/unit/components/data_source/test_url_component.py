"""Tests for URLComponent input type configuration."""

import importlib.util
import sys
from unittest.mock import MagicMock

import pytest


@pytest.fixture
def url_component(monkeypatch):
    """Import URLComponent with heavy third-party modules stubbed for this test."""
    for mod in (
        "langchain_community",
        "langchain_community.document_loaders",
        "markitdown",
        "bs4",
        "lxml",
    ):
        monkeypatch.setitem(sys.modules, mod, MagicMock())

    from lfx.components.data_source.url import URLComponent

    return URLComponent


@pytest.fixture
def url_module_without_markitdown(monkeypatch):
    """Load the URL component module as Python 3.15+ sees it: with markitdown not installed.

    The fresh module is registered in ``sys.modules`` through ``monkeypatch`` (components
    resolve their source through it), so the cached module other tests use is restored.
    """
    monkeypatch.setitem(sys.modules, "markitdown", None)  # makes `import markitdown` raise ImportError
    spec = importlib.util.find_spec("lfx.components.data_source.url")
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


class TestURLComponentWithoutMarkitdown:
    """markitdown is gated off Python 3.15+; only the Markdown output format may depend on it."""

    def test_module_imports_without_markitdown(self, url_module_without_markitdown):
        assert hasattr(url_module_without_markitdown, "URLComponent")

    def test_markdown_format_reports_missing_markitdown(self, url_module_without_markitdown):
        with pytest.raises(ImportError, match="Use the Text or HTML format instead"):
            url_module_without_markitdown.URLComponent._markdown_extractor("<h1>Heading</h1>")

    @pytest.mark.parametrize("output_method", ["fetch_content", "fetch_content_as_message"])
    async def test_outputs_raise_missing_markitdown_before_fetching(
        self, url_module_without_markitdown, monkeypatch, output_method
    ):
        """Both outputs surface the ImportError itself (not a wrapped ValueError) without any network call."""
        url_component_class = url_module_without_markitdown.URLComponent

        async def _fail_fetch(*_args, **_kwargs):
            pytest.fail("a URL was fetched although the Markdown format cannot be produced")

        monkeypatch.setattr(url_component_class, "_fetch_url_with_pinning", _fail_fetch)
        component = url_component_class()
        component.set_attributes({"urls": ["https://example.com"], "format": "Markdown"})

        with pytest.raises(ImportError, match="Use the Text or HTML format instead"):
            await getattr(component, output_method)()

    @pytest.mark.parametrize(
        ("output_format", "expected_snippet"),
        [
            ("Text", "Hello Python 3.15"),
            ("HTML", "<h1>Hello Python 3.15</h1>"),
        ],
    )
    async def test_text_and_html_formats_succeed_without_markitdown(
        self,
        url_module_without_markitdown,
        monkeypatch,
        output_format,
        expected_snippet,
    ):
        url_component_class = url_module_without_markitdown.URLComponent

        async def _fake_fetch(_self, url, _validated_ips, _headers):
            return (
                "<html><body><h1>Hello Python 3.15</h1></body></html>",
                {"source": url, "title": "Greeting", "description": "", "content_type": "text/html", "language": "en"},
            )

        monkeypatch.setattr(url_component_class, "ensure_url", lambda _self, url: (url, ["93.184.216.34"]))
        monkeypatch.setattr(url_component_class, "_fetch_url_with_pinning", _fake_fetch)
        component = url_component_class()
        component.set_attributes({"urls": ["https://example.com"], "format": output_format, "max_depth": 1})

        table = await component.fetch_content()
        message = await component.fetch_content_as_message()
        assert expected_snippet in table.iloc[0]["text"]
        assert expected_snippet in message.text

    def test_parse_html_falls_back_to_html_parser_when_lxml_unavailable(
        self,
        url_module_without_markitdown,
        monkeypatch,
    ):
        from bs4 import BeautifulSoup, FeatureNotFound
        from lfx.components.data_source import web_search as web_search_module

        calls: list[str] = []

        def _fake_bs(markup, parser, *args, **kwargs):
            calls.append(parser)
            if parser == "lxml":
                msg = "Couldn't find a tree builder with the features you requested: lxml."
                raise FeatureNotFound(msg)
            return BeautifulSoup(markup, parser, *args, **kwargs)

        monkeypatch.setattr(url_module_without_markitdown, "BeautifulSoup", _fake_bs)
        monkeypatch.setattr(web_search_module, "BeautifulSoup", _fake_bs)

        soup_url = url_module_without_markitdown._parse_html("<html><body><p>Fallback OK</p></body></html>")
        assert soup_url.get_text(strip=True) == "Fallback OK"

        soup_search = web_search_module._parse_html("<html><body><p>Search Fallback OK</p></body></html>")
        assert soup_search.get_text(strip=True) == "Search Fallback OK"
        assert calls == ["lxml", "html.parser", "lxml", "html.parser"]


class TestURLComponentInputTypes:
    """Verify the urls input accepts Message as an input type."""

    def test_urls_input_accepts_message_type(self, url_component):
        urls_input = next(inp for inp in url_component.inputs if inp.name == "urls")
        assert "Message" in urls_input.input_types

    def test_urls_input_is_list(self, url_component):
        urls_input = next(inp for inp in url_component.inputs if inp.name == "urls")
        assert urls_input.is_list is True

    def test_follow_redirects_input_defaults_to_true(self, url_component):
        """Redirects must be followed by default so canonical http->https / www hops resolve."""
        follow_redirects_input = next(inp for inp in url_component.inputs if inp.name == "follow_redirects")
        assert follow_redirects_input.value is True


class TestHeadersForRedirect:
    """Verify sensitive headers are only kept across same-origin (or https-upgrade) redirects."""

    HEADERS = {"Authorization": "Bearer token", "Cookie": "session=1", "User-Agent": "Test"}

    def test_same_origin_keeps_headers(self, url_component):
        result = url_component._headers_for_redirect(self.HEADERS, "https://a.test/x", "https://a.test/y")
        assert result == self.HEADERS

    def test_https_upgrade_keeps_headers(self, url_component):
        """Direct http->https upgrade on default ports keeps headers, matching httpx."""
        result = url_component._headers_for_redirect(self.HEADERS, "http://a.test/x", "https://a.test/x")
        assert result == self.HEADERS

    def test_https_downgrade_drops_sensitive_headers(self, url_component):
        """https->http is a different origin; credentials must not leak to plaintext."""
        result = url_component._headers_for_redirect(self.HEADERS, "https://a.test/x", "http://a.test/x")
        assert result == {"User-Agent": "Test"}

    def test_port_change_drops_sensitive_headers(self, url_component):
        """Same host on another port is a different origin (possibly a different service)."""
        result = url_component._headers_for_redirect(self.HEADERS, "https://a.test/x", "https://a.test:8443/x")
        assert result == {"User-Agent": "Test"}

    def test_cross_host_drops_sensitive_headers(self, url_component):
        result = url_component._headers_for_redirect(self.HEADERS, "https://a.test/x", "https://b.test/x")
        assert result == {"User-Agent": "Test"}

    def test_cross_host_drops_custom_credential_headers(self, url_component):
        """A bound X-API-Key carries the real key, so it must not follow a redirect to another host."""
        headers = {"X-API-Key": "k", "X-Auth-Token": "t", "Accept": "application/json"}  # pragma: allowlist secret
        result = url_component._headers_for_redirect(headers, "https://a.test/x", "https://b.test/x")
        assert result == {"Accept": "application/json"}

    def test_explicit_default_port_is_same_origin(self, url_component):
        result = url_component._headers_for_redirect(self.HEADERS, "https://a.test/x", "https://a.test:443/y")
        assert result == self.HEADERS


def test_a_hop_httpx_builds_without_ssrf_protection_drops_credentials_across_origins(url_component):
    """With SSRF protection off the URL component follows ``next_request``; httpx keeps X-API-Key there."""
    import httpx

    headers = {"X-API-Key": "k", "Accept": "text/html"}  # pragma: allowlist secret
    component = url_component()
    moved = component._without_credentials_across_origins(
        httpx.Request("GET", "https://b.test/x", headers=headers), "https://a.test/x"
    )
    stayed = component._without_credentials_across_origins(
        httpx.Request("GET", "https://a.test/y", headers=headers), "https://a.test/x"
    )

    assert "x-api-key" not in moved.headers
    assert moved.headers["accept"] == "text/html"
    assert stayed.headers["x-api-key"] == "k"  # pragma: allowlist secret
