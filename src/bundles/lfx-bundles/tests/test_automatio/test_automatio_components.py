"""Unit tests for the Automatio components with mocked HTTP calls.

Requests are intercepted at ``httpx.AsyncClient.request``, so the tests exercise the real
request body, headers and error handling of the client.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx.schema.data import Data
from lfx_bundles.automatio import automatio_task
from lfx_bundles.automatio.automatio_common import API_BASE_URL
from lfx_bundles.automatio.automatio_read_page import AutomatioReadPageComponent
from lfx_bundles.automatio.automatio_search import AutomatioSearchComponent
from lfx_bundles.automatio.automatio_task import AutomatioTaskComponent

# Placeholder credential for the mocked API (not a real key).
API_KEY = "aut_test_placeholder_key_0123456789"  # pragma: allowlist secret
REQUEST = "httpx.AsyncClient.request"

ALL_COMPONENTS = [AutomatioTaskComponent, AutomatioSearchComponent, AutomatioReadPageComponent]


def _response(status_code: int = 200, *, json_body: Any = None, text: str | None = None) -> httpx.Response:
    request = httpx.Request("POST", API_BASE_URL)
    if text is not None:
        return httpx.Response(status_code, text=text, request=request)
    return httpx.Response(status_code, json=json_body, request=request)


def _data(data: Any) -> httpx.Response:
    return _response(json_body={"success": True, "data": data})


def _started() -> httpx.Response:
    return _response(202, json_body={"jobId": "job-1", "status": "queued"})


def _job(status: str, **values) -> httpx.Response:
    return _response(json_body={"jobId": "job-1", "status": status, **values})


def _search(**values) -> AutomatioSearchComponent:
    component = AutomatioSearchComponent()
    component.set(**{"api_key": API_KEY, "query": "langflow", **values})
    return component


def _read(**values) -> AutomatioReadPageComponent:
    component = AutomatioReadPageComponent()
    component.set(**{"api_key": API_KEY, "url": "https://example.com", **values})
    return component


def _task(**values) -> AutomatioTaskComponent:
    component = AutomatioTaskComponent()
    component.set(**{"api_key": API_KEY, "goal": "Compare three tools", **values})
    return component


@pytest.fixture
def sleep(monkeypatch) -> AsyncMock:
    """Skip the waits between two looks at a task."""
    fake = AsyncMock()
    monkeypatch.setattr(automatio_task.asyncio, "sleep", fake)
    return fake


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
class TestMetadata:
    def test_inputs_do_not_shadow_component_attributes(self, component_class) -> None:
        shadowed = [inp.name for inp in component_class.inputs if hasattr(Component, inp.name)]
        assert not shadowed, f"{component_class.__name__} inputs shadow Component attributes: {shadowed}"

    def test_methods_do_not_shadow_component_state(self, component_class) -> None:
        methods = {name for name, value in vars(component_class).items() if callable(value) and name[:2] != "__"}
        assert methods
        assert not methods & set(vars(component_class()))

    def test_metadata_and_required_key(self, component_class) -> None:
        component = component_class()
        assert component.icon == "Automatio"
        assert "automatio.ai" in component.documentation
        api_key = next(inp for inp in component_class.inputs if inp.name == "api_key")
        assert api_key.required is True

    def test_only_what_an_agent_should_set_is_a_tool_argument(self, component_class) -> None:
        tool_inputs = {inp.name for inp in component_class.inputs if getattr(inp, "tool_mode", False)}
        assert len(tool_inputs) == 1
        assert tool_inputs <= {"goal", "query", "url"}


@pytest.mark.unit
class TestSearch:
    async def test_returns_one_row_per_result(self) -> None:
        results = [
            {"title": "Langflow", "url": "https://www.langflow.org/", "description": "Build agents", "content": ""},
            {"title": "No description", "url": "https://example.com/"},
        ]
        with patch(REQUEST, return_value=_data({"results": results})) as request:
            table = await _search(query="  langflow ", country="US").search()

        assert request.call_args.args == ("POST", f"{API_BASE_URL}/query")
        assert request.call_args.kwargs["json"] == {
            "tool": "web_search",
            "params": {"query": "langflow", "country": "us"},
        }
        assert request.call_args.kwargs["headers"]["authorization"] == f"Bearer {API_KEY}"
        rows = table.to_dict(orient="records")
        assert rows[0] == {
            "title": "Langflow",
            "url": "https://www.langflow.org/",
            "date": "",
            "text": "Build agents",
        }
        assert rows[1]["text"] == "No description"

    async def test_no_results_is_an_empty_table(self) -> None:
        with patch(REQUEST, return_value=_data({"results": []})):
            assert len(await _search().search()) == 0

    @pytest.mark.parametrize(
        ("values", "error"),
        [({"query": "  "}, "Enter a search query"), ({"api_key": ""}, "Enter an Automatio API key")],
    )
    async def test_empty_input_makes_no_request(self, values, error: str) -> None:
        with patch(REQUEST) as request:
            table = await _search(**values).search()

        request.assert_not_called()
        assert error in table.to_dict(orient="records")[0]["error"]

    async def test_answer_without_results_is_an_error(self) -> None:
        with patch(REQUEST, return_value=_data({"unexpected": True})):
            table = await _search().search()
        assert "without a list of results" in table.to_dict(orient="records")[0]["error"]


@pytest.mark.unit
class TestReadPage:
    async def test_returns_the_page_text(self) -> None:
        page = {"url": "https://example.com/", "title": "Example Domain", "content": "This domain is for examples."}
        with patch(REQUEST, return_value=_data(page)) as request:
            result = await _read(url=" https://example.com ").read_page()

        assert request.call_args.kwargs["json"] == {"tool": "web_read_url", "params": {"url": "https://example.com"}}
        assert result.text == "This domain is for examples."
        assert result.data["title"] == "Example Domain"
        assert result.data["url"] == "https://example.com/"

    @pytest.mark.parametrize("url", ["", "example.com", "ftp://example.com", "https://", "https://["])
    async def test_a_url_that_is_not_http_makes_no_request(self, url: str) -> None:
        with patch(REQUEST) as request:
            result = await _read(url=url).read_page()

        request.assert_not_called()
        assert "Enter an absolute http(s) URL" in result.data["error"]

    async def test_a_tool_that_failed_is_an_error(self) -> None:
        body = {"success": False, "error": "The page could not be read."}
        with patch(REQUEST, return_value=_response(json_body=body)):
            assert (await _read().read_page()).data["error"] == "The page could not be read."
        with patch(REQUEST, return_value=_response(json_body={"success": True})):
            assert "without data" in (await _read().read_page()).data["error"]


@pytest.mark.unit
class TestErrors:
    async def test_a_refusal_keeps_the_api_words_and_its_fix(self) -> None:
        body = {"error": "Invalid API key", "remedy": {"action": "Create a new key."}}
        with patch(REQUEST, return_value=_response(401, json_body=body)):
            result = await _read().read_page()
        assert result.data["error"] == "Automatio API error (401): Invalid API key. Create a new key."

    @pytest.mark.parametrize("body", [{"error": {"nested": 1}}, {}, ["x"]])
    async def test_a_refusal_without_words_has_its_status(self, body) -> None:
        with patch(REQUEST, return_value=_response(403, json_body=body)):
            assert (await _read().read_page()).data["error"] == "Automatio API error (403)."

    async def test_key_is_redacted_even_when_cut_at_the_limit(self) -> None:
        body = {"error": "x" * 290 + API_KEY}
        with patch(REQUEST, return_value=_response(400, json_body=body)):
            result = await _read().read_page()
        assert API_KEY[:10] not in result.data["error"]

    async def test_non_json_and_wrong_shape_are_errors(self) -> None:
        with patch(REQUEST, return_value=_response(text="<html>")):
            assert "unexpected shape" in (await _read().read_page()).data["error"]
        with patch(REQUEST, return_value=_response(json_body=[1])):
            assert "unexpected shape" in (await _read().read_page()).data["error"]

    async def test_timeout_and_connection_errors(self) -> None:
        with patch(REQUEST, side_effect=httpx.ReadTimeout("slow")):
            result = await _read(timeout=2.5).read_page()
        assert result.data["error"] == "Automatio did not answer within 2.5 seconds."
        with patch(REQUEST, side_effect=httpx.ConnectError("connection refused")):
            result = await _read().read_page()
        assert result.data["error"].startswith("Could not reach Automatio: ConnectError")


@pytest.mark.unit
class TestTask:
    async def test_waits_for_the_task_and_returns_its_answer(self, sleep) -> None:
        answers = [_started(), _job("running"), _job("completed", result="The answer", creditsSpent=12)]
        with patch(REQUEST, side_effect=answers) as request:
            result = await _task().run_task()

        start, *looks = request.call_args_list
        assert start.args == ("POST", f"{API_BASE_URL}/agent")
        assert start.kwargs["json"]["goal"] == "Compare three tools"
        assert start.kwargs["json"]["idempotencyKey"].startswith("langflow-")
        assert [look.args for look in looks] == [("GET", f"{API_BASE_URL}/agent/job-1")] * 2
        assert sleep.await_count == 1
        assert result.text == "The answer"
        assert result.data["task_id"] == "job-1"
        assert result.data["status"] == "completed"
        assert result.data["credits_spent"] == 12
        assert "error" not in result.data

    async def test_a_repeated_start_carries_the_same_idempotency_key(self, sleep) -> None:
        answers = [httpx.ReadTimeout("slow"), _response(503, text="busy"), _started(), _job("completed", result="ok")]
        with patch(REQUEST, side_effect=answers) as request:
            result = await _task().run_task()

        keys = {call.kwargs["json"]["idempotencyKey"] for call in request.call_args_list[:3]}
        assert len(keys) == 1
        assert sleep.await_count == 2
        assert result.text == "ok"

    async def test_a_refusal_is_not_repeated(self, sleep) -> None:
        with patch(REQUEST, return_value=_response(403, json_body={"error": "This key cannot run agents"})) as request:
            result = await _task().run_task()

        assert request.call_count == 1
        sleep.assert_not_awaited()
        assert "This key cannot run agents" in result.data["error"]

    async def test_gives_up_after_a_few_tries(self, sleep) -> None:
        with patch(REQUEST, return_value=_response(503, text="busy")) as request:
            result = await _task().run_task()

        assert request.call_count == automatio_task.MAX_TRIES
        assert sleep.await_count == automatio_task.MAX_TRIES - 1
        assert result.data["error"] == "Automatio API error (503)."

    @pytest.mark.usefixtures("sleep")
    @pytest.mark.parametrize("status", ["failed", "cancelled"])
    async def test_a_task_that_ended_without_an_answer_is_an_error(self, status: str) -> None:
        with patch(REQUEST, side_effect=[_started(), _job(status, result="Out of credits.")]):
            result = await _task().run_task()
        assert result.data["error"] == f"The task ended as {status}. Out of credits."

    @pytest.mark.usefixtures("sleep")
    async def test_a_question_from_the_agent_is_returned(self) -> None:
        with patch(REQUEST, side_effect=[_started(), _job("awaiting_input", result="Which country?")]):
            result = await _task().run_task()
        assert result.data["status"] == "awaiting_input"
        assert "Which country?" in result.text
        assert "error" not in result.data

    async def test_a_task_that_outlasts_the_wait_returns_its_id(self, sleep) -> None:
        with patch(REQUEST, side_effect=[_started(), _job("running")]):
            result = await _task(max_wait_seconds=1).run_task()

        sleep.assert_not_awaited()
        assert result.data["status"] == "running"
        assert "job-1" in result.text

    async def test_empty_goal_makes_no_request(self) -> None:
        with patch(REQUEST) as request:
            result = await _task(goal=" \n").run_task()

        request.assert_not_called()
        assert "Enter a goal" in result.data["error"]

    async def test_start_without_a_task_id_is_an_error(self) -> None:
        with patch(REQUEST, return_value=_response(202, json_body={"status": "queued"})):
            assert "without a task ID" in (await _task().run_task()).data["error"]


@pytest.mark.parametrize("factory", [_search, _read, _task])
async def test_a_key_with_an_impossible_character_is_an_error_without_the_key(factory):
    key = "aut_placeholder_\u00e9"  # pragma: allowlist secret
    component = factory(api_key=key)
    method = component.outputs[0].method
    with patch(REQUEST, new=AsyncMock()) as request:
        result = await getattr(component, method)()
    request.assert_not_called()
    answer = str(result.data) if isinstance(result, Data) else result.to_string()
    assert "holds a character no key has" in answer
    assert key not in answer


async def test_the_id_of_a_started_task_survives_a_failed_look(sleep):  # noqa: ARG001
    refused = _response(403, json_body={"error": "This key may not read tasks"})
    with patch(REQUEST, new=AsyncMock(side_effect=[_started(), refused])):
        result = await _task().run_task()
    assert "may not read tasks" in result.data["error"]
    assert result.data["task_id"] == "job-1"


async def test_a_failed_start_has_no_task_id(sleep):  # noqa: ARG001
    with patch(REQUEST, new=AsyncMock(return_value=_response(403, json_body={"error": "No agent runs"}))):
        result = await _task().run_task()
    assert "task_id" not in result.data


async def test_max_wait_ends_a_look_that_hangs():
    hung = asyncio.Event()
    calls = 0

    async def request(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return _started()
        await hung.wait()
        return _job("completed", result="too late")

    before = time.monotonic()
    with patch(REQUEST, new=request):
        result = await _task(max_wait_seconds=1).run_task()
    assert time.monotonic() - before < 5
    assert calls == 2
    assert result.data["task_id"] == "job-1"
    assert "still running" in result.data["text"]
    assert "error" not in result.data
