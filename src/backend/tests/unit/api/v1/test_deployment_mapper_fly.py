"""Tests for the Fly.io deployment mapper: what the API accepts and what it gives back."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from langflow.api.v1.mappers.deployments import get_mapper
from langflow.api.v1.mappers.deployments.fly import FlyDeploymentMapper
from langflow.api.v1.mappers.deployments.fly import mapper as fly_mapper_module
from langflow.api.v1.schemas.deployments import (
    DeploymentCreateRequest,
    DeploymentProviderAccountCreateRequest,
    DeploymentUpdateRequest,
)
from langflow.services.adapters.deployment.fly.constants import FLY_DEPLOYMENT_ADAPTER_KEY
from lfx.services.adapters.deployment.schema import (
    BaseFlowArtifact,
    DeploymentGetResult,
    DeploymentListResult,
    DeploymentType,
    DeploymentUpdateResult,
    ItemResult,
)
from lfx.services.adapters.schema import AdapterType


@pytest.fixture
def mapper() -> FlyDeploymentMapper:
    return FlyDeploymentMapper()


def _account_request(**provider_data) -> DeploymentProviderAccountCreateRequest:
    return DeploymentProviderAccountCreateRequest(
        name="My Fly account",
        provider_key=FLY_DEPLOYMENT_ADAPTER_KEY,
        provider_data={"api_key": "token", **provider_data},
    )


def test_the_fly_mapper_is_registered():
    assert isinstance(get_mapper(AdapterType.DEPLOYMENT, FLY_DEPLOYMENT_ADAPTER_KEY), FlyDeploymentMapper)


def test_an_account_defaults_to_the_personal_organization_and_the_public_api(mapper):
    account = mapper.resolve_provider_account_create(payload=_account_request(), user_id=uuid4())
    assert account.provider_key == "fly"
    assert account.provider_tenant_id == "personal"
    assert account.provider_url == "https://api.machines.dev"
    assert account.api_key == "token"


def test_an_account_keeps_the_chosen_organization(mapper):
    account = mapper.resolve_provider_account_create(payload=_account_request(org_slug="acme"), user_id=uuid4())
    assert account.provider_tenant_id == "acme"
    verify = mapper.resolve_verify_credentials_for_create(payload=_account_request(org_slug="acme"))
    assert verify.provider_data == {"api_key": "token", "org_slug": "acme"}


def test_the_token_is_never_sent_anywhere_but_fly(mapper):
    # The route turns this into a 400.
    with pytest.raises(ValueError, match="not allowed for provider 'fly'"):
        mapper.resolve_provider_account_create(
            payload=_account_request(url="https://evil.example.com"), user_id=uuid4()
        )


def test_the_token_is_never_sent_over_plain_http(mapper):
    with pytest.raises(HTTPException) as error:
        mapper.resolve_provider_account_create(payload=_account_request(url="http://api.machines.dev"), user_id=uuid4())
    assert error.value.status_code == 422


def test_unknown_account_fields_are_refused(mapper):
    with pytest.raises(HTTPException) as error:
        mapper.resolve_provider_account_create(payload=_account_request(tenant_id="x"), user_id=uuid4())
    assert error.value.status_code == 422


def test_account_responses_do_not_carry_the_token(mapper):
    account = mapper.resolve_provider_account_create(payload=_account_request(org_slug="acme"), user_id=uuid4())
    assert mapper.resolve_provider_account_provider_data(account) == {
        "url": "https://api.machines.dev",
        "org_slug": "acme",
    }


def test_create_takes_flow_versions_and_always_makes_a_new_app(mapper):
    version_id = uuid4()
    payload = DeploymentCreateRequest(
        provider_id=uuid4(),
        description="",
        type="agent",
        provider_data={"display_name": "Support Bot", "flow_version_ids": [str(version_id)]},
    )
    assert mapper.util_create_flow_version_ids(payload) == [version_id]
    assert mapper.util_existing_deployment_resource_key_for_create(payload) is None


def test_create_refuses_fields_of_other_providers(mapper):
    payload = DeploymentCreateRequest(
        provider_id=uuid4(),
        description="",
        type="agent",
        provider_data={"display_name": "Support Bot", "flow_version_ids": [str(uuid4())], "llm": "gpt"},
    )
    with pytest.raises(HTTPException) as error:
        mapper.util_create_flow_version_ids(payload)
    assert error.value.status_code == 422


async def test_update_request_becomes_a_flow_version_patch(mapper):
    add, remove = uuid4(), uuid4()
    patch = mapper.util_flow_version_patch(
        DeploymentUpdateRequest(
            provider_data={"add_flow_version_ids": [str(add), str(add)], "remove_flow_version_ids": [str(remove)]}
        )
    )
    assert patch.add_flow_version_ids == [add]
    assert patch.remove_flow_version_ids == [remove]


async def test_update_request_with_only_a_name_and_description(mapper):
    update = await mapper.resolve_deployment_update(
        user_id=uuid4(),
        deployment_db_id=uuid4(),
        db=None,
        payload=DeploymentUpdateRequest(description="changed", provider_data={"display_name": "Renamed"}),
    )
    assert update.spec.description == "changed"
    assert update.provider_data == {
        "display_name": "Renamed",
        "upsert_flows": [],
        "remove_flow_ids": [],
        "replace_flows": False,
    }


async def test_update_request_rejects_unknown_fields(mapper):
    with pytest.raises(HTTPException) as error:
        mapper.util_flow_version_patch(DeploymentUpdateRequest(provider_data={"tools": []}))
    assert error.value.status_code == 422


def test_update_result_gives_bindings_and_row_metadata(mapper):
    version_id = str(uuid4())
    loaded = {
        "source_ref": version_id,
        "snapshot_id": f"lf-a-000000:f1:{version_id}",
        "flow_id": "f1",
        "name": "Echo",
        "endpoint_name": "echo",
        "run_url": "https://lf-a-000000.fly.dev/api/v1/run/echo",
    }
    # A flow that was already served is not reported as a new binding.
    untouched = {**loaded, "source_ref": str(uuid4()), "flow_id": "f2", "snapshot_id": "lf-a-000000:f2:old"}
    result = DeploymentUpdateResult(
        id="lf-a-000000",
        provider_result={
            "display_name": "Renamed",
            "description": None,
            "app_name": "lf-a-000000",
            "url": "https://lf-a-000000.fly.dev",
            "flows": [untouched, loaded],
            "loaded_flows": [loaded],
        },
    )
    bindings = mapper.util_update_snapshot_bindings(result=result)
    assert bindings.to_source_ref_map() == {version_id: f"lf-a-000000:f1:{version_id}"}
    assert mapper.resolve_kwargs_for_metadata_update(result) == {"display_name": "Renamed", "description": None}


# --- update: which versions may be added and removed ---------------------------------------------


def _patch_update_lookups(monkeypatch, mapper, *, attached: dict, artifacts: dict):
    """Stand in for the database: ``attached`` maps version id to flow id, ``artifacts`` version id to a flow."""

    async def fake_artifacts(*, flow_version_ids, **_kwargs):
        return [(version_id, 1, uuid4(), artifacts[version_id]) for version_id in flow_version_ids]

    async def fake_attached(**_kwargs):
        return attached

    monkeypatch.setattr(fly_mapper_module, "build_flow_artifacts_from_flow_versions", fake_artifacts)
    monkeypatch.setattr(mapper, "_attached_flow_versions", fake_attached)


def _artifact(flow_id, name="Echo"):
    return BaseFlowArtifact(id=flow_id, name=name, description=None, data={"nodes": [], "edges": []})


async def _resolve_update(mapper, **provider_data):
    return await mapper.resolve_deployment_update(
        user_id=uuid4(),
        deployment_db_id=uuid4(),
        db=None,
        payload=DeploymentUpdateRequest(
            provider_data={key: [str(v) for v in value] for key, value in provider_data.items()}
        ),
    )


async def test_update_refuses_a_version_that_is_both_added_and_removed(mapper):
    version = uuid4()
    with pytest.raises(HTTPException) as error:
        await _resolve_update(mapper, add_flow_version_ids=[version], remove_flow_version_ids=[version])
    assert error.value.status_code == 422


async def test_update_swaps_a_version_when_the_old_one_is_removed(mapper, monkeypatch):
    flow_id, v1, v2 = uuid4(), uuid4(), uuid4()
    _patch_update_lookups(
        monkeypatch, mapper, attached={v1: flow_id}, artifacts={v1: _artifact(flow_id), v2: _artifact(flow_id)}
    )
    update = await _resolve_update(mapper, add_flow_version_ids=[v2], remove_flow_version_ids=[v1])
    assert [flow["source_ref"] for flow in update.provider_data["upsert_flows"]] == [str(v2)]
    assert update.provider_data["remove_flow_ids"] == [str(flow_id)]


async def test_update_refuses_a_new_version_that_would_leave_the_old_attachment_behind(mapper, monkeypatch):
    flow_id, v1, v2 = uuid4(), uuid4(), uuid4()
    _patch_update_lookups(monkeypatch, mapper, attached={v1: flow_id}, artifacts={v2: _artifact(flow_id)})
    with pytest.raises(HTTPException) as error:
        await _resolve_update(mapper, add_flow_version_ids=[v2])
    assert error.value.status_code == 422
    assert str(v1) in error.value.detail


async def test_update_refuses_to_remove_a_version_that_is_not_the_one_served(mapper, monkeypatch):
    flow_id, v1, v2 = uuid4(), uuid4(), uuid4()
    _patch_update_lookups(monkeypatch, mapper, attached={v2: flow_id}, artifacts={v1: _artifact(flow_id)})
    with pytest.raises(HTTPException) as error:
        await _resolve_update(mapper, remove_flow_version_ids=[v1])
    assert error.value.status_code == 422
    assert "not attached" in error.value.detail


def test_a_toolbar_update_tells_the_adapter_which_version_it_is(mapper):
    version_id, flow_id = uuid4(), uuid4()
    artifact = mapper.resolve_snapshot_update_artifact(
        flow_version=SimpleNamespace(id=version_id, flow_id=flow_id, data={"nodes": [], "edges": []}),
        flow_row=SimpleNamespace(name="Echo", description=None),
        deployment=None,
    )
    assert artifact.provider_data == {"source_ref": str(version_id)}


async def test_rollback_rebuilds_the_deployment_from_what_langflow_records(mapper, monkeypatch):
    flow_id, version_id = uuid4(), uuid4()

    async def fake_deployment(*_args, **_kwargs):
        return SimpleNamespace(display_name="Support Bot", description="Answers questions")

    async def fake_rows(*_args, **_kwargs):
        attachment = SimpleNamespace(provider_snapshot_id=f"lf-a-000000:{flow_id}:{version_id}")
        return [(attachment, SimpleNamespace(id=version_id, flow_id=flow_id), "Echo")]

    async def fake_artifacts(*, flow_version_ids, **_kwargs):
        return [(version, 1, uuid4(), _artifact(flow_id)) for version in flow_version_ids]

    monkeypatch.setattr(fly_mapper_module, "get_deployment", fake_deployment)
    monkeypatch.setattr(fly_mapper_module, "list_deployment_attachments_with_versions", fake_rows)
    monkeypatch.setattr(fly_mapper_module, "build_flow_artifacts_from_flow_versions", fake_artifacts)

    rollback = await mapper.resolve_rollback_update(
        user_id=uuid4(), deployment_db_id=uuid4(), deployment_resource_key="lf-a-000000", db=None
    )
    assert rollback.spec.description == "Answers questions"
    assert rollback.provider_data["display_name"] == "Support Bot"
    assert rollback.provider_data["replace_flows"] is True
    assert [(flow["source_ref"], flow["snapshot_id"]) for flow in rollback.provider_data["upsert_flows"]] == [
        (str(version_id), f"lf-a-000000:{flow_id}:{version_id}")
    ]


async def test_rollback_is_skipped_when_nothing_is_attached(mapper, monkeypatch):
    async def fake_deployment(*_args, **_kwargs):
        return SimpleNamespace(display_name="Support Bot", description=None)

    async def no_rows(*_args, **_kwargs):
        return []

    monkeypatch.setattr(fly_mapper_module, "get_deployment", fake_deployment)
    monkeypatch.setattr(fly_mapper_module, "list_deployment_attachments_with_versions", no_rows)
    assert (
        await mapper.resolve_rollback_update(
            user_id=uuid4(), deployment_db_id=uuid4(), deployment_resource_key="lf-a-000000", db=None
        )
        is None
    )


def _provider_item(*, flows_readable: bool) -> dict:
    return {
        "display_name": "Support Bot",
        "app_name": "lf-a-000000",
        "url": "https://lf-a-000000.fly.dev",
        "flows": [],
        "flows_readable": flows_readable,
    }


def _item_result(app_name: str, *, flows_readable: bool) -> ItemResult:
    return ItemResult(
        id=app_name,
        name=app_name,
        type=DeploymentType.AGENT,
        provider_data=_provider_item(flows_readable=flows_readable),
    )


def test_a_deployment_whose_flows_cannot_be_read_keeps_its_attachments_on_get(mapper):
    unreadable = DeploymentGetResult(**_item_result("lf-a-000000", flows_readable=False).model_dump())
    readable = DeploymentGetResult(**_item_result("lf-a-000000", flows_readable=True).model_dump())
    # An empty list of bindings would make Langflow delete every attachment, so the sync is told to skip.
    assert mapper.snapshot_bindings_unverifiable_for_get(unreadable) is True
    assert mapper.snapshot_bindings_unverifiable_for_get(readable) is False


def test_a_deployment_whose_flows_cannot_be_read_is_left_out_of_the_list_sync(mapper):
    view = DeploymentListResult(
        deployments=[
            _item_result("lf-a-000000", flows_readable=False),
            _item_result("lf-b-000000", flows_readable=True),
        ]
    )
    assert mapper.extract_unverifiable_resource_keys(view) == {"lf-a-000000"}
    assert mapper.extract_snapshot_bindings(view) == []


def test_a_deployment_being_changed_elsewhere_is_reported_in_plain_words(mapper):
    busy = "Another change to this deployment is in progress. Try again in a moment."
    assert mapper.format_conflict_detail(busy, resource="deployment", resource_name="lf-a-000000") == busy
    assert (
        mapper.format_conflict_detail("raw provider text", resource="app", resource_name="lf-a") != "raw provider text"
    )


def test_metadata_fly_could_not_report_is_left_out_of_the_sync(mapper):
    # With no Machine, or no name record on it, the item reads back under its app name with no description.
    unreadable = ItemResult(
        id="lf-a-000000",
        name="lf-a-000000",
        type=DeploymentType.AGENT,
        provider_data={
            **_provider_item(flows_readable=False),
            "display_name": "lf-a-000000",
            "metadata_readable": False,
        },
    )
    readable = ItemResult(
        id="lf-b-000000",
        name="lf-b-000000",
        type=DeploymentType.AGENT,
        provider_data={**_provider_item(flows_readable=True), "description": "Answers support questions"},
    )
    # Syncing the stand-in would replace the stored name and clear the description, so nothing is offered.
    assert mapper.extract_metadata_for_list(DeploymentListResult(deployments=[unreadable, readable])) == {
        "lf-a-000000": {},
        "lf-b-000000": {"display_name": "Support Bot", "description": "Answers support questions"},
    }
    assert mapper.extract_metadata_for_get(DeploymentGetResult(**unreadable.model_dump())) == {}
    assert mapper.extract_metadata_for_get(DeploymentGetResult(**readable.model_dump())) == {
        "display_name": "Support Bot",
        "description": "Answers support questions",
    }
