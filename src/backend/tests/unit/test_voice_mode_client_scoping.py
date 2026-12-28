"""Regression tests for voice-mode dependency loading and cross-tenant client confusion.

The ElevenLabs client must be built per requesting user (no process-global
singleton), and the voice/TTS config caches must be keyed by the authenticated
user, not just the client-supplied session_id.
"""

import builtins
import importlib
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import langflow.api.v1.voice_mode as vm
import pytest
from fastapi import HTTPException


def test_voice_mode_module_import_does_not_require_openai(monkeypatch):
    """The server must boot when the optional OpenAI voice SDK is absent."""
    real_import = builtins.__import__

    def import_without_openai(name, *args, **kwargs):
        if name == "openai" or name.startswith("openai."):
            error_message = "No module named 'openai'"
            raise ModuleNotFoundError(error_message, name="openai")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", import_without_openai)
    vm.__dict__.pop("OpenAI", None)

    importlib.reload(vm)


@pytest.mark.asyncio
async def test_get_or_create_elevenlabs_client_is_per_user(monkeypatch):
    """Each user gets an ElevenLabs client built from their OWN key (no shared singleton)."""
    keys = {"user-a": "key-a", "user-b": "key-b"}

    class FakeVariableService:
        async def get_variable(self, *, user_id, name, field, session):  # noqa: ARG002
            return keys[user_id]

    monkeypatch.setattr(vm, "get_variable_service", lambda: FakeVariableService())

    @asynccontextmanager
    async def read_scope():
        yield object()

    monkeypatch.setattr(vm, "session_scope_readonly", read_scope)

    captured: list[str] = []

    def fake_elevenlabs(*, api_key):
        captured.append(api_key)
        return f"client::{api_key}"

    monkeypatch.setattr(vm, "ElevenLabs", fake_elevenlabs)

    client_a = await vm.get_or_create_elevenlabs_client("user-a")
    client_b = await vm.get_or_create_elevenlabs_client("user-b")

    # Built from each user's own key — user-b is NOT served user-a's cached client.
    assert client_a == "client::key-a"
    assert client_b == "client::key-b"
    assert captured == ["key-a", "key-b"]


@pytest.mark.asyncio
async def test_get_or_create_elevenlabs_client_requires_user():
    """No user -> no client (avoids falling back to some other tenant's key)."""
    assert await vm.get_or_create_elevenlabs_client() is None
    assert await vm.get_or_create_elevenlabs_client(None) is None


@pytest.mark.asyncio
async def test_voice_catalog_denial_precedes_credential_and_provider_lookup(monkeypatch):
    """A revoked voice grant reaches neither the variable service nor ElevenLabs."""
    denied_guard = AsyncMock(side_effect=HTTPException(status_code=403, detail="denied"))
    client_lookup = AsyncMock()
    monkeypatch.setattr(vm, "ensure_voice_permission", denied_guard)
    monkeypatch.setattr(vm, "get_or_create_elevenlabs_client", client_lookup)

    with pytest.raises(HTTPException) as exc_info:
        await vm.get_elevenlabs_voice_ids(
            current_user=SimpleNamespace(id="revoked-user"),
            session=object(),
        )

    assert exc_info.value.status_code == 403
    denied_guard.assert_awaited_once()
    client_lookup.assert_not_awaited()


@pytest.mark.asyncio
async def test_voice_catalog_releases_auth_transaction_before_provider_work(monkeypatch):
    calls = []

    async def allow_voice(*_args, **_kwargs):
        calls.append("authorization")

    async def commit():
        calls.append("release")

    def get_all():
        calls.append("provider")
        return SimpleNamespace(voices=[SimpleNamespace(voice_id="voice-1", name="First")])

    async def lookup(user_id):
        assert user_id == "catalog-user"
        assert calls == ["authorization", "release"]
        calls.append("credential")
        return SimpleNamespace(voices=SimpleNamespace(get_all=get_all))

    monkeypatch.setattr(vm, "ensure_voice_permission", allow_voice)
    monkeypatch.setattr(vm, "get_or_create_elevenlabs_client", lookup)
    result = await vm.get_elevenlabs_voice_ids(
        current_user=SimpleNamespace(id="catalog-user"), session=SimpleNamespace(commit=commit)
    )
    assert result == [{"voice_id": "voice-1", "name": "First"}]
    assert calls == ["authorization", "release", "credential", "provider"]


def test_get_voice_config_scoped_by_user():
    """Same client-supplied session_id but different users must not share a VoiceConfig."""
    vm.voice_config_cache.clear()

    a = vm.get_voice_config("shared-session", "user-a")
    b = vm.get_voice_config("shared-session", "user-b")
    a_again = vm.get_voice_config("shared-session", "user-a")

    assert a is not b
    assert a is a_again  # same (user, session) is still cached


def test_get_tts_config_scoped_by_user(monkeypatch):
    """Voice settings stay with the authenticated user even when session names match."""
    monkeypatch.setattr(vm, "tts_config_cache", {})
    user_id = uuid4()
    a = vm.get_tts_config("shared-session", user_id=user_id)
    a.openai_voice = "sage"
    b = vm.get_tts_config("shared-session", user_id=uuid4())

    assert a is not b
    assert b.openai_voice == "echo"
    assert vm.get_tts_config("shared-session", user_id=user_id).openai_voice == "sage"


RETIRING_GEORGE = "JBFqnCBsd6RMkjVDRZzb"
USER_ID = uuid4()
CONFIG_TYPES = [vm.VoiceConfig, vm.TTSConfig]


class FakeVoiceCatalog:
    """Stands in for an ElevenLabs client: records which user it was built for and how often voices were listed."""

    def __init__(self, voice_ids=(), error: Exception | None = None):
        self.voice_ids = list(voice_ids)
        self.error = error
        self.list_calls = 0
        self.voices = SimpleNamespace(get_all=self._get_all)

    def _get_all(self):
        self.list_calls += 1
        if self.error is not None:
            raise self.error
        return SimpleNamespace(voices=[SimpleNamespace(voice_id=v, name=v) for v in self.voice_ids])


def use_catalog(monkeypatch, catalog: FakeVoiceCatalog | None) -> list:
    owners: list = []

    async def lookup(user_id=None):
        owners.append(user_id)
        return catalog

    monkeypatch.setattr(vm, "get_or_create_elevenlabs_client", lookup)
    return owners


@pytest.mark.parametrize("config_type", CONFIG_TYPES)
def test_fresh_config_has_no_hardcoded_elevenlabs_voice(config_type):
    config = config_type("session")

    assert config.elevenlabs_voice is None
    assert config.elevenlabs_voice != RETIRING_GEORGE


@pytest.mark.asyncio
@pytest.mark.parametrize("config_type", CONFIG_TYPES)
async def test_enabling_elevenlabs_without_voice_uses_first_account_voice(monkeypatch, config_type):
    catalog = FakeVoiceCatalog(["account-voice-1", "account-voice-2"])
    owners = use_catalog(monkeypatch, catalog)
    config = config_type("session")

    await vm.apply_elevenlabs_config(config, {"type": "langflow.elevenlabs.config", "enabled": True}, USER_ID)

    assert config.use_elevenlabs is True
    assert config.elevenlabs_voice == "account-voice-1"
    assert owners == [USER_ID]
    assert catalog.list_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("config_type", CONFIG_TYPES)
@pytest.mark.parametrize("toggle_voice", [{}, {"voice_id": ""}, {"voice_id": None}])
async def test_explicit_voice_survives_toggles_without_voice_id(monkeypatch, config_type, toggle_voice):
    catalog = FakeVoiceCatalog(["account-voice-1"])
    use_catalog(monkeypatch, catalog)
    config = config_type("session")

    await vm.apply_elevenlabs_config(config, {"enabled": True, "voice_id": "chosen_id"}, USER_ID)
    await vm.apply_elevenlabs_config(config, {"enabled": False, **toggle_voice}, USER_ID)
    assert config.use_elevenlabs is False
    assert config.elevenlabs_voice == "chosen_id"

    await vm.apply_elevenlabs_config(config, {"enabled": True, **toggle_voice}, USER_ID)
    assert config.use_elevenlabs is True
    assert config.elevenlabs_voice == "chosen_id"
    assert catalog.list_calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("config_type", CONFIG_TYPES)
async def test_resolved_voice_is_kept_for_the_session(monkeypatch, config_type):
    catalog = FakeVoiceCatalog(["account-voice-1"])
    use_catalog(monkeypatch, catalog)
    config = config_type("session")

    await vm.apply_elevenlabs_config(config, {"enabled": True}, USER_ID)
    await vm.apply_elevenlabs_config(config, {"enabled": False}, USER_ID)
    await vm.apply_elevenlabs_config(config, {"enabled": True}, USER_ID)

    assert config.elevenlabs_voice == "account-voice-1"
    assert catalog.list_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("config_type", CONFIG_TYPES)
@pytest.mark.parametrize(
    "catalog",
    [
        pytest.param(None, id="no-elevenlabs-key"),
        pytest.param(FakeVoiceCatalog([]), id="empty-voice-list"),
        pytest.param(FakeVoiceCatalog(error=RuntimeError("401 invalid_api_key")), id="provider-error"),
    ],
)
async def test_no_account_voice_turns_elevenlabs_off(monkeypatch, config_type, catalog):
    use_catalog(monkeypatch, catalog)
    config = config_type("session")

    await vm.apply_elevenlabs_config(config, {"enabled": True}, USER_ID)

    assert config.use_elevenlabs is False
    assert config.elevenlabs_voice is None


@pytest.mark.asyncio
async def test_missing_enabled_flag_still_raises(monkeypatch):
    use_catalog(monkeypatch, FakeVoiceCatalog(["account-voice-1"]))

    with pytest.raises(KeyError):
        await vm.apply_elevenlabs_config(vm.TTSConfig("session"), {"voice_id": "chosen_id"}, USER_ID)


@pytest.mark.asyncio
@pytest.mark.parametrize("config_type", CONFIG_TYPES)
async def test_config_never_shows_elevenlabs_on_without_a_voice_while_resolving(monkeypatch, config_type):
    config = config_type("session")
    seen_while_resolving = []

    class SlowCatalog(FakeVoiceCatalog):
        def _get_all(self):
            seen_while_resolving.append((config.use_elevenlabs, config.elevenlabs_voice))
            return super()._get_all()

    use_catalog(monkeypatch, SlowCatalog(["account-voice-1"]))

    await vm.apply_elevenlabs_config(config, {"enabled": True}, USER_ID)

    assert seen_while_resolving == [(False, None)]
    assert (config.use_elevenlabs, config.elevenlabs_voice) == (True, "account-voice-1")
