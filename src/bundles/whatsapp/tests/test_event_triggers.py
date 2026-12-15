"""Event-specific WhatsApp triggers: declarations, outputs, and the unchanged combined trigger."""

import json
from pathlib import Path

import pytest
from conftest import DEBUG, PHONES, GraphTransport, component
from lfx.base.triggers.base import TRIGGER_EVENT_FIELD
from lfx.schema.message import Message
from lfx_whatsapp import (
    WhatsAppOnEventTriggerComponent,
    WhatsAppOnMessageDeletedTriggerComponent,
    WhatsAppOnMessageDeliveredTriggerComponent,
    WhatsAppOnMessageFailedTriggerComponent,
    WhatsAppOnMessageReadTriggerComponent,
    WhatsAppOnMessageReceivedTriggerComponent,
    WhatsAppOnMessageSentTriggerComponent,
    WhatsAppReplyComponent,
)
from lfx_whatsapp._triggers import OTHER_EVENT_STATUS

MANIFEST = Path(__file__).parents[1] / "src/lfx_whatsapp/components/whatsapp/capabilities.v1.json"

STATUS_TRIGGERS = {
    "sent": WhatsAppOnMessageSentTriggerComponent,
    "delivered": WhatsAppOnMessageDeliveredTriggerComponent,
    "read": WhatsAppOnMessageReadTriggerComponent,
    "failed": WhatsAppOnMessageFailedTriggerComponent,
    "deleted": WhatsAppOnMessageDeletedTriggerComponent,
}
EVENT_TRIGGERS = {"received": WhatsAppOnMessageReceivedTriggerComponent, **STATUS_TRIGGERS}


def _message():
    return {
        "provider": "whatsapp",
        "event": "message",
        "waba_id": "222",
        "phone_id": "333",
        "message_id": "wamid.inbound",
        "sender": "15551234567",
        "timestamp": "1792700000",
        "session_key": "whatsapp:222:333:15551234567",
        "text": "Hello",
    }


def _status(status, **extra):
    return {
        "provider": "whatsapp",
        "event": "status",
        "waba_id": "222",
        "phone_id": "333",
        "message_id": "wamid.outbound",
        "sender": "15551234567",
        "timestamp": "1792700001",
        "session_key": "whatsapp:222:333:15551234567",
        "status": status,
        **extra,
    }


def fired(cls, data, kind=None):
    """A trigger carrying the event the dispatcher attaches to a run."""
    event = {"kind": kind or cls.trigger_kind, "event_id": "event-1", "payload": {"data": data}}
    return component(cls, **{TRIGGER_EVENT_FIELD: json.dumps(event)})


@pytest.mark.parametrize(("event", "cls"), EVENT_TRIGGERS.items())
def test_each_trigger_declares_its_own_kind_with_only_shared_settings(event, cls):
    definition = component(cls).trigger_definition()
    assert definition.kind == f"whatsapp.message.{event}"
    assert definition.provider == "whatsapp"
    assert definition.needs_connection is True
    assert definition.name == cls.display_name
    assert definition.config == {"connection": "whatsapp/business", "allowed_senders": [], "delivery_mode": "push"}
    assert cls.display_name == f"WhatsApp: On Message {event.title()}"
    assert cls.icon == "WhatsApp"


@pytest.mark.parametrize(("event", "cls"), EVENT_TRIGGERS.items())
def test_allowlist_keeps_its_saved_name_and_labels_the_customer_number(event, cls):
    inputs = {item.name: item for item in cls.inputs}
    assert list(inputs) == [TRIGGER_EVENT_FIELD, "connection", "allowed_senders", "delivery_mode"]
    expected = "Allowed Sender Numbers" if event == "received" else "Allowed Recipient Numbers"
    assert inputs["allowed_senders"].display_name == expected
    assert inputs["delivery_mode"].show is False
    assert inputs["connection"].capabilities == [f"whatsapp.trigger.message.{event}.webhook"]


@pytest.mark.parametrize(
    ("cls", "outputs"),
    [
        (WhatsAppOnMessageReceivedTriggerComponent, [("trigger_event", "Event"), ("message", "Message")]),
        (WhatsAppOnMessageSentTriggerComponent, [("trigger_event", "Event"), ("delivery_status", "Status")]),
        (WhatsAppOnMessageDeliveredTriggerComponent, [("trigger_event", "Event"), ("delivery_status", "Status")]),
        (WhatsAppOnMessageReadTriggerComponent, [("trigger_event", "Event"), ("delivery_status", "Status")]),
        (WhatsAppOnMessageDeletedTriggerComponent, [("trigger_event", "Event"), ("delivery_status", "Status")]),
        (
            WhatsAppOnMessageFailedTriggerComponent,
            [("trigger_event", "Event"), ("failure", "Failure"), ("error_text", "Error Text")],
        ),
    ],
)
def test_outputs_fit_the_event(cls, outputs):
    assert [(output.name, output.display_name) for output in cls.outputs] == outputs


@pytest.mark.parametrize("cls", EVENT_TRIGGERS.values())
def test_manual_run_without_an_event_yields_empty_outputs(cls):
    trigger = component(cls)
    assert trigger.build_event().data == {}
    assert trigger.status == "No trigger event: this run was not started by a trigger."
    for output in cls.outputs[1:]:
        value = getattr(trigger, output.method)()
        if isinstance(value, Message):
            assert (value.text, value.session_id) == ("", "")
        else:
            assert value.data == {}


def test_received_message_keeps_text_and_conversation_session():
    trigger = fired(WhatsAppOnMessageReceivedTriggerComponent, _message())
    assert trigger.build_event().data["payload"]["data"]["message_id"] == "wamid.inbound"
    assert trigger.status == "Message received"
    message = trigger.build_message()
    assert message.text == "Hello"
    assert message.session_id == "whatsapp:222:333:15551234567"
    # The same text-only message ``Message(text=...)`` builds, with no content blocks.
    expected = Message(text="Hello", session_id="whatsapp:222:333:15551234567")
    assert message.content_blocks == expected.content_blocks == []
    assert {**message.data, "timestamp": None} == {**expected.data, "timestamp": None}


@pytest.mark.parametrize(("status", "cls"), [(s, c) for s, c in STATUS_TRIGGERS.items() if s != "failed"])
def test_status_output_names_the_message_recipient_status_and_time(status, cls):
    trigger = fired(cls, _status(status))
    assert trigger.build_status().data == {
        "message_id": "wamid.outbound",
        "recipient": "15551234567",
        "status": status,
        "timestamp": "1792700001",
    }
    assert trigger.status == f"Status {status}"


@pytest.mark.parametrize(("status", "cls"), STATUS_TRIGGERS.items())
def test_status_triggers_a_flow_can_start_again_warn_against_sending(status, cls):
    """A message the flow sends reports its own sent, delivered, read, or failed status. A deleted status it cannot."""
    loops = "runs the flow again" in cls.description and "Allowed Recipient Numbers accepts" in cls.description
    assert loops is (status != "deleted")


@pytest.mark.parametrize(
    ("cls", "data"),
    [
        (WhatsAppOnMessageReadTriggerComponent, _status("delivered")),
        (WhatsAppOnMessageReadTriggerComponent, _message()),
        (WhatsAppOnMessageReadTriggerComponent, {**_status("read"), "provider": "slack"}),
        (WhatsAppOnMessageFailedTriggerComponent, _status("delivered")),
        (WhatsAppOnMessageReceivedTriggerComponent, _status("read")),
    ],
)
def test_outputs_read_only_the_triggers_own_event(cls, data):
    """A rehearsal with another event type cannot pass that event off as this one.

    Event still hands the pasted event on, and the node status says it is not this trigger's type.
    """
    trigger = fired(cls, data)
    assert trigger.build_event().data["payload"]["data"] == data
    for output in cls.outputs[1:]:
        value = getattr(trigger, output.method)()
        if isinstance(value, Message):
            assert (value.text, value.session_id) == ("", "")
        else:
            assert value.data == {}
        assert trigger.status == OTHER_EVENT_STATUS


@pytest.mark.parametrize("code", [131026, None])
def test_failure_output_carries_safe_guidance_and_the_numeric_code(code):
    guidance = "WhatsApp could not deliver this message. Check recipient and account eligibility."
    extra = {"delivery_error": guidance, **({"delivery_error_code": code} if code is not None else {})}
    trigger = fired(WhatsAppOnMessageFailedTriggerComponent, _status("failed", **extra))
    expected = {"message_id": "wamid.outbound", "recipient": "15551234567", "delivery_error": guidance}
    if code is not None:
        expected["delivery_error_code"] = code
    assert trigger.build_failure().data == expected
    error = trigger.build_error_text()
    assert error.text == guidance
    assert error.session_id == "whatsapp:222:333:15551234567"
    assert trigger.status == "Status failed"


@pytest.mark.usefixtures("resolver")
async def test_reply_answers_the_message_a_received_trigger_hands_on(monkeypatch):
    transport = GraphTransport([DEBUG, PHONES, {"messages": [{"id": "wamid.reply"}]}]).install(monkeypatch)
    trigger = fired(WhatsAppOnMessageReceivedTriggerComponent, _message())
    await component(WhatsAppReplyComponent, event=trigger.build_event(), text="Thanks").build_message()
    body = json.loads(transport.requests[-1].content)
    assert body["context"] == {"message_id": "wamid.inbound"}
    assert body["to"] == "15551234567"


def _shared_fields(capability):
    return {key: value for key, value in capability.items() if key not in {"id", "display_name", "component_ref"}}


def test_capabilities_group_every_trigger_under_the_combined_triggers_policy_key():
    manifest = json.loads(MANIFEST.read_text())
    capabilities = {item["id"]: item for item in manifest["capabilities"]}
    legacy = capabilities["whatsapp.trigger.event.webhook"]
    for event, cls in EVENT_TRIGGERS.items():
        capability = capabilities[f"whatsapp.trigger.message.{event}.webhook"]
        assert cls.capability_ids == (capability["id"],)
        assert capability["component_ref"] == cls.__name__
        assert capability["policy_keys"] == legacy["policy_keys"]
        assert capability["risk"] == "read"
        assert _shared_fields(capability) == _shared_fields(legacy)


def test_combined_trigger_keeps_its_identity_settings_and_outputs():
    """Saved flows match this class by name, and its kind and settings are stored on their triggers."""
    cls = WhatsAppOnEventTriggerComponent
    assert cls.__name__ == "WhatsAppOnEventTriggerComponent"
    assert cls.name == "WhatsAppOnEventTrigger"
    assert cls.display_name == "WhatsApp: On Message or Status"
    assert cls.trigger_kind == "whatsapp.event"
    assert cls.capability_ids == ("whatsapp.trigger.event.webhook",)
    assert cls.config_fields == (
        "connection",
        "allowed_senders",
        "receive_messages",
        "receive_statuses",
        "delivery_mode",
    )
    assert [item.name for item in cls.inputs] == [
        TRIGGER_EVENT_FIELD,
        "connection",
        "allowed_senders",
        "receive_messages",
        "receive_statuses",
        "delivery_mode",
    ]
    assert [(output.name, output.method) for output in cls.outputs] == [
        ("trigger_event", "build_event"),
        ("message", "build_message"),
    ]
    assert "owns" not in cls.description
    assert component(cls).trigger_definition().config == {
        "connection": "whatsapp/business",
        "allowed_senders": [],
        "receive_messages": True,
        "receive_statuses": False,
        "delivery_mode": "push",
    }
