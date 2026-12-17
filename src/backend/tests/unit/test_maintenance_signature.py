"""Maintenance-task signatures verify under the active key and any fallback key."""

from types import SimpleNamespace
from uuid import uuid4

from langflow.services.secrets import formats
from langflow.services.task import maintenance
from pydantic import SecretStr

_TASK_ID = "task-id"
_TASK_NAME = "task.name"


def _settings(active: str, fallbacks: str = "", mode: str = "derived", **extra):
    return SimpleNamespace(
        auth_settings=SimpleNamespace(
            SECRET_KEY=SecretStr(active), SECRET_KEY_FALLBACKS=SecretStr(fallbacks), SECRET_KEY_MODE=mode, **extra
        )
    )


def _derived(key: str) -> bytes:
    return formats.derive_key(key, formats.PURPOSE_MAINTENANCE_SIGNING)


def _envelope(caller: str, key: str) -> dict:
    return {
        maintenance.MAINTENANCE_HEADER: {
            "caller": caller,
            "signature": maintenance._signature(caller, _TASK_ID, _TASK_NAME, key),
        }
    }


def test_maintenance_signature_from_fallback_key_verifies(monkeypatch):
    old_key, new_key = "o" * 40, "n" * 40
    caller = uuid4()
    headers = _envelope(str(caller), old_key)

    monkeypatch.setattr(maintenance, "get_settings_service", lambda: _settings(new_key, old_key))

    assert maintenance.verified_task_caller(headers, _TASK_ID, _TASK_NAME) == caller


def test_maintenance_signature_from_unknown_key_rejected(monkeypatch):
    headers = _envelope(str(uuid4()), "x" * 40)

    monkeypatch.setattr(maintenance, "get_settings_service", lambda: _settings("n" * 40, "o" * 40))

    assert maintenance.verified_task_caller(headers, _TASK_ID, _TASK_NAME) is None


def test_maintenance_task_headers_sign_with_the_active_key_only(monkeypatch):
    """A fallback key never signs: the header verifies where only the new key is configured, not the old."""
    old_key, new_key = "o" * 40, "n" * 40
    caller = uuid4()
    monkeypatch.setattr(maintenance, "admitted_maintenance_caller", lambda: caller)
    monkeypatch.setattr(maintenance, "get_settings_service", lambda: _settings(new_key, old_key))

    headers = maintenance.maintenance_task_headers(_TASK_ID, _TASK_NAME)

    monkeypatch.setattr(maintenance, "get_settings_service", lambda: _settings(new_key))
    assert maintenance.verified_task_caller(headers, _TASK_ID, _TASK_NAME) == caller
    monkeypatch.setattr(maintenance, "get_settings_service", lambda: _settings(old_key))
    assert maintenance.verified_task_caller(headers, _TASK_ID, _TASK_NAME) is None


def test_derived_mode_signs_with_the_derived_key(monkeypatch):
    key = "k" * 40
    caller = uuid4()
    monkeypatch.setattr(maintenance, "admitted_maintenance_caller", lambda: caller)
    monkeypatch.setattr(maintenance, "get_settings_service", lambda: _settings(key, mode="derived"))

    envelope = maintenance.maintenance_task_headers(_TASK_ID, _TASK_NAME)[maintenance.MAINTENANCE_HEADER]

    assert envelope["signature"] == maintenance._signature(str(caller), _TASK_ID, _TASK_NAME, _derived(key))
    assert envelope["signature"] != maintenance._signature(str(caller), _TASK_ID, _TASK_NAME, key)


def test_legacy_mode_signs_with_the_secret_key(monkeypatch):
    key = "k" * 40
    caller = uuid4()
    monkeypatch.setattr(maintenance, "admitted_maintenance_caller", lambda: caller)
    monkeypatch.setattr(maintenance, "get_settings_service", lambda: _settings(key, mode="legacy"))

    envelope = maintenance.maintenance_task_headers(_TASK_ID, _TASK_NAME)[maintenance.MAINTENANCE_HEADER]

    assert envelope["signature"] == maintenance._signature(str(caller), _TASK_ID, _TASK_NAME, key)
    assert envelope["signature"] != maintenance._signature(str(caller), _TASK_ID, _TASK_NAME, _derived(key))


def test_each_mode_verifies_the_other(monkeypatch):
    key = "k" * 40
    caller = uuid4()
    monkeypatch.setattr(maintenance, "admitted_maintenance_caller", lambda: caller)
    for signing_mode, verifying_mode in (("derived", "legacy"), ("legacy", "derived")):
        monkeypatch.setattr(maintenance, "get_settings_service", lambda m=signing_mode: _settings(key, mode=m))
        headers = maintenance.maintenance_task_headers(_TASK_ID, _TASK_NAME)

        monkeypatch.setattr(maintenance, "get_settings_service", lambda m=verifying_mode: _settings(key, mode=m))
        assert maintenance.verified_task_caller(headers, _TASK_ID, _TASK_NAME) == caller


def test_a_fallbacks_derived_and_direct_signatures_verify(monkeypatch):
    old_key, new_key = "o" * 40, "n" * 40
    caller = uuid4()
    monkeypatch.setattr(maintenance, "get_settings_service", lambda: _settings(new_key, old_key))

    for secret in (_derived(old_key), old_key):
        headers = {
            maintenance.MAINTENANCE_HEADER: {
                "caller": str(caller),
                "signature": maintenance._signature(str(caller), _TASK_ID, _TASK_NAME, secret),
            }
        }
        assert maintenance.verified_task_caller(headers, _TASK_ID, _TASK_NAME) == caller


def test_token_signing_key_never_verifies_a_task(monkeypatch):
    secret_key, token_key = "s" * 40, "t" * 40
    caller = uuid4()
    settings = _settings(
        secret_key,
        TOKEN_SIGNING_KEY=SecretStr(token_key),
        TOKEN_SIGNING_KEY_FALLBACKS=SecretStr(token_key),
    )
    monkeypatch.setattr(maintenance, "get_settings_service", lambda: settings)

    for secret in (token_key, _derived(token_key), formats.derive_key(token_key, formats.PURPOSE_TOKEN_SIGNING)):
        headers = {
            maintenance.MAINTENANCE_HEADER: {
                "caller": str(caller),
                "signature": maintenance._signature(str(caller), _TASK_ID, _TASK_NAME, secret),
            }
        }
        assert maintenance.verified_task_caller(headers, _TASK_ID, _TASK_NAME) is None


def test_non_ascii_signature_is_rejected(monkeypatch):
    monkeypatch.setattr(maintenance, "get_settings_service", lambda: _settings("k" * 40))
    headers = _envelope(str(uuid4()), "k" * 40)
    headers[maintenance.MAINTENANCE_HEADER]["signature"] = "é" * 64
    assert maintenance.verified_task_caller(headers, _TASK_ID, _TASK_NAME) is None
