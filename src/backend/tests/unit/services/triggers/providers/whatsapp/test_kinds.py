"""The combined trigger and the event-specific trigger kinds the WhatsApp provider declares."""

from dataclasses import replace
from types import SimpleNamespace

import lfx_whatsapp
import pytest
from langflow.services.triggers.providers import registry
from langflow.services.triggers.providers.whatsapp.config import EVENT_FIELDS, LEGACY_FIELDS, normalize_config
from langflow.services.triggers.providers.whatsapp.events import LEGACY_KIND, MESSAGE_KIND, STATUS_KINDS
from langflow.services.triggers.providers.whatsapp.provider import LEGACY, PROVIDER, installed_kinds
from lfx_whatsapp._client import SCOPES

EVENT_KINDS = sorted({MESSAGE_KIND, *STATUS_KINDS})
#: What ``lfx-whatsapp`` 0.1 ships: three actions and the combined trigger.
OLDER_BUNDLE = (
    "WhatsAppOnEventTriggerComponent",
    "WhatsAppReplyComponent",
    "WhatsAppSendTemplateComponent",
    "WhatsAppSendTextComponent",
)


def test_provider_declares_the_combined_trigger_unchanged_then_each_event_kind():
    assert PROVIDER.kinds[0] is LEGACY
    assert LEGACY.kind == LEGACY_KIND == "whatsapp.event"
    assert LEGACY.component == "WhatsAppOnEventTriggerComponent"
    assert LEGACY.display_name == "WhatsApp: On Message or Status"
    assert LEGACY.config_fields == (
        "connection",
        "allowed_senders",
        "receive_messages",
        "receive_statuses",
        "delivery_mode",
    )
    assert LEGACY.config_fields == LEGACY_FIELDS
    assert sorted(spec.kind for spec in PROVIDER.kinds[1:]) == EVENT_KINDS
    for spec in PROVIDER.kinds:
        assert spec.push_mechanism == "whatsapp.webhook"
        assert spec.identity == "service"
        assert spec.required_scopes == SCOPES
    for spec in PROVIDER.kinds[1:]:
        component = getattr(lfx_whatsapp, spec.component)
        assert component.trigger_kind == spec.kind
        assert component.config_fields == spec.config_fields == EVENT_FIELDS


def test_an_older_bundle_declares_only_the_combined_trigger():
    older = SimpleNamespace(**{name: object() for name in OLDER_BUNDLE})
    assert installed_kinds(older) == (LEGACY,)


@pytest.fixture
def discovery(monkeypatch):
    from lfx.extension import bundle_registry

    snapshot = {}
    entries = []
    monkeypatch.setattr(registry, "_cache_key", None)
    monkeypatch.setattr(registry, "_cache_records", ())
    monkeypatch.setattr(registry, "_providers", {})
    monkeypatch.setattr(registry, "_unavailable_providers", frozenset())
    monkeypatch.setattr(bundle_registry, "get_default_registry", lambda: SimpleNamespace(snapshot=lambda: snapshot))
    original = registry.metadata.entry_points
    monkeypatch.setattr(
        registry.metadata,
        "entry_points",
        lambda **kwargs: entries if kwargs.get("group") == registry.ENTRY_POINT_GROUP else original(**kwargs),
    )
    return snapshot, entries


def _older_bundle_record():
    owner = SimpleNamespace(
        provider_id="whatsapp",
        bundle="whatsapp",
        distribution="lfx-whatsapp",
        capability_manifest=SimpleNamespace(
            capabilities=tuple(SimpleNamespace(component_ref=name) for name in OLDER_BUNDLE)
        ),
    )
    return SimpleNamespace(integrations=(owner,), class_names=frozenset(OLDER_BUNDLE))


def _entry(provider):
    return SimpleNamespace(
        name="whatsapp", dist=SimpleNamespace(metadata={"Name": "lfx-whatsapp"}), load=lambda: provider
    )


def test_saved_combined_triggers_keep_working_on_a_server_with_an_older_bundle(discovery):
    """Declaring a kind whose component is missing would make discovery drop the whole provider."""
    snapshot, entries = discovery
    snapshot["whatsapp"] = _older_bundle_record()
    older = SimpleNamespace(**{name: object() for name in OLDER_BUNDLE})
    entries.append(_entry(replace(PROVIDER, kinds=installed_kinds(older))))

    assert registry.get_provider("whatsapp") is not None
    assert registry.component_kind("whatsapp", "WhatsAppOnEventTriggerComponent") == "whatsapp.event"
    assert registry.get_kind(MESSAGE_KIND) is None


def test_declaring_every_kind_against_an_older_bundle_fails_closed(discovery):
    snapshot, entries = discovery
    snapshot["whatsapp"] = _older_bundle_record()
    entries.append(_entry(PROVIDER))

    assert registry.get_provider("whatsapp") is None
    assert registry.is_provider_unavailable("whatsapp")


@pytest.mark.parametrize("kind", EVENT_KINDS)
def test_event_kinds_keep_only_the_connection_allowlist_and_push_delivery(kind):
    config = normalize_config(
        kind,
        {"connection": "whatsapp/business", "allowed_senders": ["", "+1 (555) 123-4567"], "delivery_mode": None},
    )
    assert config == {"connection": "whatsapp/business", "allowed_senders": ["15551234567"], "delivery_mode": "push"}
    assert normalize_config(kind, {"connection": None, "allowed_senders": None, "delivery_mode": "auto"}) == {
        "connection": None,
        "allowed_senders": [],
        "delivery_mode": "push",
    }


@pytest.mark.parametrize("kind", EVENT_KINDS)
@pytest.mark.parametrize(
    "config",
    [
        {"receive_messages": True},
        {"receive_statuses": True},
        {"delivery_mode": "poll"},
        {"connection": "slack/work"},
        {"allowed_senders": ["https://evil.example"]},
        {"allowed_senders": "15551234567"},
        {"allowed_senders": [str(15550000000 + index) for index in range(1001)]},
        {"api_origin": "https://evil.example"},
    ],
)
def test_event_kinds_reject_switches_other_transports_and_bad_numbers(kind, config):
    with pytest.raises(ValueError, match=r".+"):
        normalize_config(kind, {"connection": "whatsapp/business", **config})


@pytest.mark.parametrize("kind", ["whatsapp.message.typing", "whatsapp.status", "slack.message"])
def test_unknown_kinds_are_refused(kind):
    with pytest.raises(ValueError, match="Unsupported WhatsApp trigger configuration"):
        normalize_config(kind, {"connection": "whatsapp/business"})


def test_combined_trigger_settings_normalize_as_before():
    """Recorded from the previous validator, which accepted only the combined kind."""
    config = {
        "connection": "whatsapp/business",
        "allowed_senders": ["15550000002", "", "+1 555 000 0001"],
        "receive_messages": False,
        "receive_statuses": True,
        "delivery_mode": "auto",
    }
    assert normalize_config("whatsapp.event", config) == {
        "connection": "whatsapp/business",
        "allowed_senders": ["15550000001", "15550000002"],
        "receive_messages": False,
        "receive_statuses": True,
        "delivery_mode": "push",
    }
    with pytest.raises(ValueError, match="Select at least one WhatsApp event type"):
        normalize_config("whatsapp.event", {**config, "receive_statuses": False})
