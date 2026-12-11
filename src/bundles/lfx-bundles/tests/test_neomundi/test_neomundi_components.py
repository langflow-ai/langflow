"""Unit tests for the NeoMundi component: a fake chat model, no real key, no socket."""

from __future__ import annotations

import io
import json
import urllib.request

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from lfx.custom.custom_component.component import Component
from lfx_bundles.neomundi import neomundi_core as core
from lfx_bundles.neomundi.neomundi_measured_model import NeoMundiMeasuredModelComponent

pytestmark = pytest.mark.unit

# Placeholder credential for the mocked API (not a real key).
KEY = "ct_live_secret_value_123"  # pragma: allowlist secret
USAGE = {"input_tokens": 12, "output_tokens": 3, "total_tokens": 15}


class RecordingModel(GenericFakeChatModel):
    """A fake chat model that records what it was sent."""

    received: list = []

    def _generate(self, messages, *args, **kwargs):
        type(self).received.append(messages)
        return super()._generate(messages, *args, **kwargs)


def model(content="Paris.", usage=USAGE, metadata=None):
    RecordingModel.received = []
    message = AIMessage(
        content=content,
        usage_metadata=usage,
        response_metadata=metadata if metadata is not None else {"model_name": "fake-1"},
    )
    return RecordingModel(messages=iter([message]))


def component(**values):
    c = NeoMundiMeasuredModelComponent()
    c.set(**{"llm": model(), "input_value": "Capital of France?", **values})
    return c


@pytest.fixture(autouse=True)
def no_socket(monkeypatch):
    def refuse(*_args, **_kwargs):
        msg = "a socket was opened"
        raise AssertionError(msg)

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", refuse)


class FakeResponse(io.BytesIO):
    def __init__(self, body, headers=None):
        super().__init__(json.dumps(body).encode())
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def api_ok(sent):
    def opener(request, _timeout=None):
        sent.append(request)
        return FakeResponse(
            {
                "request_id": "req-1",
                "governance": {"decision": "ALLOW", "decision_basis": "measured"},
                "measurement": {"status": "complete"},
                "quality": {"stability_score": 0.91},
            },
            {"X-Measurement-Context": "ctx-1"},
        )

    return opener


def test_inputs_do_not_shadow_component_attributes():
    shadowed = [i.name for i in NeoMundiMeasuredModelComponent.inputs if hasattr(Component, i.name)]
    assert not shadowed


def test_two_outputs_declared():
    names = [o.name for o in NeoMundiMeasuredModelComponent.outputs]
    assert names == ["response", "measurement"]


def test_no_key_returns_answer_and_prepared_payload_without_socket():
    c = component()
    assert c.model_response().text == "Paris."
    data = c.measurement_data().data
    assert data["status"] == core.PREPARED
    assert data["submitted"] is False
    raw = data["payload"]["raw_metrics"]
    assert raw["token_count"] == 15
    assert raw["model_name"] == "fake-1"
    assert raw["latency_ms"] >= 0
    assert data["payload"]["llm_prompt"] == "Capital of France?"
    assert data["payload"]["metadata"]["integration"] == "langflow-neomundi"


def test_model_is_called_once_for_both_outputs():
    c = component()
    c.model_response()
    c.measurement_data()
    assert len(RecordingModel.received) == 1


def test_system_message_is_sent_first():
    c = component(system_message="Answer in one word.")
    c.model_response()
    sent = RecordingModel.received[0]
    assert [m.type for m in sent] == ["system", "human"]
    assert sent[0].content == "Answer in one word."


def test_no_provider_usage_is_refused_not_estimated():
    c = component(llm=model(usage=None))
    data = c.measurement_data().data
    assert data["status"] == core.NO_TOKEN_COUNT
    assert data["token_count"] is None
    assert "payload" not in data
    # The answer still flows on.
    assert c.model_response().text == "Paris."


def test_zero_usage_is_refused():
    c = component(llm=model(usage={"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}))
    assert c.measurement_data().data["status"] == core.NO_TOKEN_COUNT


def test_empty_answer_is_not_a_model_call():
    c = component(llm=model(content=""))
    assert c.measurement_data().data["status"] == core.NOT_A_MODEL_CALL


def test_send_off_with_key_sends_nothing():
    c = component(neomundi_api_key=KEY, send_measurement=False)
    data = c.measurement_data().data
    assert data["status"] == core.PREPARED
    assert KEY not in json.dumps(data)


def test_sampled_out_sends_nothing():
    c = component(neomundi_api_key=KEY, sample_rate=0.0, run_id="run-7")
    assert c.measurement_data().data["status"] == core.SAMPLED_OUT


def test_submits_with_key_and_returns_signals(monkeypatch):
    sent = []
    monkeypatch.setattr(core, "_default_opener", api_ok(sent))
    c = component(neomundi_api_key=KEY)
    data = c.measurement_data().data
    assert data["status"] == core.SUBMITTED
    assert data["request_id"] == "req-1"
    assert data["decision"] == "ALLOW"
    assert data["stability_score"] == 0.91
    assert data["measurement_context_id"] == "ctx-1"
    assert len(sent) == 1
    request = sent[0]
    assert request.full_url == "https://api.neomundi.io/v1/govern"
    assert request.get_header("X-api-key") == KEY
    body = json.loads(request.data)
    assert body["raw_metrics"]["token_count"] == 15
    assert body["source_type"] == "llm"
    assert body["mode"] == "OBS"


def test_extra_metadata_is_submitted(monkeypatch):
    sent = []
    monkeypatch.setattr(core, "_default_opener", api_ok(sent))

    class Probe(NeoMundiMeasuredModelComponent):
        extra_metadata = {"role": "devrel-verify", "integration": "spoofed"}

    c = Probe()
    c.set(llm=model(), input_value="hi", neomundi_api_key=KEY)
    c.measurement_data()
    metadata = json.loads(sent[0].data)["metadata"]
    assert metadata["role"] == "devrel-verify"
    assert metadata["integration"] == "langflow-neomundi"


def test_transport_error_is_named_and_key_scrubbed(monkeypatch):
    def failing(_request, _timeout=None):
        msg = f"boom {KEY}"
        raise OSError(msg)

    monkeypatch.setattr(core, "_default_opener", failing)
    c = component(neomundi_api_key=KEY)
    data = c.measurement_data().data
    assert data["status"] == core.TRANSPORT_ERROR
    assert KEY not in json.dumps(data)
    assert c.model_response().text == "Paris."


def test_model_failure_is_raised():
    class Broken(GenericFakeChatModel):
        def _generate(self, *_args, **_kwargs):
            msg = "provider down"
            raise RuntimeError(msg)

    c = component(llm=Broken(messages=iter([])))
    with pytest.raises(RuntimeError, match="provider down"):
        c.model_response()


def test_guard_trips_when_a_socket_opens():
    with pytest.raises(AssertionError, match="socket"):
        urllib.request.urlopen("https://api.neomundi.io")


def test_langflow_engine_runs_the_component():
    """``Component.run()`` is what LangFlow's engine calls: no helper may shadow it."""
    import asyncio

    c = component()
    asyncio.run(c.run())
    assert c.measurement_data().data["status"] == core.PREPARED
    assert len(RecordingModel.received) == 1


def test_component_runs_inside_a_langflow_graph():
    from lfx.components.input_output import ChatOutput
    from lfx.graph import Graph

    c = NeoMundiMeasuredModelComponent(_id="neomundi")
    c.set(llm=model(), input_value="Capital of France?")
    chat = ChatOutput(_id="out")
    chat.set(input_value=c.model_response)
    ran = [r.vertex.id for r in Graph(start=c, end=chat).start() if hasattr(r, "vertex")]
    assert ran == ["neomundi", "out"]
    assert len(RecordingModel.received) == 1


def test_a_new_build_calls_the_model_again():
    c = component()
    assert c.model_response().text == "Paris."
    c._pre_run_setup()
    c.set(llm=model(content="Lyon."), input_value="Second city of France?")
    assert c.model_response().text == "Lyon."
    assert c.measurement_data().data["payload"]["llm_prompt"] == "Second city of France?"


def test_guard_also_trips_on_an_opener():
    with pytest.raises(AssertionError, match="socket"):
        urllib.request.build_opener().open("https://api.neomundi.io")
