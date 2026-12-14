"""Unit tests for the Tensorust components with mocked HTTP calls.

Requests are intercepted at ``httpx.Client.request``, so the tests exercise the real
endpoint selection, payloads, headers and error handling.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import httpx
import pytest
from fastapi.encoders import jsonable_encoder
from langchain_core.language_models.fake_chat_models import FakeListChatModel, FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.prompts import ChatPromptTemplate
from lfx.custom.custom_component.component import Component
from lfx.schema.message import Message
from lfx_bundles.tensorust.tensorust_business_screen import TensorustBusinessScreenComponent, parse_names
from lfx_bundles.tensorust.tensorust_common import ROUTER_BASE_URL, SHOP_BASE_URL, USER_AGENT
from lfx_bundles.tensorust.tensorust_grounding import TensorustGroundingCheckComponent
from lfx_bundles.tensorust.tensorust_router import TensorustRouterComponent, model_aliases, routing_messages

CATALOG = {
    "models": [
        {
            "id": "openai/gpt-4o",
            "aliases": {"openrouter": "openai/gpt-4o", "litellm": "gpt-4o", "bedrock": None},
            "price": {"input_per_1m": 2.5, "output_per_1m": 10},
        },
        {
            "id": "openai/gpt-4o-mini",
            "aliases": {"openrouter": "openai/gpt-4o-mini", "litellm": "gpt-4o-mini", "bedrock": None},
            "price": {"input_per_1m": 0.15, "output_per_1m": 0.6},
        },
        {
            "id": "meta/llama-3.3-70b-instruct",
            "aliases": {
                "openrouter": "meta-llama/llama-3.3-70b-instruct",
                "bedrock": "meta.llama3-3-70b-instruct-v1:0",
            },
            "price": {"input_per_1m": 0.72, "output_per_1m": 0.72},
        },
    ]
}
ROUTE = {"decision_id": "dec_1", "model": "openai/gpt-4o-mini", "baseline": "openai/gpt-4o", "est_savings_usd": 0.004}


class NamedFake(FakeListChatModel):
    model_name: str = "gpt-4o"


class NamedMessagesFake(FakeMessagesListChatModel):
    model_name: str = "gpt-4o-mini"


def _response(status_code: int = 200, *, json_body: Any = None, text: str | None = None) -> httpx.Response:
    request = httpx.Request("GET", ROUTER_BASE_URL)
    if text is not None:
        return httpx.Response(status_code, text=text, request=request)
    return httpx.Response(status_code, json=json_body, request=request)


def _router_api(route: dict[str, Any] | None = None, *, usage: dict[str, Any] | None = None, fail: bool = False):
    calls: list[dict[str, Any]] = []

    def handler(_client, method, url, **kwargs):
        calls.append({"method": method, "url": url, **kwargs})
        if fail:
            msg = "down"
            raise httpx.ConnectError(msg)
        if url.endswith("/v1/models"):
            return _response(json_body=CATALOG)
        if url.endswith("/v1/route"):
            return _response(json_body=route or ROUTE)
        if url.endswith("/v1/usage"):
            return _response(json_body=usage or {"measured_savings_usd": 0.0012, "fee_usd": 0.00024})
        return _response(404, json_body={"error": "not found"})

    return calls, handler


def _router(models: list[Any], **values) -> TensorustRouterComponent:
    component = TensorustRouterComponent()
    component.set(**{"input_value": "What is 2 + 2?", "api_key": "", **values})
    # set() wires a list of objects one connection at a time, so assign the model list directly.
    component.models = models
    return component


ALL_COMPONENTS = [TensorustRouterComponent, TensorustGroundingCheckComponent, TensorustBusinessScreenComponent]


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
def test_input_names_do_not_shadow_component_attributes(component_class: type[Component]) -> None:
    shadowed = [inp.name for inp in component_class.inputs if hasattr(Component, inp.name)]
    assert not shadowed, f"{component_class.__name__} inputs shadow Component attributes: {shadowed}"


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
def test_metadata_and_optional_keys(component_class: type[Component]) -> None:
    component = component_class()
    assert component.icon == "Tensorust"
    assert "tensorust.com" in component.documentation
    secrets = [inp for inp in component_class.inputs if type(inp).__name__ == "SecretStrInput"]
    assert len(secrets) == 1
    assert not secrets[0].required


@pytest.mark.unit
class TestTensorustRouter:
    def test_aliases_cover_ids_gateway_names_and_bare_names(self) -> None:
        aliases = model_aliases(CATALOG)
        assert aliases["gpt-4o-mini"] == "openai/gpt-4o-mini"
        assert aliases["openai/gpt-4o"] == "openai/gpt-4o"
        assert aliases["meta.llama3-3-70b-instruct-v1:0"] == "meta/llama-3.3-70b-instruct"
        assert aliases["llama-3.3-70b-instruct"] == "meta/llama-3.3-70b-instruct"

    def test_routes_to_the_chosen_model_without_a_key(self) -> None:
        big = NamedFake(responses=["big answer"], model_name="gpt-4o")
        small = NamedFake(responses=["small answer"], model_name="gpt-4o-mini")
        calls, handler = _router_api()
        component = _router([big, small])
        with patch("httpx.Client.request", autospec=True, side_effect=handler):
            out = component.route_and_run()

        assert out == "small answer"
        assert component.get_selected_model() == "gpt-4o-mini"
        route = next(c for c in calls if c["url"].endswith("/v1/route"))
        assert route["json"] == {
            "messages": [{"role": "user", "content": "What is 2 + 2?"}],
            "models": ["openai/gpt-4o", "openai/gpt-4o-mini"],
            "baseline": "openai/gpt-4o",
        }
        assert "Authorization" not in route["headers"]
        assert route["headers"]["User-Agent"] == USER_AGENT
        # Without a key nothing is billed, so no usage report.
        assert not [c for c in calls if c["url"].endswith("/v1/usage")]
        assert component.get_decision().data["routed"] is True

    def test_key_reports_token_usage_of_the_routed_call(self) -> None:
        big = NamedFake(responses=["big answer"], model_name="gpt-4o")
        usage = {"input_tokens": 120, "output_tokens": 30, "total_tokens": 150}
        small = NamedMessagesFake(responses=[AIMessage(content="small answer", usage_metadata=usage)])
        calls, handler = _router_api()
        component = _router([big, small], api_key="trk_test", cost_weight=0.05, system_message="Be brief.")
        with patch("httpx.Client.request", autospec=True, side_effect=handler):
            out = component.route_and_run()

        assert out == "small answer"
        route = next(c for c in calls if c["url"].endswith("/v1/route"))
        assert route["headers"]["Authorization"] == "Bearer trk_test"
        assert route["json"]["lambda"] == 0.05
        assert route["json"]["messages"][0] == {"role": "system", "content": "Be brief."}
        report = next(c for c in calls if c["url"].endswith("/v1/usage"))
        assert report["json"] == {"decision_id": "dec_1", "input_tokens": 120, "output_tokens": 30}
        assert component.get_decision().data["usage"]["fee_usd"] == 0.00024

    def test_explicit_baseline_is_sent(self) -> None:
        models = [
            NamedFake(responses=["a"], model_name="gpt-4o-mini"),
            NamedFake(responses=["b"], model_name="meta-llama/llama-3.3-70b-instruct"),
        ]
        calls, handler = _router_api(route={**ROUTE, "model": "meta/llama-3.3-70b-instruct"})
        component = _router(models, baseline="openai/gpt-4o")
        with patch("httpx.Client.request", autospec=True, side_effect=handler):
            assert component.route_and_run() == "b"
        route = next(c for c in calls if c["url"].endswith("/v1/route"))
        assert route["json"]["baseline"] == "openai/gpt-4o"
        assert route["json"]["models"] == ["openai/gpt-4o-mini", "meta/llama-3.3-70b-instruct"]

    def test_unknown_models_are_not_routed(self) -> None:
        first = NamedFake(responses=["first"], model_name="claude-sonnet-4-6")
        other = NamedFake(responses=["other"], model_name="gpt-4o-mini")
        calls, handler = _router_api()
        component = _router([first, other])
        with patch("httpx.Client.request", autospec=True, side_effect=handler):
            assert component.route_and_run() == "first"
        assert [c["url"] for c in calls] == [f"{ROUTER_BASE_URL}/v1/models"]
        assert component.get_decision().data["routed"] is False

    def test_router_down_falls_back_to_the_first_model(self) -> None:
        first = NamedFake(responses=["first"], model_name="gpt-4o")
        second = NamedFake(responses=["second"], model_name="gpt-4o-mini")
        _, handler = _router_api(fail=True)
        component = _router([first, second])
        with patch("httpx.Client.request", autospec=True, side_effect=handler):
            assert component.route_and_run() == "first"
        decision = component.get_decision().data
        assert decision["routed"] is False
        assert "Could not reach" in decision["reason"]

    def test_a_choice_outside_the_candidates_is_ignored(self) -> None:
        first = NamedFake(responses=["first"], model_name="gpt-4o")
        second = NamedFake(responses=["second"], model_name="gpt-4o-mini")
        _, handler = _router_api(route={**ROUTE, "model": "meta/llama-3.3-70b-instruct"})
        component = _router([first, second])
        with patch("httpx.Client.request", autospec=True, side_effect=handler):
            assert component.route_and_run() == "first"
        assert component.get_decision().data["routed"] is False

    def test_needs_a_model(self) -> None:
        with pytest.raises(ValueError, match="Connect at least one"):
            _router([]).route_and_run()

    def test_routing_sends_text_only(self) -> None:
        message = Message(text="  Describe the chart  ")
        assert routing_messages(message, "Be brief.") == [
            {"role": "system", "content": "Be brief."},
            {"role": "user", "content": "Describe the chart"},
        ]
        assert routing_messages(Message(text=""), None) == []

    def test_attached_images_are_not_sent_to_the_router(self) -> None:
        message = Message(text="Describe the chart", files=["chart.png"])
        big = NamedFake(responses=[], model_name="gpt-4o")
        small = NamedFake(responses=[], model_name="gpt-4o-mini")
        calls, handler = _router_api()
        component = _router([big, small], input_value=message)
        with patch("httpx.Client.request", autospec=True, side_effect=handler):
            component.get_selected_model()
        route = next(c for c in calls if c["url"].endswith("/v1/route"))
        assert route["json"]["messages"] == [{"role": "user", "content": "Describe the chart"}]
        assert "chart.png" not in str(route["json"])

    def test_prompt_with_a_system_message_reaches_the_model(self) -> None:
        prompt = ChatPromptTemplate.from_messages([SystemMessage(content="Be terse."), HumanMessage(content="2 + 2?")])
        message = Message(text="2 + 2?")
        message.prompt = jsonable_encoder(prompt.to_json())
        first = NamedFake(responses=["first"], model_name="gpt-4o")
        second = NamedFake(responses=["four"], model_name="gpt-4o-mini")
        calls, handler = _router_api()
        component = _router([first, second], input_value=message)
        with patch("httpx.Client.request", autospec=True, side_effect=handler):
            assert component.route_and_run() == "four"
        route = next(c for c in calls if c["url"].endswith("/v1/route"))
        assert route["json"]["messages"] == [{"role": "user", "content": "2 + 2?"}]

    def test_usage_does_not_carry_over_between_runs(self) -> None:
        big = NamedFake(responses=["big"], model_name="gpt-4o")
        first_usage = {"input_tokens": 120, "output_tokens": 30, "total_tokens": 150}
        second_usage = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
        small = NamedMessagesFake(
            responses=[
                AIMessage(content="one", usage_metadata=first_usage),
                AIMessage(content="two", usage_metadata=second_usage),
            ]
        )
        calls, handler = _router_api()
        component = _router([big, small], api_key="trk_test")
        with patch("httpx.Client.request", autospec=True, side_effect=handler):
            component.route_and_run()
            component.route_and_run()
        reports = [c["json"] for c in calls if c["url"].endswith("/v1/usage")]
        assert [(r["input_tokens"], r["output_tokens"]) for r in reports] == [(120, 30), (10, 5)]

    def test_selected_model_alone_routes_without_calling_a_model(self) -> None:
        big = NamedFake(responses=[], model_name="gpt-4o")
        small = NamedFake(responses=[], model_name="gpt-4o-mini")
        calls, handler = _router_api()
        component = _router([big, small])
        with patch("httpx.Client.request", autospec=True, side_effect=handler):
            assert component.get_selected_model() == "gpt-4o-mini"
            assert component.get_decision().data["model"] == "openai/gpt-4o-mini"
        # One routing decision serves both outputs.
        assert len([c for c in calls if c["url"].endswith("/v1/route")]) == 1

    def test_metadata_outputs_route_again_in_a_new_run(self) -> None:
        big = NamedFake(responses=[], model_name="gpt-4o")
        small = NamedFake(responses=[], model_name="gpt-4o-mini")
        calls, handler = _router_api()
        component = _router([big, small])
        graph = type("Graph", (), {"_run_id": "run-1"})()
        component._vertex = type("Vertex", (), {"graph": graph})()
        with patch("httpx.Client.request", autospec=True, side_effect=handler):
            component.get_selected_model()
            component.get_decision()
            graph._run_id = "run-2"
            # Same input text, new run: the earlier run's decision is not reused.
            component.get_decision()
        assert len([c for c in calls if c["url"].endswith("/v1/route")]) == 2


def _grounding(**values) -> TensorustGroundingCheckComponent:
    component = TensorustGroundingCheckComponent()
    component.set(
        **{
            "context": "Revenue was $12.4 million in Q3 2026.",
            "response": "Revenue was $15 million.",
            "api_key": "",
            **values,
        }
    )
    return component


@pytest.mark.unit
class TestTensorustGroundingCheck:
    def test_flags_unsupported_numbers(self) -> None:
        body = {
            "demo": True,
            "hallucination_probability": 0.71,
            "flagged": True,
            "threshold": 0.34,
            "method": "lexical",
            "unsupported": {"numbers": ["15"], "names": []},
        }
        with patch("httpx.Client.request", return_value=_response(json_body=body)) as request:
            result = _grounding(question="What was Q3 revenue?").check_grounding()

        method, url = request.call_args.args
        assert (method, url) == ("POST", f"{ROUTER_BASE_URL}/v1/grounding")
        assert request.call_args.kwargs["json"] == {
            "source": "Revenue was $12.4 million in Q3 2026.",
            "answer": "Revenue was $15 million.",
            "question": "What was Q3 revenue?",
        }
        assert "Authorization" not in request.call_args.kwargs["headers"]
        assert result.data["flagged"] is True
        assert result.data["text"] == "Flagged: hallucination probability 0.71 (threshold 0.34). Not in the source: 15."

    def test_model_check_needs_a_key(self) -> None:
        body = {"hallucination_probability": 0.02, "flagged": False, "unsupported": {}}
        with patch("httpx.Client.request", return_value=_response(json_body=body)) as request:
            _grounding(model_check=True).check_grounding()
        assert "verify" not in request.call_args.kwargs["json"]
        with patch("httpx.Client.request", return_value=_response(json_body=body)) as request:
            result = _grounding(model_check=True, api_key="trk_k").check_grounding()
        assert request.call_args.kwargs["json"]["verify"] is True
        assert request.call_args.kwargs["headers"]["Authorization"] == "Bearer trk_k"
        assert result.data["text"] == (
            "Not flagged: hallucination probability 0.02. Every number and name is in the source."
        )

    def test_strict_mode_flags_any_unsupported_item(self) -> None:
        body = {
            "hallucination_probability": 0.09,
            "flagged": False,
            "threshold": 0.34,
            "unsupported": {"numbers": ["400"], "names": ["Chicago"]},
        }
        with patch("httpx.Client.request", return_value=_response(json_body=body)):
            strict = _grounding().check_grounding()
            lenient = _grounding(strict=False).check_grounding()
        assert strict.data["flagged"] is True
        assert strict.data["service_flagged"] is False
        assert strict.data["text"].endswith("Not in the source: 400, Chicago.")
        assert lenient.data["flagged"] is False

    def test_missing_input_makes_no_request(self) -> None:
        with patch("httpx.Client.request") as request:
            result = _grounding(response=" ").check_grounding()
        request.assert_not_called()
        assert "required" in result.data["error"]

    @pytest.mark.parametrize(
        ("response", "message"),
        [
            (
                _response(429, json_body={"error": {"message": "demo limit"}}),
                "rate limit exceeded (429); add an API key",
            ),
            (_response(502, text="Bad Gateway"), "Tensorust API error (502): Bad Gateway"),
            (_response(200, text="<html>"), "not JSON"),
        ],
    )
    def test_api_errors_are_returned(self, response: httpx.Response, message: str) -> None:
        with patch("httpx.Client.request", return_value=response):
            result = _grounding().check_grounding()
        assert message in result.data["error"]


def _screen_api(answer_count: int | None = None):
    calls: list[dict[str, Any]] = []

    def handler(_client, method, url, **kwargs):
        calls.append({"method": method, "url": url, **kwargs})
        entities = kwargs["json"]["entities"]
        results = [
            {
                "query": {"name": e["name"], "as_of": e.get("as_of", "2026-12-07")},
                "decision": "review" if e["name"] == "Hikvision" else "clear",
                "reasons": ["Name matches Hikvision on 1260H, FCC_COVERED, SEC889."]
                if e["name"] == "Hikvision"
                else [],
                "restricted_list_hits": [{"lists": [{"list": "SEC889"}, {"list": "1260H"}]}]
                if e["name"] == "Hikvision"
                else [],
                "sanctions_hits": [{"list": "Consolidated (non-SDN)"}] if e["name"] == "Hikvision" else [],
                "affiliate_hits": [],
            }
            for e in entities
        ]
        return _response(json_body={"count": len(results), "results": results[: answer_count or len(results)]})

    return calls, handler


@pytest.mark.unit
class TestTensorustBusinessScreen:
    def test_parse_names(self) -> None:
        assert parse_names("Hikvision\n\n  Acme Supply LLC \nHikvision\n") == ["Hikvision", "Acme Supply LLC"]

    def test_screens_with_the_preview_key(self) -> None:
        calls, handler = _screen_api()
        component = TensorustBusinessScreenComponent()
        component.set(names="Hikvision\nAcme Supply LLC", api_key="")
        with patch("httpx.Client.request", autospec=True, side_effect=handler):
            frame = component.screen_businesses()

        assert len(calls) == 1
        assert calls[0]["url"] == f"{SHOP_BASE_URL}/api/v1/kyb/screen"
        assert calls[0]["headers"]["X-API-Key"] == "preview"
        assert calls[0]["json"] == {"entities": [{"name": "Hikvision"}, {"name": "Acme Supply LLC"}]}
        rows = frame.to_dict(orient="records")
        assert [r["decision"] for r in rows] == ["review", "clear"]
        assert rows[0]["restricted_lists"] == "1260H, SEC889"
        assert rows[0]["sanctions_lists"] == "Consolidated (non-SDN)"

    def test_batches_of_25_keep_order_and_send_as_of(self) -> None:
        names = [f"Company {i}" for i in range(30)]
        calls, handler = _screen_api()
        component = TensorustBusinessScreenComponent()
        component.set(names="\n".join(names), as_of="2026-06-30", api_key="tdk_live")
        with patch("httpx.Client.request", autospec=True, side_effect=handler):
            frame = component.screen_businesses()

        assert [len(c["json"]["entities"]) for c in calls] == [25, 5]
        assert all(c["headers"]["X-API-Key"] == "tdk_live" for c in calls)
        assert calls[0]["json"]["entities"][0] == {"name": "Company 0", "as_of": "2026-06-30"}
        assert frame["name"].tolist() == names

    def test_short_answer_is_an_error(self) -> None:
        _, handler = _screen_api(answer_count=1)
        component = TensorustBusinessScreenComponent()
        component.set(names="A\nB", api_key="")
        with patch("httpx.Client.request", autospec=True, side_effect=handler):
            frame = component.screen_businesses()
        rows = frame.to_dict(orient="records")
        assert [(r["name"], r["decision"]) for r in rows] == [("A", "error"), ("B", "error")]
        assert "returned 1 results for 2 names" in rows[0]["reasons"]

    def test_null_results_are_errors_not_dropped(self) -> None:
        def handler(*_args, **_kwargs):
            result = {"query": {"name": "A"}, "decision": "clear", "reasons": []}
            return _response(json_body={"count": 2, "results": [result, None]})

        component = TensorustBusinessScreenComponent()
        component.set(names="A\nB", api_key="")
        with patch("httpx.Client.request", autospec=True, side_effect=handler):
            frame = component.screen_businesses()
        rows = frame.to_dict(orient="records")
        assert [(r["name"], r["decision"]) for r in rows] == [("A", "error"), ("B", "error")]

    def test_a_failed_batch_keeps_the_completed_one(self) -> None:
        names = [f"Company {i}" for i in range(30)]
        calls, ok = _screen_api()

        def handler(client, method, url, **kwargs):
            if len(calls) == 1:
                calls.append(kwargs)
                return _response(502, text="Bad Gateway")
            return ok(client, method, url, **kwargs)

        component = TensorustBusinessScreenComponent()
        component.set(names="\n".join(names), api_key="")
        with patch("httpx.Client.request", autospec=True, side_effect=handler):
            frame = component.screen_businesses()
        rows = frame.to_dict(orient="records")
        assert [r["name"] for r in rows] == names
        assert {r["decision"] for r in rows[:25]} == {"clear"}
        assert {r["decision"] for r in rows[25:]} == {"error"}
        assert "Not screened: Tensorust API error (502)" in rows[29]["reasons"]

    def test_empty_and_oversized_input_make_no_request(self) -> None:
        component = TensorustBusinessScreenComponent()
        with patch("httpx.Client.request") as request:
            component.set(names=" \n ")
            assert "at least one" in component.screen_businesses().to_dict(orient="records")[0]["error"]
            component.set(names="\n".join(f"Co {i}" for i in range(201)))
            assert "At most 200" in component.screen_businesses().to_dict(orient="records")[0]["error"]
        request.assert_not_called()
