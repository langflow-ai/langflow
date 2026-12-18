"""SearchApi table contract with real request preparation and offline responses."""

import json
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from lfx_bundles.searchapi.search import SearchComponent
from requests import HTTPError, Response, Timeout

ARTICLE = {"title": "Example", "link": "https://example.org", "snippet": "Organic result"}
OVERVIEW = {
    "markdown": "An **answer** with sources",
    "text_blocks": [{"type": "paragraph", "answer": "An answer", "reference_indexes": [3]}],
    "reference_links": [{"index": 3, "title": "Source", "link": "https://example.org/doc", "source": "Example"}],
}


def response(body, status=200):
    result = Response()
    result.status_code = status
    result._content = body if isinstance(body, bytes) else json.dumps(body).encode()
    return result


@pytest.fixture
def send():
    with patch("requests.Session.send") as transport:
        yield transport


def component(**kwargs):
    return SearchComponent(api_key="test-key", input_value="question", **kwargs)


@pytest.mark.parametrize("overview", [OVERVIEW, {"page_token": "deferred"}])
def test_existing_flows_keep_their_columns_and_request_count(send, overview):
    send.return_value = response({"ai_overview": overview, "organic_results": [ARTICLE, ARTICLE]})
    table = component(max_results=1, max_snippet_length=4).run_model()
    assert table.to_dict("records") == [{**ARTICLE, "title": "Exam", "snippet": "Orga", "text": "Organic result"}]
    send.assert_called_once()


def test_inline_answer_preserves_citation_indexes_and_counts_towards_limit(send):
    send.return_value = response(
        {"ai_overview": {**OVERVIEW, "page_token": "unused"}, "organic_results": [ARTICLE] * 2}
    )
    table = component(include_ai_overview=True, max_results=2, max_snippet_length=4).run_model()
    rows = json.loads(table.to_json(orient="records"))
    assert len(rows) == 2
    assert rows[0]["text"] == OVERVIEW["markdown"]
    assert rows[0]["snippet"] == "An *"
    assert rows[0]["text_blocks"] == OVERVIEW["text_blocks"]
    assert rows[0]["reference_links"] == OVERVIEW["reference_links"]
    assert rows[0]["result_type"] == "ai_overview"
    assert rows[1]["result_type"] == "organic"
    assert rows[1]["text"] == ARTICLE["snippet"]
    send.assert_called_once()


def test_deferred_request_uses_only_the_token_and_engine(send):
    token = "a+/b=c&d"  # noqa: S105 - exercise query encoding with a synthetic page token.
    send.side_effect = [response({"ai_overview": {"error": "deferred", "page_token": token}}), response(OVERVIEW)]
    result = component(include_ai_overview=True, search_params={"gl": "us"}).fetch_content()
    assert result[0].get_text() == OVERVIEW["markdown"]
    assert result[0].data["reference_links"] == OVERVIEW["reference_links"]
    first, second = send.call_args_list
    assert parse_qs(urlsplit(first.args[0].url).query) == {"q": ["question"], "gl": ["us"], "engine": ["google"]}
    request = second.args[0]
    assert request.url.split("?")[0] == "https://www.searchapi.io/api/v1/search"
    assert parse_qs(urlsplit(request.url).query) == {"engine": ["google_ai_overview"], "page_token": [token]}
    assert request.headers["Authorization"] == "Bearer test-key"
    assert second.kwargs["timeout"] > 0


@pytest.mark.parametrize("engine", ["bing", "duckduckgo"])
def test_other_engines_never_follow_tokens(send, engine):
    send.return_value = response({"organic_results": [ARTICLE], "ai_overview": {"page_token": "unused"}})
    rows = component(engine=engine, include_ai_overview=True).fetch_content()
    assert rows[0].get_text() == ARTICLE["snippet"]
    send.assert_called_once()


@pytest.mark.parametrize(
    "failure",
    [
        Timeout(),
        response({}, 429),
        response({"error": "expired"}),
        response(None),
        response({"page_token": "again"}),
        response(b"invalid json"),
    ],
)
def test_failed_lookup_preserves_organic_rows_without_retry(send, failure):
    send.side_effect = [response({"organic_results": [ARTICLE], "ai_overview": {"page_token": "short-lived"}}), failure]
    rows = component(include_ai_overview=True).fetch_content()
    assert [row.get_text() for row in rows] == [ARTICLE["snippet"]]
    assert send.call_count == 2


def test_initial_search_failure_is_not_silenced(send):
    send.return_value = response({}, 403)
    with pytest.raises(HTTPError):
        component(include_ai_overview=True).fetch_content()


@pytest.mark.parametrize("overview", [None, {}, {"markdown": " "}, {"error": "absent"}, "unexpected"])
def test_missing_overview_keeps_the_opt_in_table_schema(send, overview):
    send.return_value = response({"ai_overview": overview, "organic_results": [ARTICLE]})
    table = component(include_ai_overview=True).run_model()
    assert table.to_dict("records") == [
        {**ARTICLE, "text": ARTICLE["snippet"], "result_type": "organic", "text_blocks": [], "reference_links": []}
    ]
    send.assert_called_once()


def test_zero_limit_skips_the_extra_request(send):
    send.return_value = response({"ai_overview": {"page_token": "unused"}, "organic_results": [ARTICLE]})
    assert component(include_ai_overview=True, max_results=0).fetch_content() == []
    send.assert_called_once()


def test_an_answer_without_sources_still_has_text(send):
    send.return_value = response({"ai_overview": {"markdown": "Answer"}, "organic_results": None})
    (row,) = component(include_ai_overview=True).fetch_content()
    assert row.get_text() == "Answer"
    assert row.data["reference_links"] == []
    assert row.data["text_blocks"] == []


def test_params_overriding_the_engine_are_respected(send):
    send.return_value = response({"ai_overview": {"page_token": "unused"}, "organic_results": [ARTICLE]})
    rows = component(include_ai_overview=True, search_params={"engine": "bing"}).fetch_content()
    assert rows[0].data == {**ARTICLE, "text": ARTICLE["snippet"]}
    send.assert_called_once()


def test_expired_token_is_not_logged_or_returned(send):
    send.side_effect = [
        response({"ai_overview": {"page_token": "sensitive-page"}, "organic_results": [ARTICLE]}),
        response({"error": "expired"}, 400),
    ]
    search = component(include_ai_overview=True)
    with patch.object(search, "log") as log:
        table = search.run_model()
    log.assert_called_once()
    assert "sensitive-page" not in str(log.call_args)
    assert "sensitive-page" not in table.to_json()
    assert table.to_dict("records")[0]["result_type"] == "organic"


def test_one_row_limit_prefers_overview_and_does_not_truncate_text(send):
    send.return_value = response({"organic_results": [ARTICLE], "ai_overview": OVERVIEW})
    table = component(include_ai_overview=True, max_results=1, max_snippet_length=0).run_model()
    (row,) = table.to_data_list()
    assert row.get_text() == OVERVIEW["markdown"]
    assert row.data["snippet"] == ""


def test_null_engine_override_follows_the_wrappers_google_default(send):
    send.return_value = response({"ai_overview": OVERVIEW, "organic_results": [ARTICLE]})
    rows = component(include_ai_overview=True, search_params={"engine": None}).fetch_content()
    assert parse_qs(urlsplit(send.call_args.args[0].url).query)["engine"] == ["google"]
    assert rows[0].get_text() == OVERVIEW["markdown"]


@pytest.mark.parametrize(
    "invalid",
    [
        {"reference_links": {}},
        {"reference_links": [None]},
        {"reference_links": [{"index": 3, "link": " "}]},
        {"reference_links": OVERVIEW["reference_links"] * 2},
        {"text_blocks": "not a list"},
        {"text_blocks": [None]},
        {"text_blocks": [{"reference_indexes": "3"}]},
        {"text_blocks": [{"reference_indexes": [[]]}]},
        {"text_blocks": [{"items": [{"reference_indexes": [4]}]}]},
    ],
)
def test_invalid_deferred_citations_do_not_displace_the_only_organic_result(send, invalid):
    send.side_effect = [
        response({"ai_overview": {"page_token": "deferred"}, "organic_results": [ARTICLE]}),
        response({**OVERVIEW, **invalid}),
    ]
    (row,) = component(include_ai_overview=True, max_results=1).fetch_content()
    assert row.get_text() == ARTICLE["snippet"]
    assert row.data["result_type"] == "organic"


def test_inline_citations_must_resolve_to_a_source(send):
    send.return_value = response({"ai_overview": {**OVERVIEW, "reference_links": []}, "organic_results": [ARTICLE]})
    (row,) = component(include_ai_overview=True, max_results=1).fetch_content()
    assert row.get_text() == ARTICLE["snippet"]


def test_nested_citations_preserve_nonconsecutive_source_indexes(send):
    blocks = [{"type": "unordered_list", "items": OVERVIEW["text_blocks"]}]
    send.return_value = response({"ai_overview": {**OVERVIEW, "text_blocks": blocks}})
    (row,) = component(include_ai_overview=True).fetch_content()
    assert row.data["text_blocks"] == blocks
    assert row.data["reference_links"] == OVERVIEW["reference_links"]
