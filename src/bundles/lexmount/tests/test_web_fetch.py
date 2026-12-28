import json
from pathlib import Path

import httpx
import lfx_lexmount
import pytest
from lfx.components.processing.split_text import SplitTextComponent
from lfx.extension.loader import load_extension
from lfx_lexmount import LexmountWebFetchComponent


@pytest.fixture
def component():
    return LexmountWebFetchComponent(api_key="secret-key", project_id="project", url="https://example.org/article")


@pytest.fixture
def transport(monkeypatch):
    client = httpx.AsyncClient

    def install(handler):
        monkeypatch.setattr(
            httpx, "AsyncClient", lambda **kwargs: client(transport=httpx.MockTransport(handler), **kwargs)
        )

    return install


@pytest.mark.asyncio
async def test_render_and_split_page(component, transport):
    links = [{"text": "Next", "href": "https://example.org/next"}]

    def extract(request):
        assert request.method == "POST"
        assert request.url == "https://api.lexmount.com/v1/extract"
        assert request.headers["X-API-Key"] == "secret-key"
        assert request.headers["X-Project-Id"] == "project"
        assert json.loads(request.content) == {
            "extract": {"url": component.url, "options": {"engine_preference": "chrome_cdp"}}
        }
        return httpx.Response(
            200,
            json={
                "result": {
                    "main_text": "First line\nSecond line",
                    "title": "Résumé",
                    "final_url": "https://example.org/final",
                    "status_code": 200,
                    "links": links,
                    "author": "Alex",
                    "publish_time": "2026-01-01",
                }
            },
        )

    transport(extract)
    component.set(engine="chrome_cdp")
    page = await component.fetch_page()
    assert page.data["url"] == component.url
    assert page.data["links"] == links
    assert page.data["author"] == "Alex"
    assert page.data["publish_time"] == "2026-01-01"
    chunks = SplitTextComponent(data_inputs=page, chunk_size=12, chunk_overlap=0).split_text()
    assert chunks["text"].tolist() == ["First line", "Second line"]
    assert chunks["title"].tolist() == ["Résumé", "Résumé"]
    assert chunks["source"].tolist() == ["https://example.org/final"] * 2


@pytest.mark.asyncio
async def test_minimal_result(component, transport):
    def extract(request):
        assert json.loads(request.content)["extract"]["options"] == {"engine_preference": "auto"}
        return httpx.Response(200, json={"result": {"main_text": "Hello"}})

    transport(extract)
    page = await component.fetch_page()
    assert page.get_text() == "Hello"
    assert page.data["source"] == component.url
    assert page.data["images"] == page.data["links"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "inputs",
    [
        {"url": "file:///etc/hosts"},
        {"url": "https://user:password@example.org"},
        {"url": "https://"},
        {"url": "https://example.org:bad"},
        {"api_key": " "},
        {"project_id": " "},
    ],
)
async def test_invalid_inputs_never_send(component, transport, inputs):
    transport(lambda _: pytest.fail("Invalid request sent"))
    component.set(**inputs)
    with pytest.raises(ValueError, match=r"URL|API key"):
        await component.fetch_page()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(401, text="secret-key"), "HTTP 401"),
        (httpx.Response(429), "HTTP 429"),
        (httpx.Response(302, headers={"Location": "https://example.com"}), "HTTP 302"),
        (httpx.Response(200, text="not json"), "invalid JSON"),
        (httpx.Response(200, json=[]), "no extraction result"),
        (httpx.Response(200, json={"error": "secret-key"}), "no extraction result"),
        (
            httpx.Response(200, json={"result": {"status_code": 404, "main_text": "Missing"}}),
            "target page returned HTTP 404",
        ),
        (httpx.Response(200, json={"result": {}}), "no page text"),
        (httpx.Response(200, json={"result": {"main_text": "  "}}), "no page text"),
        (httpx.Response(200, json={"result": {"main_text": ["bad"]}}), "no page text"),
    ],
)
async def test_bad_response(component, transport, response, message):
    transport(lambda _: response)
    with pytest.raises(ValueError, match=message) as exc:
        await component.fetch_page()
    assert "secret-key" not in str(exc.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(("error", "message"), [(httpx.ReadTimeout, "timed out"), (httpx.ConnectError, "connectivity")])
async def test_transport_failure(component, transport, error, message):
    def fail(_request):
        msg = "secret-key"
        raise error(msg)

    transport(fail)
    with pytest.raises(ValueError, match=message) as exc:
        await component.fetch_page()
    assert "secret-key" not in str(exc.value)


def test_extension_loads_web_fetch():
    extension = load_extension(Path(lfx_lexmount.__file__).parent)
    assert not extension.errors
    (component,) = extension.components
    assert component.bundle == "lexmount"
    assert component.class_name == LexmountWebFetchComponent.__name__
    assert component.klass.outputs[0].method == "fetch_page"
