import json

import pytest
from lfx.components.input_output import WebhookComponent
from lfx.components.processing.parser import ParserComponent
from lfx.components.triggers import InboundWebhookTriggerComponent
from lfx.graph import Graph


@pytest.mark.parametrize("body", [{}, {"order": 42}, {"payload": {"delivery": {"nested": True}}}])
def test_signing_keeps_the_json_output(body):
    event = {"event_id": "e1", "payload": {"provider": "webhook", "delivery": body}}
    plain = WebhookComponent(data=json.dumps(body))
    signed = WebhookComponent(signed_requests=True, event_payload=json.dumps(event))

    assert plain.build_data().data == signed.build_data().data == body
    assert signed.outputs[0].name == "output_data"
    # A saved Inbound Webhook still supplies the full event to existing connections.
    legacy = InboundWebhookTriggerComponent(event_payload=json.dumps(event))
    assert legacy.outputs[0].name == "trigger_event"
    assert legacy.build_event().data == event


@pytest.mark.asyncio
@pytest.mark.parametrize("signed", [False, True])
async def test_same_parser_template_reads_both_modes(signed):
    values = {"event_payload": '{"payload":{"delivery":{"order":42}}}'} if signed else {"data": '{"order":42}'}
    webhook = WebhookComponent(signed_requests=signed, **values)
    parser = ParserComponent(_id="parser", pattern="Order {order}").set(input_data=webhook.build_data)
    graph = Graph(start=webhook, end=parser)
    results = [result async for result in graph.async_start()]
    assert results
    assert graph.get_vertex("parser").built_object["parsed_text"].text == "Order 42"


@pytest.mark.parametrize("event", ["{", "null", '{"payload":[]}', '{"payload":{"delivery":"invalid"}}'])
def test_unreadable_event_does_not_fall_back_to_unsigned_input(event):
    webhook = WebhookComponent(signed_requests=True, event_payload=event, data='{"stale":1}')
    assert webhook.build_data().data == {}
    assert webhook.status == "No signed webhook delivery."


def test_only_the_selected_mode_supplies_the_body():
    assert WebhookComponent(signed_requests=True, data='{"stale": 1}').build_data().data == {}
    assert WebhookComponent(event_payload='{"payload": {"delivery": {"stale": 1}}}').build_data().data == {}
    assert WebhookComponent(data="plain text").build_data().data == {"payload": "plain text"}


def test_toggle_only_shows_fields_for_the_selected_url():
    component = WebhookComponent()
    config = {field.name: field.model_dump() for field in component.inputs}
    for signed in (False, True, False):
        component.update_build_config(config, signed, "signed_requests")
        assert config["signed_requests"]["show"]
        assert config["endpoint"]["show"] == config["curl"]["show"] == config["data"]["show"] == (not signed)
        assert config["payload_schema"]["show"] == config["share_session"]["show"] == signed
        assert not config["event_payload"]["show"]
        assert "signing_secret" not in config


@pytest.mark.asyncio
@pytest.mark.parametrize("signed", [None, True])
async def test_component_update_restores_the_saved_mode(signed):
    component = WebhookComponent()
    current = component.to_frontend_node()["data"]["node"]
    new = WebhookComponent().to_frontend_node()["data"]["node"]
    if signed is None:
        del current["template"]["signed_requests"]
    else:
        current["template"]["signed_requests"]["value"] = signed
    updated = await component.update_frontend_node(new, current)
    assert updated["template"]["signed_requests"]["value"] is bool(signed)
    assert updated["template"]["endpoint"]["show"] is not bool(signed)
    assert updated["template"]["payload_schema"]["show"] is bool(signed)
