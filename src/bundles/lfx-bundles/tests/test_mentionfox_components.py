"""Tests for the MentionFox bundle: request shapes, answer parsing and error handling (no key, no network)."""

import json
import re
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

pytest.importorskip("lfx_bundles")

from lfx_bundles.mentionfox import (
    MentionFoxComparePeopleComponent,
    MentionFoxDossierComponent,
    MentionFoxDraftFollowUpComponent,
    MentionFoxEnrichPersonComponent,
    MentionFoxFindBuyersNowComponent,
    MentionFoxOrderFullReportComponent,
    MentionFoxRecentResearchComponent,
    MentionFoxScanForMentionsComponent,
    MentionFoxSnapshotComponent,
    MentionFoxSourceCheckComponent,
)
from lfx_bundles.mentionfox.mentionfox_common import MentionFoxError, call_tool

KEY = "mf_test_key_not_a_real_key"
REQUEST = "lfx_bundles.mentionfox.mentionfox_common.httpx.request"

COMPONENTS = [
    MentionFoxSourceCheckComponent,
    MentionFoxSnapshotComponent,
    MentionFoxOrderFullReportComponent,
    MentionFoxEnrichPersonComponent,
    MentionFoxDossierComponent,
    MentionFoxComparePeopleComponent,
    MentionFoxFindBuyersNowComponent,
    MentionFoxScanForMentionsComponent,
    MentionFoxRecentResearchComponent,
    MentionFoxDraftFollowUpComponent,
]


def reply(status=200, payload=None, text=None):
    r = MagicMock()
    r.status_code = status
    r.text = json.dumps(payload) if text is None else text
    return r


def tool_answer(structured=None, text=None, *, is_error=False):
    result = {"content": [{"type": "text", "text": text if text is not None else json.dumps(structured)}]}
    if structured is not None:
        result["structuredContent"] = structured
    if is_error:
        result["isError"] = True
    return reply(payload={"jsonrpc": "2.0", "id": 1, "result": result})


@pytest.mark.parametrize("component_class", COMPONENTS)
def test_component_has_a_key_input_a_result_output_and_plain_text(component_class):
    names = [i.name for i in component_class.inputs]
    assert names[0] == "api_key"
    assert [o.name for o in component_class.outputs] == ["result"]
    assert component_class.description
    assert "_" not in component_class.display_name
    assert component_class.display_name.startswith("MentionFox")
    assert component_class.name.startswith("MentionFox")


@pytest.mark.parametrize("component_class", COMPONENTS)
def test_visible_text_follows_the_copy_rules(component_class):
    texts = [component_class.display_name, component_class.description, component_class.documentation]
    texts += [str(getattr(i, "info", "") or "") for i in component_class.inputs]
    joined = " ".join(texts)
    assert "Vetting" not in joined
    assert not re.search(r"[$€£]\s?\d", joined), "no typed prices"
    assert all("?ref=langflow" in url for url in re.findall(r"https://mentionfox\.com\S*", joined))


def test_package_files_hold_no_unmarked_mentionfox_links():
    package = Path(__file__).resolve().parents[1] / "src" / "lfx_bundles" / "mentionfox"
    for path in package.glob("*.py"):
        for url in re.findall(r"https://mentionfox\.com[^\s\"')]*", path.read_text(encoding="utf-8")):
            assert "ref=langflow" in url, f"{path.name}: {url}"


def test_request_is_json_rpc_tools_call_with_bearer_key_and_no_empty_fields():
    with patch(REQUEST, return_value=tool_answer({"verdict": "verified"})) as req:
        out = MentionFoxSourceCheckComponent(api_key=KEY, input_text="Jane Example, CEO", person_name="").build_result()
    args, kwargs = req.call_args
    assert args == ("POST", "https://mentionfox.com/mcp?ref=langflow")
    assert kwargs["headers"]["Authorization"] == f"Bearer {KEY}"
    assert kwargs["json"] == {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "source_check", "arguments": {"input": "Jane Example, CEO"}},
    }
    assert out.data == {"verdict": "verified"}


def test_source_check_maps_the_renamed_inputs():
    with patch(REQUEST, return_value=tool_answer({})) as req:
        MentionFoxSourceCheckComponent(
            api_key=KEY, input_text="pitch", person_name="Jane", claimed_title="CEO", employer="Example"
        ).build_result()
    assert req.call_args.kwargs["json"]["params"]["arguments"] == {
        "input": "pitch",
        "name": "Jane",
        "title": "CEO",
        "employer": "Example",
    }


@pytest.mark.parametrize(
    ("component", "tool", "values", "expected"),
    [
        (
            MentionFoxSnapshotComponent,
            "get_snapshot",
            {"subject": "Example Inc", "subject_type": "company"},
            {"subject": "Example Inc", "subject_type": "company"},
        ),
        (
            MentionFoxOrderFullReportComponent,
            "get_full_report",
            {"subject": "Example Inc", "subject_type": "company", "company": "Example"},
            {"subject": "Example Inc", "subject_type": "company", "company": "Example"},
        ),
        (
            MentionFoxEnrichPersonComponent,
            "enrich_person",
            {"person_name": "Jane Example", "company": "Example"},
            {"name": "Jane Example", "company": "Example"},
        ),
        (
            MentionFoxDossierComponent,
            "get_dossier",
            {"person_name": "Jane Example"},
            {"name": "Jane Example"},
        ),
        (
            MentionFoxFindBuyersNowComponent,
            "find_buyers_now",
            {"url": "https://example.com", "days": 90, "limit": 5, "state": "CA"},
            {"url": "https://example.com", "days": 90, "limit": 5, "state": "CA"},
        ),
        (
            MentionFoxScanForMentionsComponent,
            "scan_for_mentions",
            {"topic": "Example", "hours_back": 12, "sources": "reddit, news"},
            {"topic": "Example", "hours_back": 12, "sources": ["reddit", "news"]},
        ),
        (
            MentionFoxRecentResearchComponent,
            "get_my_recent_research",
            {"limit": 1},
            {"limit": 1},
        ),
        (
            MentionFoxDraftFollowUpComponent,
            "draft_follow_up",
            {"lead": "jane@example.com"},
            {"lead": "jane@example.com"},
        ),
    ],
)
def test_each_component_calls_its_own_tool_with_its_arguments(component, tool, values, expected):
    with patch(REQUEST, return_value=tool_answer({"ok": True})) as req:
        out = component(api_key=KEY, **values).build_result()
    params = req.call_args.kwargs["json"]["params"]
    assert params["name"] == tool
    assert params["arguments"] == expected
    assert out.data == {"ok": True}


def test_compare_people_sends_a_list_of_names():
    with patch(REQUEST, return_value=tool_answer({"ok": True})) as req:
        MentionFoxComparePeopleComponent(
            api_key=KEY, people="Jane Example\n Joe Sample \n", context="hiring"
        ).build_result()
    arguments = req.call_args.kwargs["json"]["params"]["arguments"]
    assert arguments == {"people": ["Jane Example", "Joe Sample"], "context": "hiring"}


@pytest.mark.parametrize("people", ["Jane Example", "", "a\nb\nc\nd\ne\nf"])
def test_compare_people_needs_two_to_five_names_and_makes_no_request(people):
    with patch(REQUEST) as req, pytest.raises(MentionFoxError, match="two to five"):
        MentionFoxComparePeopleComponent(api_key=KEY, people=people).build_result()
    req.assert_not_called()


def test_a_text_answer_that_is_json_is_parsed():
    with patch(REQUEST, return_value=tool_answer(text='{"profile_count": 1}')):
        out = call_tool(KEY, "get_my_recent_research", {"limit": 1})
    assert out == {"profile_count": 1}


def test_a_plain_text_answer_is_kept_as_text():
    with patch(REQUEST, return_value=tool_answer(text="Nothing found.")):
        out = call_tool(KEY, "scan_for_mentions", {"topic": "x"})
    assert out == {"text": "Nothing found."}


def test_an_event_stream_answer_is_read():
    body = {"jsonrpc": "2.0", "id": 1, "result": {"content": [], "structuredContent": {"ok": 1}}}
    with patch(REQUEST, return_value=reply(text="event: message\ndata: " + json.dumps(body) + "\n\n")):
        assert call_tool(KEY, "get_snapshot", {}) == {"ok": 1}


def test_a_tool_error_raises_with_its_message():
    with (
        patch(REQUEST, return_value=tool_answer(text="Not enough credits", is_error=True)),
        pytest.raises(MentionFoxError, match="Not enough credits"),
    ):
        call_tool(KEY, "get_full_report", {"subject": "x"})


def test_a_json_rpc_error_raises():
    error = reply(payload={"jsonrpc": "2.0", "id": 1, "error": {"code": -32602, "message": "Invalid params"}})
    with patch(REQUEST, return_value=error), pytest.raises(MentionFoxError, match="Invalid params"):
        call_tool(KEY, "get_snapshot", {})


def test_http_error_names_the_status():
    with (
        patch(REQUEST, return_value=reply(status=401, text='{"error": "bad key"}')),
        pytest.raises(MentionFoxError, match="401"),
    ):
        call_tool(KEY, "get_my_recent_research", {})


def test_missing_key_is_a_plain_error_and_makes_no_request():
    with patch(REQUEST) as req, pytest.raises(MentionFoxError, match="API key"):
        call_tool("", "get_my_recent_research", {})
    req.assert_not_called()


def test_a_stream_that_ends_after_a_notification_is_an_error():
    note = {"jsonrpc": "2.0", "method": "notifications/progress", "params": {"progress": 1}}
    stream = reply(text="event: message\ndata: " + json.dumps(note) + "\n\n")
    with patch(REQUEST, return_value=stream) as req, pytest.raises(MentionFoxError, match="no answer"):
        call_tool(KEY, "get_full_report", {"subject": "x"})
    assert req.call_count == 1


def test_a_notification_after_the_answer_is_skipped():
    answer = {"jsonrpc": "2.0", "id": 1, "result": {"content": [], "structuredContent": {"ok": 1}}}
    note = {"jsonrpc": "2.0", "method": "notifications/progress", "params": {"progress": 1}}
    lines = "".join("data: " + json.dumps(message) + "\n\n" for message in (answer, note))
    with patch(REQUEST, return_value=reply(text=lines)):
        assert call_tool(KEY, "get_snapshot", {}) == {"ok": 1}


@pytest.mark.parametrize("component_class", COMPONENTS)
def test_component_keeps_the_base_run(component_class):
    assert "run" not in vars(component_class)
    assert component_class.outputs[0].method == "build_result"


def test_calling_a_component_directly_returns_its_result():
    with patch(REQUEST, return_value=tool_answer({"ok": True})):
        results, _ = MentionFoxRecentResearchComponent()(api_key=KEY, limit=1)
    assert results["result"].data == {"ok": True}
