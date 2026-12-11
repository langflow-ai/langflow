"""Maintenance-task signatures verify under the active key and any fallback key."""

from types import SimpleNamespace
from uuid import uuid4

from langflow.services.task import maintenance
from pydantic import SecretStr

_TASK_ID = "task-id"
_TASK_NAME = "task.name"


def _settings(active: str, fallbacks: str = ""):
    return SimpleNamespace(
        auth_settings=SimpleNamespace(SECRET_KEY=SecretStr(active), SECRET_KEY_FALLBACKS=SecretStr(fallbacks))
    )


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
