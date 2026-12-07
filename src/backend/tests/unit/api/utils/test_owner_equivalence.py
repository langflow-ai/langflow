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
    _CANDIDATES = "langflow.api.utils.owner_equivalence._flows_with_id_or_endpoint_name"
    _NOT_OWNED = HTTPException(status_code=404, detail="not found")

    async def test_with_nothing_registered_no_flow_is_loaded(self) -> None:
        with patch(self._LOADER, AsyncMock(side_effect=AssertionError("loaded"))):
            assert await equivalence.webhook_caller_may_act_as_owner(str(FLOW.id), CALLER_USER) is False

    async def test_the_callers_own_flow_comes_first_and_the_predicate_is_not_asked(self) -> None:
        predicate = AsyncMock(return_value=True)
        equivalence.register_owner_equivalence(predicate)
        own = SimpleNamespace(id=uuid.uuid4(), user_id=CALLER)
        loader = AsyncMock(return_value=own)
        with patch(self._LOADER, loader):
            assert await equivalence.resolve_webhook_flow("support", CALLER_USER) is own
        loader.assert_awaited_once_with("support", user_id=CALLER)  # owner-scoped, never widened
        predicate.assert_not_awaited()

    async def test_a_same_named_flow_is_the_one_whose_owner_the_plane_accepts_whatever_the_row_order(self) -> None:
        """Endpoint names are unique per user: two deployers may both deploy ``support``."""
        other = SimpleNamespace(id=uuid.uuid4(), user_id=uuid.uuid4())
        ours = SimpleNamespace(id=uuid.uuid4(), user_id=OWNER)
        equivalence.register_owner_equivalence(AsyncMock(side_effect=lambda owner, _caller, _purpose: owner == OWNER))
        for rows in ([other, ours], [ours, other]):
            with (
                patch(self._LOADER, AsyncMock(side_effect=self._NOT_OWNED)),
                patch(self._CANDIDATES, AsyncMock(return_value=rows)),
            ):
                assert await equivalence.resolve_webhook_flow("support", CALLER_USER) is ours
                assert await equivalence.webhook_caller_may_act_as_owner("support", CALLER_USER) is True

    @pytest.mark.parametrize("accepted", [0, 2])
    async def test_no_accepted_flow_or_more_than_one_is_a_404(self, accepted) -> None:
        rows = [SimpleNamespace(id=uuid.uuid4(), user_id=uuid.uuid4()) for _ in range(2)]
        accepting = {row.user_id for row in rows[:accepted]}
        equivalence.register_owner_equivalence(AsyncMock(side_effect=lambda owner, _c, _p: owner in accepting))
        with (
            patch(self._LOADER, AsyncMock(side_effect=self._NOT_OWNED)),
            patch(self._CANDIDATES, AsyncMock(return_value=rows)),
            pytest.raises(HTTPException) as refused,
        ):
            await equivalence.resolve_webhook_flow("support", CALLER_USER)
        assert refused.value.status_code == 404
        with (
            patch(self._LOADER, AsyncMock(side_effect=self._NOT_OWNED)),
            patch(self._CANDIDATES, AsyncMock(return_value=rows)),
        ):
            assert await equivalence.webhook_caller_may_act_as_owner("support", CALLER_USER) is False

    async def test_a_caller_without_an_id_never_gets_an_unscoped_lookup(self) -> None:
        equivalence.register_owner_equivalence(AsyncMock(return_value=True))
        with patch(self._LOADER, AsyncMock(side_effect=AssertionError("loaded"))), pytest.raises(HTTPException):
            await equivalence.resolve_webhook_flow("support", SimpleNamespace(id=None))

    async def test_the_route_runs_the_row_the_gate_resolved(self) -> None:
        """The check and the run are about the same flow: the route does not look the identifier up again."""
        from langflow.api.v1 import endpoints

        resolved = SimpleNamespace(id=uuid.uuid4(), user_id=OWNER, data={"nodes": []})
        with (
            patch.object(endpoints, "get_webhook_user", AsyncMock(return_value=CALLER_USER)),
            patch.object(endpoints, "resolve_webhook_flow", AsyncMock(return_value=resolved)) as resolve,
            patch.object(endpoints, "get_flow_by_id_or_endpoint_name", AsyncMock(side_effect=AssertionError("again"))),
            patch.object(endpoints, "get_all_webhook_components_in_flow", return_value=[{"id": "w"}]),
        ):
            auth = await endpoints.get_webhook_auth("support", SimpleNamespace())
        resolve.assert_awaited_once_with("support", CALLER_USER)
        assert auth.flow is resolved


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


async def test_the_candidate_lookup_finds_a_flow_by_id_and_by_endpoint_name(client, added_webhook_test) -> None:  # noqa: ARG001
    flow_id, name = added_webhook_test["id"], added_webhook_test["endpoint_name"]
    for identifier in (flow_id, name):
        rows = await equivalence._flows_with_id_or_endpoint_name(identifier)
        assert [str(row.id) for row in rows] == [flow_id]
    assert await equivalence._flows_with_id_or_endpoint_name("no-such-endpoint") == []
