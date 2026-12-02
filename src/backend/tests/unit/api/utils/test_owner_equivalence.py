"""A plane may call a non-owner the owner for two named purposes only, and OSS never does."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from langflow.api.utils import owner_equivalence as equivalence

OWNER = uuid.uuid4()
CALLER = uuid.uuid4()
FLOW = SimpleNamespace(id=uuid.uuid4(), user_id=OWNER)
OWNER_USER = SimpleNamespace(id=OWNER)
CALLER_USER = SimpleNamespace(id=CALLER)


@pytest.fixture(autouse=True)
def _unregister():
    yield
    equivalence.register_owner_equivalence(None)


@pytest.mark.parametrize("purpose", sorted(equivalence.OWNER_EQUIVALENCE_PURPOSES))
async def test_the_owner_is_always_the_owner_and_the_predicate_is_not_asked(purpose) -> None:
    predicate = AsyncMock(return_value=False)
    equivalence.register_owner_equivalence(predicate)
    assert await equivalence.caller_may_act_as_owner(FLOW, OWNER_USER, purpose) is True
    predicate.assert_not_awaited()


@pytest.mark.parametrize("purpose", sorted(equivalence.OWNER_EQUIVALENCE_PURPOSES))
async def test_with_nothing_registered_a_non_owner_is_not_equivalent(purpose) -> None:
    assert await equivalence.caller_may_act_as_owner(FLOW, CALLER_USER, purpose) is False


async def test_the_predicate_is_asked_with_the_owner_the_caller_and_the_purpose() -> None:
    predicate = AsyncMock(return_value=True)
    equivalence.register_owner_equivalence(predicate)
    assert await equivalence.caller_may_act_as_owner(FLOW, CALLER_USER, "webhook") is True
    predicate.assert_awaited_once_with(OWNER, CALLER, "webhook")


async def test_a_predicate_that_says_no_keeps_the_caller_out() -> None:
    equivalence.register_owner_equivalence(AsyncMock(return_value=False))
    assert await equivalence.caller_may_act_as_owner(FLOW, CALLER_USER, "memory_base_capture") is False


async def test_a_predicate_that_raises_fails_closed() -> None:
    equivalence.register_owner_equivalence(AsyncMock(side_effect=RuntimeError("database down")))
    assert await equivalence.caller_may_act_as_owner(FLOW, CALLER_USER, "webhook") is False


async def test_a_purpose_outside_the_closed_list_is_a_programming_error() -> None:
    equivalence.register_owner_equivalence(AsyncMock(return_value=True))
    with pytest.raises(ValueError, match="unknown owner-equivalence purpose"):
        await equivalence.caller_may_act_as_owner(FLOW, CALLER_USER, "tweaks")  # type: ignore[arg-type]


async def test_a_flow_or_caller_without_an_id_is_never_equivalent() -> None:
    predicate = AsyncMock(return_value=True)
    equivalence.register_owner_equivalence(predicate)
    assert await equivalence.caller_may_act_as_owner(SimpleNamespace(user_id=None), CALLER_USER, "webhook") is False
    assert await equivalence.caller_may_act_as_owner(FLOW, SimpleNamespace(id=None), "webhook") is False
    predicate.assert_not_awaited()


class TestWebhookGate:
    _LOADER = "langflow.helpers.flow.get_flow_by_id_or_endpoint_name"

    async def test_with_nothing_registered_no_flow_is_loaded(self) -> None:
        with patch(self._LOADER, AsyncMock(side_effect=AssertionError("loaded"))):
            assert await equivalence.webhook_caller_may_act_as_owner(str(FLOW.id), CALLER_USER) is False

    async def test_the_flow_is_loaded_share_aware_and_the_predicate_decides(self) -> None:
        equivalence.register_owner_equivalence(AsyncMock(return_value=True))
        loader = AsyncMock(return_value=FLOW)
        with patch(self._LOADER, loader):
            assert await equivalence.webhook_caller_may_act_as_owner("my-flow", CALLER_USER) is True
        loader.assert_awaited_once_with("my-flow", user_id=CALLER, widen_for_shares=True)

    async def test_a_flow_that_cannot_be_resolved_is_not_an_equivalence(self) -> None:
        predicate = AsyncMock(return_value=True)
        equivalence.register_owner_equivalence(predicate)
        with patch(self._LOADER, AsyncMock(side_effect=HTTPException(status_code=404))):
            assert await equivalence.webhook_caller_may_act_as_owner("missing", CALLER_USER) is False
        predicate.assert_not_awaited()


def test_a_webhook_run_by_its_owner_resolves_the_owners_connections_unattended() -> None:
    from langflow.api.utils.execution_principal import FAMILY_WEBHOOK, execution_principal_for

    owner = uuid.uuid4()
    principal = execution_principal_for(
        FAMILY_WEBHOOK,
        user=SimpleNamespace(id=owner),
        flow_owner_id=equivalence.webhook_connection_owner_id(owner, owner),
    )
    assert (principal.user_id, principal.interactive) == (str(owner), False)


def test_an_equivalent_webhook_caller_resolves_its_own_connections_never_the_owners() -> None:
    """Equivalence opens the webhook to the caller; it does not lend the owner's unattended connections.

    The run stays non-interactive, so the caller's own connections still need the per-connection opt-in.
    """
    from langflow.api.utils.execution_principal import FAMILY_WEBHOOK, execution_principal_for

    owner, caller = uuid.uuid4(), uuid.uuid4()
    principal = execution_principal_for(
        FAMILY_WEBHOOK,
        user=SimpleNamespace(id=caller),
        flow_owner_id=equivalence.webhook_connection_owner_id(owner, caller),
    )
    assert (principal.user_id, principal.actor_id, principal.interactive) == (str(caller), str(caller), False)
    assert principal.kind == "flow_owner"
