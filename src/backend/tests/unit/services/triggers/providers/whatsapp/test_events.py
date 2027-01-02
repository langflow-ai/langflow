"""Raw signature, pure challenge, filtering, per-kind routing and canonical retry identity."""

import copy
import hashlib
import hmac
import json

import pytest
from langflow.services.triggers.ingress.verifiers import IngressRejected, IngressRequest, IngressSecrets, state_digest
from langflow.services.triggers.providers.whatsapp.config import normalize_config
from langflow.services.triggers.providers.whatsapp.events import (
    MAX_ITEMS,
    STATUS_KINDS,
    parse_batch,
    read_challenge,
    route,
    verify,
    verify_challenge,
)
from langflow.services.triggers.source_items import validate_source_items

SECRET = "a" * 32
CONFIG = {"connection": "whatsapp/business", "receive_messages": True, "receive_statuses": True, "allowed_senders": []}
MESSAGE = {
    "id": "wamid.inbound",
    "from": "15551234567",
    "timestamp": "1792700000",
    "type": "text",
    "text": {"body": "Hello"},
}
STATUS = {"id": "wamid.outbound", "recipient_id": "15551234567", "timestamp": "1792700001", "status": "delivered"}


def payload(messages=None, statuses=None):
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "222",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {"phone_number_id": "333"},
                            "messages": [MESSAGE] if messages is None else messages,
                            "statuses": [] if statuses is None else statuses,
                        },
                    }
                ],
            }
        ],
    }


def secrets(config=None):
    return IngressSecrets(
        signing_secret=SECRET,
        resource_id="222",
        channel_id="333",
        target_kind="whatsapp.event",
        target_config=config or CONFIG,
        verification_token_digest=state_digest("synthetic-challenge-token"),
    )


def request(body=None, **kwargs):
    encoded = json.dumps(payload() if body is None else body).encode()
    return IngressRequest(
        provider="whatsapp",
        body=encoded,
        headers={
            "X-Hub-Signature-256": "sha256=" + hmac.new(SECRET.encode(), encoded, hashlib.sha256).hexdigest(),
            **kwargs,
        },
        query={},
    )


def test_signed_batch_yields_messages_and_statuses_with_stable_session():
    result = verify(request(payload(statuses=[STATUS])), secrets(), tolerance_s=0)
    validate_source_items(result.source_items, provider="whatsapp")
    assert len(result.source_items) == 2
    assert result.response_status == 200
    assert result.source_items[0]["data"]["text"] == "Hello"
    assert (
        result.source_items[0]["session_key"] == result.source_items[1]["session_key"] == "whatsapp:222:333:15551234567"
    )
    assert result.source_items[1]["version"] == "delivered:1792700001"
    assert (
        verify(request(payload(statuses=[STATUS]), **{"x-request-id": "forged"}), secrets(), tolerance_s=0).source_items
        == result.source_items
    )


@pytest.mark.parametrize("signature", [None, "sha256=bad", "sha256=" + "0" * 64, "é"])
def test_forged_or_missing_signature_fails_closed(signature):
    value = request()
    changed = IngressRequest(
        provider="whatsapp", body=value.body, headers={"x-hub-signature-256": signature} if signature else {}, query={}
    )
    with pytest.raises(IngressRejected):
        verify(changed, secrets(), tolerance_s=0)


def test_retry_reordered_batch_has_same_per_item_identity():
    first = verify(request(payload(statuses=[STATUS])), secrets(), tolerance_s=0)
    second = verify(request(payload(messages=[], statuses=[STATUS])), secrets(), tolerance_s=0)
    assert first.source_items[1] == second.source_items[0]


@pytest.mark.parametrize("field", ["id", "timestamp"])
def test_malformed_later_item_rejects_entire_batch(field):
    bad = {**MESSAGE, "id": "wamid.second", field: []}
    with pytest.raises(IngressRejected):
        verify(request(payload(messages=[MESSAGE, bad])), secrets(), tolerance_s=0)


@pytest.mark.parametrize(
    "text",
    [{"body": "x" * 5000}, {"body": 1}, "Hello", None],
    ids=["too-long", "not-a-string", "not-an-object", "missing"],
)
@pytest.mark.parametrize("receive_messages", [False, True], ids=["statuses-only", "both"])
def test_malformed_text_is_skipped_without_refusing_the_rest_of_the_batch(text, receive_messages):
    """A statuses-only combined trigger skipped such a row before receivers were shared, and still does.

    A trigger that takes messages used to refuse the batch instead. Under a
    shared receiver that refusal would drop every member's statuses, so the
    row is skipped for every trigger.
    """
    message = {key: value for key, value in MESSAGE.items() if key != "text"}
    if text is not None:
        message["text"] = text
    body = request(payload(messages=[message], statuses=[STATUS]))
    result = verify(body, secrets({**CONFIG, "receive_messages": receive_messages}), tolerance_s=0)
    assert [item["version"] for item in result.source_items] == ["delivered:1792700001"]
    assert result.response_status == 200
    batch = parse_batch(body, app_secret=SECRET, waba_id="222", phone_id="333")
    assert [item.status for item in batch] == ["delivered"]


def test_oversized_batch_rejects_without_partial_delivery():
    with pytest.raises(IngressRejected):
        verify(request(payload(messages=[MESSAGE] * (MAX_ITEMS + 1))), secrets(), tolerance_s=0)


@pytest.mark.parametrize("scope", ["waba", "phone", "unsupported-type"])
def test_unrelated_or_unsupported_events_acknowledge_without_flow_events(scope):
    body = copy.deepcopy(payload())
    config = dict(CONFIG)
    if scope == "waba":
        body["entry"][0]["id"] = "999"
    elif scope == "phone":
        body["entry"][0]["changes"][0]["value"]["metadata"]["phone_number_id"] = "999"
    else:
        body["entry"][0]["changes"][0]["value"]["messages"][0]["type"] = "image"
    result = verify(request(body), secrets(config), tolerance_s=0)
    assert result.source_items == ()
    assert result.response_status == 200


def test_sender_filter_retains_safe_identity_and_reason_without_message_text():
    result = verify(request(), secrets({**CONFIG, "allowed_senders": ["15550000000"]}), tolerance_s=0)
    validate_source_items(result.source_items, provider="whatsapp")
    (item,) = result.source_items
    assert item["skip_reason"] == "sender_not_allowed"
    assert item["data"]["sender"] == MESSAGE["from"]
    assert item["data"]["event"] == "message"
    assert "text" not in item["data"]


@pytest.mark.parametrize("senders", [[], [""], [" ", "\t"]])
def test_cleared_sender_filter_accepts_inbound_messages(senders):
    config = normalize_config("whatsapp.event", {**CONFIG, "allowed_senders": senders})
    assert config["allowed_senders"] == []
    (item,) = verify(request(), secrets(config), tolerance_s=0).source_items
    assert "skip_reason" not in item
    assert item["data"]["text"] == MESSAGE["text"]["body"]


def test_blank_sender_entries_preserve_the_remaining_allowlist():
    config = normalize_config("whatsapp.event", {**CONFIG, "allowed_senders": ["", "15550000000", " ", "15550000000"]})
    assert config["allowed_senders"] == ["15550000000"]
    (item,) = verify(request(), secrets(config), tolerance_s=0).source_items
    assert item["skip_reason"] == "sender_not_allowed"


@pytest.mark.parametrize("sender", [None, False, 0, 15551234567, {}, [], "invalid", "1555+1234567"])
def test_blank_sender_entries_do_not_hide_invalid_senders(sender):
    with pytest.raises(ValueError, match="recipient phone number"):
        normalize_config("whatsapp.event", {**CONFIG, "allowed_senders": ["", sender]})


@pytest.mark.parametrize("code", [131026, 131047, 130429, 131048, 131049, 999999, None])
def test_failed_delivery_has_safe_reason_without_raw_provider_errors(code):
    secret_detail = "Do not retain " + SECRET  # pragma: allowlist secret
    status = {
        **STATUS,
        "status": "failed",
        "errors": [{"code": code, "title": secret_detail, "error_data": {"details": secret_detail}}],
    }
    result = verify(request(payload(messages=[], statuses=[status])), secrets(), tolerance_s=0)
    (item,) = result.source_items
    assert item["data"]["status"] == "failed"
    assert item["data"]["delivery_error"]
    assert item["data"].get("delivery_error_code") == code
    assert secret_detail not in json.dumps(item)
    assert "errors" not in item["data"]
    if code == 131026:
        assert "recipient uses WhatsApp" in item["data"]["delivery_error"]


def test_missing_status_option_defaults_to_message_events_only():
    config = {"connection": CONFIG["connection"]}
    assert normalize_config("whatsapp.event", config)["receive_statuses"] is False
    result = verify(request(payload(messages=[], statuses=[STATUS])), secrets(config), tolerance_s=0)
    assert result.source_items == ()


def test_secrets_and_unknown_raw_fields_never_enter_canonical_payload():
    token = "EAA" + "x" * 30
    message = {**MESSAGE, "text": {"body": "Do not expose " + SECRET + " or " + token}, "private_token": token}
    result = verify(request(payload(messages=[message])), secrets(), tolerance_s=0)
    encoded = json.dumps(result.source_items)
    assert SECRET not in encoded
    assert token not in encoded
    assert "private_token" not in encoded


def test_pure_challenge_echoes_only_the_numeric_challenge():
    value = IngressRequest(
        provider="whatsapp",
        method="GET",
        body=b"",
        headers={},
        query={"hub.mode": "subscribe", "hub.verify_token": "synthetic-challenge-token", "hub.challenge": "12345"},
    )
    assert read_challenge(value) == ("synthetic-challenge-token", "12345")
    assert verify_challenge(value, state_digest("synthetic-challenge-token")) == "12345"
    with pytest.raises(IngressRejected):
        verify_challenge(value, None)


@pytest.mark.parametrize(
    "change",
    [{"hub.mode": "other"}, {"hub.verify_token": "wrong"}, {"hub.challenge": "<script>"}, {"hub.challenge": "1" * 129}],
)
def test_challenge_requires_proof_and_bounded_numeric_echo(change):
    query = {
        "hub.mode": "subscribe",
        "hub.verify_token": "synthetic-challenge-token",
        "hub.challenge": "12345",
        **change,
    }
    with pytest.raises(IngressRejected):
        verify_challenge(
            IngressRequest(provider="whatsapp", method="GET", body=b"", headers={}, query=query),
            state_digest("synthetic-challenge-token"),
        )


@pytest.mark.parametrize(
    "config",
    [
        {"receive_messages": False, "receive_statuses": False},
        {"delivery_mode": "poll"},
        {"allowed_senders": ["https://evil.example"]},
        {"api_origin": "https://evil.example"},
        {"connection": "slack/work"},
    ],
)
def test_config_rejects_unsupported_transport_targets_and_cross_provider(config):
    with pytest.raises(ValueError, match=r".+"):
        normalize_config("whatsapp.event", {**CONFIG, **config})


def mixed_batch():
    statuses = [
        {
            **STATUS,
            "id": f"wamid.{status}",
            "status": status,
            **({"errors": [{"code": 131026}]} if status == "failed" else {}),
        }
        for status in ("sent", "delivered", "read", "failed", "deleted")
    ]
    return parse_batch(request(payload(statuses=statuses)), app_secret=SECRET, waba_id="222", phone_id="333")


def routed(kind, config, batch):
    return [item for item in (route(kind, config, entry) for entry in batch) if item is not None]


def test_batch_is_parsed_once_without_any_trigger_settings():
    batch = mixed_batch()
    assert [(item.event, item.status) for item in batch] == [
        ("message", None),
        ("status", "sent"),
        ("status", "delivered"),
        ("status", "read"),
        ("status", "failed"),
        ("status", "deleted"),
    ]
    assert batch[0].data["text"] == "Hello"
    assert batch[4].data["delivery_error_code"] == 131026


INBOUND = ("wamid.inbound", "message", None, True)
OTHER = ("wamid.other", "message", None, True)
DELIVERED = ("wamid.outbound", "delivered:1792700001", None, False)
FAILED = ("wamid.failed", "failed:1792700001", None, False)
FILTERED = "sender_not_allowed"


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        (CONFIG, [INBOUND, OTHER, DELIVERED, FAILED]),
        ({**CONFIG, "receive_statuses": False}, [INBOUND, OTHER]),
        ({**CONFIG, "receive_messages": False}, [DELIVERED, FAILED]),
        (
            {**CONFIG, "allowed_senders": ["15550000000"]},
            [
                (*INBOUND[:2], FILTERED, False),
                OTHER,
                (*DELIVERED[:2], FILTERED, False),
                (*FAILED[:2], FILTERED, False),
            ],
        ),
        ({"connection": CONFIG["connection"]}, [INBOUND, OTHER]),
    ],
    ids=["both", "messages", "statuses", "allow-list", "defaults"],
)
def test_combined_trigger_keeps_the_items_it_received_before_receivers_were_shared(config, expected):
    """Recorded from the single-trigger verifier this routing replaced, on one mixed batch."""
    body = request(
        payload(
            messages=[
                MESSAGE,
                {**MESSAGE, "id": "wamid.image", "type": "image"},
                {**MESSAGE, "id": "wamid.other", "from": "15550000000"},
            ],
            statuses=[
                STATUS,
                {**STATUS, "id": "wamid.failed", "status": "failed", "errors": [{"code": 131047}]},
                {**STATUS, "id": "wamid.unknown", "status": "unknown"},
            ],
        )
    )
    batch = parse_batch(body, app_secret=SECRET, waba_id="222", phone_id="333")
    items = routed("whatsapp.event", config, batch)
    validate_source_items(items, provider="whatsapp")
    assert [
        (item["id"], item["version"], item.get("skip_reason"), "text" in item["data"]) for item in items
    ] == expected
    assert tuple(items) == verify(body, secrets(config), tolerance_s=0).source_items


def test_received_trigger_takes_only_inbound_messages():
    (item,) = routed("whatsapp.message.received", {"connection": CONFIG["connection"]}, mixed_batch())
    assert item["data"]["event"] == "message"
    assert item["data"]["text"] == "Hello"
    assert item["version"] == "message"


@pytest.mark.parametrize(("kind", "status"), sorted(STATUS_KINDS.items()))
def test_status_triggers_take_only_their_delivery_status(kind, status):
    (item,) = routed(kind, {"connection": CONFIG["connection"]}, mixed_batch())
    validate_source_items([item], provider="whatsapp")
    assert item["data"]["status"] == status
    assert item["version"] == f"{status}:{STATUS['timestamp']}"
    assert item["session_key"] == "whatsapp:222:333:15551234567"
    if status == "failed":
        assert item["data"]["delivery_error_code"] == 131026


@pytest.mark.parametrize("kind", ["whatsapp.event", "whatsapp.message.received", *STATUS_KINDS])
def test_every_kind_applies_the_allow_list_to_the_customer_number(kind):
    config = {**CONFIG, "allowed_senders": ["15550000000"]}
    items = routed(kind, config, mixed_batch())
    assert items
    assert all(item["skip_reason"] == "sender_not_allowed" for item in items)
    assert all("text" not in item["data"] for item in items)
    assert not any(
        "skip_reason" in item for item in routed(kind, {**config, "allowed_senders": ["15551234567"]}, mixed_batch())
    )


def test_unknown_kind_routes_nothing():
    assert routed("whatsapp.message.typing", CONFIG, mixed_batch()) == []


def test_routing_does_not_share_payloads_between_triggers():
    batch = mixed_batch()
    filtered = routed("whatsapp.message.received", {"allowed_senders": ["15550000000"]}, batch)
    kept = routed("whatsapp.message.received", {}, batch)
    assert "text" not in filtered[0]["data"]
    assert kept[0]["data"]["text"] == "Hello"
    assert batch[0].data["text"] == "Hello"


def test_parse_batch_keeps_the_batch_limits():
    with pytest.raises(IngressRejected):
        parse_batch(
            request(payload(messages=[MESSAGE] * (MAX_ITEMS + 1))), app_secret=SECRET, waba_id="222", phone_id="333"
        )
    with pytest.raises(IngressRejected):
        parse_batch(request(), app_secret=None, waba_id="222", phone_id="333")
    assert parse_batch(request(), app_secret=SECRET, waba_id=None, phone_id="333") == ()
