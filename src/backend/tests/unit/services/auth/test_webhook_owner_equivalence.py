"""The webhook route takes a key from the flow owner, or from a caller the plane treats as the owner."""

from __future__ import annotations

from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from langflow.api.utils import owner_equivalence as equivalence
from langflow.services.auth.service import AuthService
from lfx.services.settings.auth import AuthSettings
from pydantic import SecretStr

_SERVICE = "langflow.services.auth.service"
_KEY = "sk-test-key"  # pragma: allowlist secret


@pytest.fixture
def auth_service(tmp_path) -> AuthService:
    settings = AuthSettings(CONFIG_DIR=str(tmp_path))
    settings.SECRET_KEY = SecretStr("MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=")  # pragma: allowlist secret
    settings.WEBHOOK_AUTH_ENABLE = True
    return AuthService(SimpleNamespace(auth_settings=settings, settings=SimpleNamespace(config_dir=str(tmp_path))))


@pytest.fixture(autouse=True)
def _unregister():
    yield
    equivalence.register_owner_equivalence(None)


async def _webhook_user(auth_service, caller, *, ownership):
    """Call the webhook gate with a valid key for ``caller`` and the given outcome of the exact-owner lookup.

    The user model and credential context are not what these tests are about, so they are stubbed.
    """
    request = SimpleNamespace(headers={"x-api-key": _KEY}, query_params={})
    with ExitStack() as stack:
        for name, replacement in {
            "authenticate_api_key": AsyncMock(return_value=SimpleNamespace(user=caller)),
            "UserRead": MagicMock(model_validate=lambda user, **_: user),
            "AuthCredentialContext": MagicMock(),
            "set_current_auth_context": MagicMock(),
            "clear_current_auth_context": MagicMock(),
            "clear_current_external_access_context": MagicMock(),
            "get_user_by_flow_id_or_endpoint_name": AsyncMock(side_effect=ownership),
        }.items():
            stack.enter_context(patch(f"{_SERVICE}.{name}", replacement))
        return await auth_service.get_webhook_user(str(uuid4()), request)


def _owner_of_the_flow(caller):
    return lambda *_args, **_kwargs: caller


def _not_the_owner(status_code=404):
    return HTTPException(status_code=status_code)


async def test_the_owner_passes_and_nothing_is_asked(auth_service) -> None:
    predicate = AsyncMock(return_value=True)
    equivalence.register_owner_equivalence(predicate)
    caller = SimpleNamespace(id=uuid4())
    assert await _webhook_user(auth_service, caller, ownership=_owner_of_the_flow(caller)) is caller
    predicate.assert_not_awaited()


async def test_a_non_owner_is_refused_when_nothing_is_registered(auth_service) -> None:
    with pytest.raises(HTTPException) as refused:
        await _webhook_user(auth_service, SimpleNamespace(id=uuid4()), ownership=_not_the_owner())
    assert refused.value.status_code == 404


async def test_a_non_owner_the_plane_accepts_passes(auth_service) -> None:
    caller = SimpleNamespace(id=uuid4())
    accept = AsyncMock(return_value=True)
    with patch.object(equivalence, "webhook_caller_may_act_as_owner", accept):
        assert await _webhook_user(auth_service, caller, ownership=_not_the_owner()) is caller
    accept.assert_awaited_once()


async def test_a_non_owner_the_plane_refuses_gets_the_same_404(auth_service) -> None:
    refuse = AsyncMock(return_value=False)
    with patch.object(equivalence, "webhook_caller_may_act_as_owner", refuse), pytest.raises(HTTPException) as refused:
        await _webhook_user(auth_service, SimpleNamespace(id=uuid4()), ownership=_not_the_owner())
    assert refused.value.status_code == 404


async def test_only_a_404_can_be_overridden(auth_service) -> None:
    accept = AsyncMock(return_value=True)
    with patch.object(equivalence, "webhook_caller_may_act_as_owner", accept), pytest.raises(HTTPException) as refused:
        await _webhook_user(auth_service, SimpleNamespace(id=uuid4()), ownership=_not_the_owner(500))
    assert refused.value.status_code == 500
    accept.assert_not_awaited()
