"""Check cookie-authenticated requests before dispatch, including empty POSTs."""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from langflow.middleware import CookieOriginMiddleware


@pytest.fixture
def app(monkeypatch):
    auth = SimpleNamespace(EXTERNAL_AUTH_ENABLED=True, EXTERNAL_AUTH_TOKEN_COOKIE="sso")  # noqa: S106
    monkeypatch.setattr("langflow.middleware.get_settings_service", lambda: SimpleNamespace(auth_settings=auth))
    app = FastAPI()
    app.state.calls = 0
    app.add_middleware(CookieOriginMiddleware, trusted_origins=["https://ui.example.org"])

    @app.api_route("/resource", methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"])
    async def handle():
        app.state.calls += 1
        return {"ok": True}

    return app


@pytest.mark.parametrize("cookie", ["access_token_lf", "refresh_token_lf", "sso"])
@pytest.mark.parametrize("content", [None, "plain text"])
async def test_untrusted_cookie_post_never_reaches_handler(app, cookie, content):
    headers = {"Origin": "https://other.example.org", "Sec-Fetch-Site": "same-site", "Cookie": f"{cookie}=test"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://api.example.org") as client:
        response = await client.post("/resource", headers=headers, content=content)
    assert response.status_code == 403
    assert app.state.calls == 0


@pytest.mark.parametrize(
    ("origin", "expected"),
    [
        ("http://app.example.org:3000", 200),
        ("http://app.example.org:4000", 403),
        ("http://other.example.org:3000", 403),
        ("https://app.example.org:3000", 403),
    ],
)
async def test_proxied_cookie_write_without_fetch_metadata(app, origin, expected):
    # An HTTP proxy preserves the browser-facing Host, even when the upstream URL differs.
    headers = {
        "Host": "app.example.org:3000",
        "Origin": origin,
        "Cookie": "access_token_lf=test",
        "X-Forwarded-Host": "other.example.org:3000",
        "X-Forwarded-Proto": "https",
        "Forwarded": "host=other.example.org:3000",
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://backend:7860") as client:
        response = await client.post("/resource", headers=headers)
    assert response.status_code == expected
    assert app.state.calls == (1 if expected == 200 else 0)


@pytest.mark.parametrize(
    ("origin", "expected"),
    [
        ("https://ui.example.org", 200),
        ("https://ui.example.org:8443", 403),
        ("https://other.example.org", 403),
    ],
)
async def test_tls_proxy_write_requires_the_configured_public_origin(app, origin, expected):
    # The proxy terminates TLS. Langflow sees HTTP with no fetch metadata or trusted proxy headers.
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://ui.example.org",
        cookies={"access_token_lf": "test"},
    ) as client:
        response = await client.post("/resource", headers={"Origin": origin})
    assert response.status_code == expected
    assert app.state.calls == (1 if expected == 200 else 0)


@pytest.mark.parametrize("method", ["POST", "PATCH", "PUT", "DELETE"])
@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"Origin": "https://other.example.org"}, 403),
        ({"Origin": "https://api.example.org:8443"}, 403),
        ({"Origin": "null"}, 403),
        ({"Sec-Fetch-Site": "same-site"}, 403),
        ({"Sec-Fetch-Site": "cross-site"}, 403),
        ({"Referer": "https://other.example.org/path"}, 403),
        ({"Origin": "https://api.example.org"}, 200),
        ({"Origin": "https://ui.example.org", "Sec-Fetch-Site": "same-site"}, 200),
        ({"Sec-Fetch-Site": "same-origin", "Origin": "https://proxy.example.org"}, 200),
        ({"Referer": "https://api.example.org/docs"}, 200),
        ({}, 200),
    ],
)
async def test_cookie_origin_policy(app, method, headers, expected):
    app.root_path = "/prefix"
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="https://api.example.org",
        cookies={"access_token_lf_%2Fprefix": "test"},
    ) as client:
        response = await client.request(method, "/resource", headers=headers)
    assert response.status_code == expected


@pytest.mark.parametrize(
    ("method", "credential"),
    [
        ("GET", {"Cookie": "access_token_lf=test"}),
        ("OPTIONS", {"Cookie": "access_token_lf=test"}),
        ("POST", {"Authorization": "Bearer test"}),
        ("POST", {"x-api-key": "test"}),
        ("POST", {"Cookie": "theme=dark"}),
    ],
)
async def test_reads_and_api_clients_still_work(app, method, credential):
    headers = {"Origin": "https://other.example.org", **credential}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://api.example.org") as client:
        response = await client.request(method, "/resource", headers=headers)
    assert response.status_code == 200
