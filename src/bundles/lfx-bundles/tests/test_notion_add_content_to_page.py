"""Add Content to Page returns the real Notion or network error instead of a TypeError."""

from __future__ import annotations

import json

import requests
from lfx_bundles.notion.add_content_to_page import AddContentToPage


def _component() -> AddContentToPage:
    return AddContentToPage(markdown_text="# hi", block_id="abc", notion_secret="k")  # noqa: S106


def _stub_adapter(monkeypatch, *, status: int | None = None, body: dict | None = None) -> None:
    def fake_send(_adapter, request, **_kwargs):
        if status is None:
            msg = "network denied"
            raise requests.exceptions.ConnectionError(msg)
        response = requests.Response()
        response.status_code = status
        response._content = json.dumps(body).encode()
        response.request, response.url = request, request.url
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", fake_send)


def test_should_return_network_error_text_when_request_fails(monkeypatch):
    _stub_adapter(monkeypatch)

    result = _component().run_model()

    assert result.text.startswith("Error: Failed to add content to Notion page.")
    assert "network denied" in result.text


def test_should_return_status_and_body_when_notion_rejects_request(monkeypatch):
    _stub_adapter(monkeypatch, status=401, body={"message": "API token is invalid."})

    result = _component().run_model()

    assert "Status code: 401" in result.text
    assert "API token is invalid." in result.text


def test_should_return_notion_response_when_request_succeeds(monkeypatch):
    body = {"object": "list", "results": []}
    _stub_adapter(monkeypatch, status=200, body=body)

    result = _component().run_model()

    assert result.data["results"] == []
    assert json.loads(result.text) == body
