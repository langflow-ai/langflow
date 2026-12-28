"""Core workflow tools: projects, flow versions, traces, models, variable names, use_variable."""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

import pytest
from lfx.mcp.server import client_scope
from lfx.mcp.tools._common import ToolCallError, ToolInputError, clip, describe_api_error, require_uuid

from tests.unit.mcp.fake_langflow import FakeLangflow, api_error

FLOW = "11111111-1111-4111-8111-111111111111"
VERSION = "22222222-2222-4222-8222-222222222222"
ETAG = "33333333-3333-4333-8333-333333333333"
NEW_ETAG = "55555555-5555-4555-8555-555555555555"
TRACE = "44444444-4444-4444-8444-444444444444"


@pytest.fixture
def fake() -> FakeLangflow:
    return FakeLangflow()


async def test_require_uuid_rejects_path_tricks() -> None:
    with pytest.raises(ToolInputError):
        require_uuid("../../api_key", "flow_id")

    assert require_uuid(f" {FLOW.upper()} ", "flow_id") == FLOW


async def test_api_errors_name_the_status_and_the_server_detail() -> None:
    message = describe_api_error(api_error(409, "token mismatch"), {409: "Read the versions again"})

    assert message == "Read the versions again (HTTP 409): token mismatch"
    assert "retry later" in describe_api_error(api_error(503, ""))


async def test_clip_marks_what_it_cut() -> None:
    assert clip("abcdef", 3) == "abc... [3 more characters]"
    assert clip("abc", 3) == "abc"


async def test_create_project_trims_and_returns_the_server_name(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.projects import create_project

    fake.on("POST", "/projects/", {"id": "p1", "name": "Reports (1)", "description": "d"})
    async with client_scope(fake):
        result = await create_project("  Reports  ", "d")

    assert result == {"id": "p1", "name": "Reports (1)", "description": "d"}
    assert fake.sent("POST", "/projects/")[0].json == {"name": "Reports", "description": "d"}


async def test_create_project_rejects_a_blank_name_without_calling_langflow(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.projects import create_project

    async with client_scope(fake):
        with pytest.raises(ToolInputError):
            await create_project("   ")

    assert fake.requests == []


async def test_create_project_ignores_a_blank_description(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.projects import create_project

    fake.on("POST", "/projects/", {"id": "p1", "name": "Reports", "description": None})
    async with client_scope(fake):
        await create_project("Reports", "   ")

    assert fake.sent("POST", "/projects/")[0].json == {"name": "Reports"}


async def test_save_flow_version_posts_the_description(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.versions import save_flow_version

    fake.on("POST", f"/flows/{FLOW}/versions/", {"id": VERSION, "version_number": 4, "description": "before edit"})
    async with client_scope(fake):
        result = await save_flow_version(FLOW, "before edit")

    assert result["version_id"] == VERSION
    assert result["version_number"] == 4
    assert "author" not in result
    assert fake.sent("POST", f"/flows/{FLOW}/versions/")[0].json == {"description": "before edit"}


async def test_list_flow_versions_returns_the_flow_token(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.versions import list_flow_versions

    fake.on("GET", f"/flows/{FLOW}", {"name": "Report", "version_token": ETAG})
    fake.on("GET", f"/flows/{FLOW}/versions/", {"entries": [{"id": VERSION, "version_number": 1}], "max_entries": 50})
    async with client_scope(fake):
        result = await list_flow_versions(FLOW, limit=5)

    assert result["flow_token"] == ETAG
    assert result["versions"][0]["version_id"] == VERSION
    assert fake.sent("GET", f"/flows/{FLOW}/versions/")[0].params == {"limit": 5}


async def test_restore_sends_the_token_as_if_match_and_announces_the_change(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.versions import restore_flow_version

    path = f"/flows/{FLOW}/versions/{VERSION}/activate"
    fake.on("POST", path, {"version_token": NEW_ETAG})
    async with client_scope(fake):
        result = await restore_flow_version(FLOW, VERSION, ETAG)

    assert fake.sent("POST", path)[0].headers == {"If-Match": f'"{ETAG}"'}
    assert result["flow_token"] == NEW_ETAG
    assert fake.events == [(FLOW, "flow_settled")]


async def test_restore_conflict_tells_the_agent_to_list_versions_again(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.versions import restore_flow_version

    fake.on("POST", f"/flows/{FLOW}/versions/{VERSION}/activate", api_error(409, "version token mismatch"))
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match="list_flow_versions again"):
            await restore_flow_version(FLOW, VERSION, ETAG)

    assert fake.events == []


async def test_restore_requires_a_token(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.versions import restore_flow_version

    fake.on("GET", f"/flows/{FLOW}", {"id": FLOW, "version_token": ETAG})
    async with client_scope(fake):
        with pytest.raises(ToolInputError):
            await restore_flow_version(FLOW, VERSION, "")


async def test_restore_without_a_token_works_for_a_flow_that_has_none(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.versions import restore_flow_version

    path = f"/flows/{FLOW}/versions/{VERSION}/activate"
    fake.on("GET", f"/flows/{FLOW}", {"id": FLOW, "version_token": None})
    fake.on("POST", path, {"version_token": NEW_ETAG})
    async with client_scope(fake):
        result = await restore_flow_version(FLOW, VERSION)

    assert not fake.sent("POST", path)[0].headers
    assert result["flow_token"] == NEW_ETAG


def _trace(flow_id: str) -> dict:
    return {
        "id": TRACE,
        "flowId": flow_id,
        "status": "error",
        "input": {"input_value": "hi"},
        "output": {"message": {"text": "x" * 2000}},
        "spans": [
            {
                "name": "Agent",
                "type": "chain",
                "status": "error",
                "latencyMs": 5,
                "error": "boom",
                "inputs": {"api_key": "sk-live-secret", "prompt": "hello"},
                "outputs": {"text": "done"},
                "children": [{"name": "LLM", "type": "llm", "status": "ok", "children": []}],
            }
        ],
    }


async def test_flow_trace_reads_the_latest_run_and_lists_failed_steps(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.traces import get_flow_trace

    fake.on("GET", "/monitor/traces", {"traces": [{"id": TRACE}]})
    fake.on("GET", f"/monitor/traces/{TRACE}", _trace(FLOW))
    async with client_scope(fake):
        result = await get_flow_trace(FLOW)

    assert result["failed_steps"] == ["Agent"]
    assert [step["name"] for step in result["steps"]] == ["Agent", "LLM"]
    assert len(result["output"]) < 500
    assert fake.sent("GET", "/monitor/traces")[0].params == {"flow_id": FLOW, "page": 1, "size": 50}


async def test_latest_trace_looks_past_a_full_page_of_assistant_runs(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.traces import get_flow_trace

    assistant_page = [{"id": f"a-{i}", "name": f"Assistant Flow - {FLOW}"} for i in range(50)]
    pages = {1: assistant_page, 2: [{"id": TRACE, "name": f"My flow - {FLOW}"}]}
    fake.on("GET", "/monitor/traces", lambda request: {"traces": pages[request.params["page"]]})
    fake.on("GET", f"/monitor/traces/{TRACE}", _trace(FLOW))
    async with client_scope(fake):
        result = await get_flow_trace(FLOW)

    assert result["trace_id"] == TRACE
    assert len(fake.sent("GET", "/monitor/traces")) == 2


async def test_a_failure_nested_deep_is_named_in_concise_mode(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.traces import get_flow_trace

    leaf = {"name": "Tool call", "type": "tool", "status": "error", "children": []}
    middle = {"name": "LLM", "type": "llm", "status": "ok", "children": [leaf]}
    trace = {**_trace(FLOW), "spans": [{"name": "Agent", "type": "chain", "status": "ok", "children": [middle]}]}
    fake.on("GET", f"/monitor/traces/{TRACE}", trace)
    async with client_scope(fake):
        result = await get_flow_trace(FLOW, trace_id=TRACE)

    assert result["failed_steps"] == ["Tool call"]


async def test_failed_steps_are_capped_like_steps(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.traces import get_flow_trace

    spans = [{"name": f"Step {i}", "type": "chain", "status": "error", "children": []} for i in range(150)]
    fake.on("GET", f"/monitor/traces/{TRACE}", {**_trace(FLOW), "spans": spans})
    async with client_scope(fake):
        result = await get_flow_trace(FLOW, trace_id=TRACE)

    assert len(result["failed_steps"]) == 100
    assert result["total_failed_steps"] == 150


async def test_long_traces_are_capped_but_still_name_every_failed_step(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.traces import get_flow_trace

    spans = [{"name": f"Step {i}", "type": "chain", "status": "ok", "children": []} for i in range(150)]
    spans[140]["status"] = "error"
    trace = {**_trace(FLOW), "spans": spans}
    fake.on("GET", f"/monitor/traces/{TRACE}", trace)
    async with client_scope(fake):
        result = await get_flow_trace(FLOW, trace_id=TRACE)

    assert len(result["steps"]) == 100
    assert result["steps_truncated"] is True
    assert result["failed_steps"] == ["Step 140"]


async def test_a_huge_detailed_trace_stays_small_and_still_lists_every_step(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.traces import get_flow_trace

    big = "x" * 50_000
    spans = [
        {
            "name": f"Step {i}",
            "type": "chain",
            "status": "error",
            "error": big,
            "inputs": {"input_value": big},
            "outputs": {"message": {"text": big}},
            "children": [],
        }
        for i in range(100)
    ]
    fake.on("GET", f"/monitor/traces/{TRACE}", {**_trace(FLOW), "spans": spans})
    async with client_scope(fake):
        result = await get_flow_trace(FLOW, trace_id=TRACE, detail="detailed")

    assert len(json.dumps(result)) < 80_000
    assert [step["name"] for step in result["steps"]] == [f"Step {i}" for i in range(100)]
    assert all(step["error"] for step in result["steps"])
    assert "inputs" in result["steps"][0]
    assert "inputs" not in result["steps"][-1]
    assert result["details_truncated"] is True


async def test_a_small_trace_is_not_marked_truncated(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.traces import get_flow_trace

    fake.on("GET", f"/monitor/traces/{TRACE}", _trace(FLOW))
    async with client_scope(fake):
        result = await get_flow_trace(FLOW, trace_id=TRACE, detail="detailed")

    assert "details_truncated" not in result
    assert result["steps"][0]["inputs"]


async def test_detailed_trace_masks_secret_looking_inputs(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.traces import get_flow_trace

    fake.on("GET", f"/monitor/traces/{TRACE}", _trace(FLOW))
    async with client_scope(fake):
        result = await get_flow_trace(FLOW, trace_id=TRACE, detail="detailed")

    assert "sk-live-secret" not in str(result)
    assert "REDACTED" in result["steps"][0]["inputs"]


async def test_trace_of_another_flow_is_refused(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.traces import get_flow_trace

    fake.on("GET", f"/monitor/traces/{TRACE}", _trace("99999999-9999-4999-8999-999999999999"))
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match="does not belong"):
            await get_flow_trace(FLOW, trace_id=TRACE)


async def test_trace_without_runs_says_so(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.traces import get_flow_trace

    fake.on("GET", "/monitor/traces", {"traces": []})
    fake.on("GET", f"/flows/{FLOW}", {"id": FLOW, "name": "Report"})
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match="no recorded runs"):
            await get_flow_trace(FLOW)


async def test_list_models_matches_the_provider_name_in_any_case(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.catalog import list_models

    openai = {"provider": "OpenAI", "is_configured": True, "models": [{"model_name": "m1"}]}
    fake.on("GET", "/models", lambda request: [] if "provider" in request.params else [openai])
    async with client_scope(fake):
        result = await list_models(provider="openai")

    assert [entry["provider"] for entry in result["providers"]] == ["OpenAI"]
    assert "note" not in result


async def test_list_models_names_the_unknown_provider(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.catalog import list_models

    fake.on("GET", "/models", [])
    async with client_scope(fake):
        result = await list_models(provider="NoSuchProvider")

    assert result["providers"] == []
    assert "NoSuchProvider" in result["note"]


async def test_list_models_keeps_only_configured_providers(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.catalog import list_models

    fake.on(
        "GET",
        "/models",
        [
            {
                "provider": "OpenAI",
                "is_configured": True,
                "models": [{"model_name": "m1", "metadata": {"tool_calling": True}}],
            },
            {"provider": "Ollama", "is_configured": False, "models": [{"model_name": "m2"}]},
        ],
    )
    async with client_scope(fake):
        result = await list_models()

    assert result["providers"] == [
        {"provider": "OpenAI", "configured": True, "models": [{"name": "m1", "tool_calling": True}]}
    ]


async def test_list_variable_names_never_returns_values(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.catalog import list_variable_names

    fake.on(
        "GET",
        "/variables/",
        [
            {"name": "OPENAI_API_KEY", "type": "Credential", "value": "sk-secret", "has_value": True},
            {"name": "REGION", "type": "Generic", "value": "us"},
        ],
    )
    async with client_scope(fake):
        everything = await list_variable_names()
        credentials = await list_variable_names(type="Credential")

    assert "sk-secret" not in str(everything)
    assert everything["variables"] == [
        {"name": "OPENAI_API_KEY", "type": "Credential"},
        {"name": "REGION", "type": "Generic"},
    ]
    assert credentials["variables"] == [{"name": "OPENAI_API_KEY", "type": "Credential"}]


def _flow_with_api_key_field() -> dict:
    template = {
        "api_key": {"value": "", "load_from_db": False, "type": "str"},
        "temperature": {"value": 0.1, "type": "float"},
        "code": {"value": ""},
    }
    node = {"id": "M-1", "data": {"id": "M-1", "node": {"template": template}}}
    return {"id": FLOW, "data": {"nodes": [node], "edges": []}}


async def test_use_variable_binds_the_field_to_the_variable_name(fake: FakeLangflow) -> None:
    from lfx.mcp.server import configure_component

    flow = _flow_with_api_key_field()
    fake.on("GET", f"/flows/{FLOW}", flow)
    fake.on("GET", "/variables/", [{"name": "OPENAI_API_KEY", "type": "Credential", "value": "sk"}])
    fake.on("PATCH", f"/flows/{FLOW}", lambda request: request.json)
    async with client_scope(fake):
        result = await configure_component(FLOW, "M-1", use_variable={"api_key": "OPENAI_API_KEY"})

    saved = fake.sent("PATCH", f"/flows/{FLOW}")[0].json["data"]["nodes"][0]["data"]["node"]["template"]["api_key"]
    assert saved["value"] == "OPENAI_API_KEY"
    assert saved["load_from_db"] is True
    assert result["bound_variables"] == {"api_key": "OPENAI_API_KEY"}


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"use_variable": {"api_key": "MISSING"}}, "Unknown global variables"),
        ({"use_variable": {"temperature": "OPENAI_API_KEY"}}, "cannot hold a global variable"),
        ({"use_variable": {"nope": "OPENAI_API_KEY"}}, "does not exist"),
        ({"params": {"api_key": "sk"}, "use_variable": {"api_key": "OPENAI_API_KEY"}}, "both params and use_variable"),
    ],
)
async def test_invalid_use_variable_changes_nothing(fake: FakeLangflow, kwargs: dict, message: str) -> None:
    from lfx.mcp.server import configure_component

    fake.on("GET", f"/flows/{FLOW}", _flow_with_api_key_field())
    fake.on("GET", "/variables/", [{"name": "OPENAI_API_KEY", "type": "Credential"}])
    async with client_scope(fake):
        with pytest.raises(ToolInputError, match=message):
            await configure_component(FLOW, "M-1", **kwargs)

    assert fake.sent("PATCH", f"/flows/{FLOW}") == []


def _flow_with_model(*, real_time_refresh: bool) -> dict:
    flow = _flow_with_api_key_field()
    template = flow["data"]["nodes"][0]["data"]["node"]["template"]
    template["api_key"].update(value="openai-key", real_time_refresh=True)
    template["model"] = {
        "type": "model",
        "value": [{"provider": "OpenAI", "name": "gpt-4o"}],
        "real_time_refresh": real_time_refresh,
    }
    return flow


_ANTHROPIC = [{"provider": "Anthropic", "name": "claude-opus-5"}]


@pytest.mark.parametrize("real_time_refresh", [True, False])
@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"model": _ANTHROPIC}, ""),
        ({"model": [{"provider": "OpenAI", "name": "gpt-4o-mini"}]}, "openai-key"),
        ({"api_key": "new-key", "model": _ANTHROPIC}, "new-key"),  # pragma: allowlist secret
        ({"model": _ANTHROPIC, "api_key": "new-key"}, "new-key"),  # pragma: allowlist secret
    ],
)
async def test_a_new_model_of_another_provider_starts_without_the_previous_key(
    fake: FakeLangflow, params: dict, expected: str, *, real_time_refresh: bool
) -> None:
    from lfx.mcp.server import configure_component

    refreshes: list[dict] = []

    def refresh(request: Any) -> dict:
        refreshes.append(deepcopy(request.json))
        return {"template": deepcopy(request.json["template"])}

    fake.on("GET", f"/flows/{FLOW}", _flow_with_model(real_time_refresh=real_time_refresh))
    fake.on("POST", "/custom_component/update", refresh)
    fake.on("PATCH", f"/flows/{FLOW}", lambda request: request.json)
    async with client_scope(fake):
        await configure_component(FLOW, "M-1", params)

    saved = fake.sent("PATCH", f"/flows/{FLOW}")[0].json["data"]["nodes"][0]["data"]["node"]["template"]
    assert saved["model"]["value"] == params["model"]
    assert saved["api_key"]["value"] == expected
    model_refreshes = [body for body in refreshes if body["field"] == "model"]
    assert len(model_refreshes) == int(real_time_refresh)
    if "api_key" not in params:
        assert all(body["template"]["api_key"]["value"] == expected for body in model_refreshes)


async def test_a_flow_named_like_the_assistant_still_finds_its_own_runs(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.traces import get_flow_trace

    fake.on("GET", f"/flows/{FLOW}", {"id": FLOW, "name": "Assistant Flow"})
    traces = [
        {"id": "classifier-run", "name": f"translation_flow.py - {FLOW}"},
        {"id": "builder-run", "name": f"flow_builder_assistant - {FLOW}"},
        {"id": TRACE, "name": f"Assistant Flow - {FLOW}"},
    ]
    fake.on("GET", "/monitor/traces", {"traces": traces})
    fake.on("GET", f"/monitor/traces/{TRACE}", _trace(FLOW))
    async with client_scope(fake):
        result = await get_flow_trace(FLOW)

    assert result["trace_id"] == TRACE


async def test_latest_trace_skips_the_assistants_own_runs(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.traces import get_flow_trace

    fake.on(
        "GET",
        "/monitor/traces",
        {
            "traces": [
                {"id": "assistant-run", "name": f"Assistant Flow - {FLOW}"},
                {"id": "translation-run", "name": f"translation_flow.py - {FLOW}"},
                {"id": TRACE, "name": f"My flow - {FLOW}"},
            ]
        },
    )
    fake.on("GET", f"/monitor/traces/{TRACE}", _trace(FLOW))
    async with client_scope(fake):
        result = await get_flow_trace(FLOW)

    assert result["trace_id"] == TRACE
