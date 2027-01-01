"""Tests for the Apify Actors component against a local stand-in for the Apify API.

The installed apify-client talks to a real HTTP server, so a change in the client
(return types, signatures, HTTP library) fails here instead of in a user's flow.
"""

from __future__ import annotations

import gzip
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

pytest.importorskip("apify_client")

from lfx.custom.validate import create_class
from lfx_bundles.apify import apify_actor
from lfx_bundles.apify.apify_actor import ApifyActorsComponent

ACTOR_ID = "acme/recall-checker"
TIME = "2026-12-30T15:16:02.375Z"
ITEMS = [
    {"product": "Power bank", "source": {"name": "CPSC"}},
    {"product": "Peanut butter", "source": {"name": "FDA"}},
]
ACTOR = {
    "id": "actor1",
    "userId": "user1",
    "name": "recall-checker",
    "username": "acme",
    "isPublic": True,
    "createdAt": TIME,
    "modifiedAt": TIME,
    "stats": {"totalRuns": 1},
    "versions": [],
    "defaultRunOptions": {"build": "latest", "timeoutSecs": 3600, "memoryMbytes": 256},
    "taggedBuilds": {"latest": {"buildId": "build1", "buildNumber": "0.0.1", "finishedAt": TIME}},
}
BUILD = {
    "id": "build1",
    "actId": "actor1",
    "userId": "user1",
    "startedAt": TIME,
    "finishedAt": TIME,
    "status": "SUCCEEDED",
    "meta": {"origin": "WEB"},
    "buildNumber": "0.0.1",
    "readme": "# Recall Checker",
    "inputSchema": json.dumps(
        {
            "type": "object",
            "properties": {"queries": {"type": "array", "description": "Product names"}},
            "required": ["queries"],
        }
    ),
}
RUN = {
    "id": "run1",
    "actId": "actor1",
    "userId": "user1",
    "startedAt": TIME,
    "finishedAt": TIME,
    "status": "SUCCEEDED",
    "meta": {"origin": "API"},
    "stats": {"inputBodyLen": 27, "restartCount": 0, "resurrectCount": 0, "computeUnits": 0.01},
    "options": {"build": "latest", "timeoutSecs": 3600, "memoryMbytes": 256, "diskMbytes": 512},
    "buildId": "build1",
    "generalAccess": "FOLLOW_USER_SETTING",
    "defaultKeyValueStoreId": "store1",
    "defaultDatasetId": "dataset1",
    "defaultRequestQueueId": "queue1",
}
DATASET = {
    "id": "dataset1",
    "userId": "user1",
    "createdAt": TIME,
    "modifiedAt": TIME,
    "accessedAt": TIME,
    "itemCount": len(ITEMS),
    "cleanItemCount": len(ITEMS),
    "consoleUrl": "https://console.apify.com/storage/datasets/dataset1",
}


@pytest.fixture
def api(monkeypatch):
    """Serve the endpoints the component uses and point ApifyClient at them."""
    state = {"actor": json.loads(json.dumps(ACTOR)), "run_inputs": []}

    class Handler(BaseHTTPRequestHandler):
        def _send(self, body: bytes, content_type: str = "application/json", status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if self.path.split("?")[0].endswith("/items"):
                for name, value in (("total", len(ITEMS)), ("offset", 0), ("count", len(ITEMS)), ("limit", 1000)):
                    self.send_header(f"x-apify-pagination-{name}", str(value))
                self.send_header("x-apify-pagination-desc", "false")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path = urlsplit(self.path).path
            if path.endswith("/log"):
                self._send("first line\nsecond line ✓\nno newline at the end".encode(), "text/plain; charset=utf-8")
                return
            if path.endswith("/items"):
                self._send(json.dumps(ITEMS).encode())
                return
            routes = {
                "/v2/acts/acme~recall-checker": state["actor"],
                "/v2/actors/acme~recall-checker": state["actor"],
                "/v2/actor-builds/build1": BUILD,
                "/v2/actor-runs/run1": RUN,
                "/v2/actor-runs/run1/dataset": DATASET,
            }
            if path in routes:
                self._send(json.dumps({"data": routes[path]}).encode())
            else:
                error = {"error": {"type": "record-not-found", "message": path}}
                self._send(json.dumps(error).encode(), status=404)

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            encoding = self.headers.get("Content-Encoding")
            if encoding == "gzip":
                body = gzip.decompress(body)
            elif encoding == "br":
                brotli = pytest.importorskip("brotli")
                body = brotli.decompress(body)
            state["run_inputs"].append(json.loads(body))
            self._send(json.dumps({"data": RUN}).encode(), status=201)

        def log_message(self, *_args) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    real_client = apify_actor.ApifyClient
    monkeypatch.setattr(apify_actor, "ApifyClient", lambda token: real_client(token, api_url=url))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    yield state
    server.shutdown()
    server.server_close()


def _component(**kwargs) -> ApifyActorsComponent:
    defaults = {"apify_token": "test-token", "actor_id": ACTOR_ID, "run_input": '{"queries": ["power bank"]}'}
    return ApifyActorsComponent().set(**{**defaults, **kwargs})


def test_run_model_returns_dataset_items(api):
    result = _component().run_model()

    assert [item.data for item in result] == ITEMS
    assert api["run_inputs"] == [{"queries": ["power bank"]}]


def test_run_model_selects_nested_fields(api):  # noqa: ARG001
    result = _component(dataset_fields="product, source.name").run_model()

    assert [item.data for item in result] == [
        {"product": "Power bank", "source_name": "CPSC"},
        {"product": "Peanut butter", "source_name": "FDA"},
    ]


def test_run_writes_the_actor_log(api, monkeypatch):  # noqa: ARG001
    component = _component()
    lines: list[str] = []
    monkeypatch.setattr(component, "log", lines.append)

    component.run_model()

    assert lines == ["first line", "second line ✓", "no newline at the end"]


@pytest.mark.parametrize(
    "chunks",
    [
        [b"first\nsecond\n"],
        [b"first\r\nsecond\r\n"],
        [b"first\r", b"\nsecond\r"],
        [b"first\rsec", b"ond\r"],
    ],
)
def test_log_lines_end_at_lf_crlf_and_cr(chunks):
    response = SimpleNamespace(iter_bytes=lambda: iter(chunks))

    assert list(ApifyActorsComponent._iter_log_lines(response)) == ["first", "second"]


def test_client_is_reused_until_the_token_changes(api):  # noqa: ARG001
    component = _component()
    first = component._get_apify_client()

    assert component._get_apify_client() is first
    component.set(apify_token="another-token")  # noqa: S106
    assert component._get_apify_client() is not first


def test_build_tool_describes_and_runs_the_actor(api):
    tool = _component().build_tool()

    assert tool.name == "apify_actor_acme_recall-checker"
    assert "# Recall Checker" in tool.description
    assert "Product names" in tool.args_schema.model_fields["run_input"].description

    output = tool.invoke({"run_input": '{"queries": ["peanut butter"]}'})

    assert [json.loads(row) for row in output.split("\n\n")] == ITEMS
    assert api["run_inputs"] == [{"queries": ["peanut butter"]}]


def test_build_tool_without_a_tagged_build_has_a_clear_error(api):
    api["actor"]["taggedBuilds"] = {}

    with pytest.raises(ValueError, match="has no build tagged latest"):
        _component().build_tool()


def test_build_tool_in_the_class_compiled_by_langflow():
    """A flow runs the component from its saved source code, not from the installed module."""
    source = Path(apify_actor.__file__).read_text(encoding="utf-8")
    component_class = create_class(source, "ApifyActorsComponent")
    input_model = component_class.create_input_model_class("JSON input")

    tool = component_class.create_tool_class(component_class(), "readme", input_model, ACTOR_ID)()

    assert tool.name == "apify_actor_acme_recall-checker"
    assert tool.args_schema is input_model
