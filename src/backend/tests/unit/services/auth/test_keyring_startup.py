"""Every startup path validates the keyring before it goes on: the API and the trigger listener alike."""

from unittest.mock import AsyncMock, Mock

import pytest
from langflow.services import utils
from langflow.services.auth import keyring
from langflow.services.auth.keyring import KeyringError
from langflow.services.triggers.listeners import providers, runtime


@pytest.fixture
def refusing_keyring(monkeypatch):
    """A keyring check that refuses, recording the settings service it was given."""
    checked = []

    def refuse(settings_service):
        checked.append(settings_service)
        msg = "LANGFLOW_SECRET_KEY_FALLBACKS entry (fallback 1) is not a usable key."
        raise KeyringError(msg)

    monkeypatch.setattr(keyring, "check_and_log", refuse)
    return checked


async def test_initialize_services_refuses_a_bad_fallback(monkeypatch, refusing_keyring):
    register = Mock()
    adapters = Mock()
    monkeypatch.setattr(utils, "register_all_service_factories", register)
    monkeypatch.setattr(utils, "register_builtin_adapters", adapters)

    with pytest.raises(KeyringError, match="fallback 1"):
        await utils.initialize_services()

    register.assert_called_once_with()
    assert refusing_keyring == [utils.get_settings_service()]
    adapters.assert_not_called()


async def test_listener_boot_refuses_a_bad_fallback(monkeypatch, refusing_keyring):
    order = []
    monkeypatch.setattr(utils, "initialize_settings_service", lambda: order.append("settings"))
    monkeypatch.setattr(utils, "register_all_service_factories", lambda: order.append("factories"))
    trigger_providers = Mock()
    monkeypatch.setattr(providers, "load_installed_trigger_providers", trigger_providers)
    adapters = Mock()
    monkeypatch.setattr(runtime, "register_builtin_adapters", adapters)
    verify_schema = AsyncMock()
    monkeypatch.setattr(runtime, "verify_schema", verify_schema)

    with pytest.raises(KeyringError, match="fallback 1"):
        await runtime.boot_services()

    assert order == ["settings", "factories"]
    assert refusing_keyring == [utils.get_settings_service()]
    trigger_providers.assert_not_called()
    adapters.assert_not_called()
    verify_schema.assert_not_awaited()
