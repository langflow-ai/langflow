"""The half of multi-edit safety that cannot fail open.

Every case here maps to a defect found while building the feature: a save that
overwrote somebody, a rename that stole the writer's turn, a run that manufactured
a conflict, a client that set its own token. Deleting any one of these lets the
lost-update hole reopen with nothing in CI to notice.
"""

import uuid

import pytest
from fastapi import status
from httpx import AsyncClient
from langflow.services.deps import session_scope
from langflow.services.flow_history.replay import reconstruct_graph


def _graph(label: str) -> dict:
    return {
        "nodes": [
            {
                "id": f"n-{label}",
                "data": {"id": f"n-{label}", "label": label, "node": {"display_name": label, "template": {}}},
                "position": {"x": 0, "y": 0},
            }
        ],
        "edges": [],
        "viewport": {"x": 0, "y": 0, "zoom": 1},
    }


async def _create_flow(client: AsyncClient, headers, **overrides) -> dict:
    payload = {"name": f"conflict-{uuid.uuid4()}", "data": _graph("base"), **overrides}
    response = await client.post("api/v1/flows/", json=payload, headers=headers)
    assert response.status_code == status.HTTP_201_CREATED, response.text
    return response.json()


async def test_new_flow_is_protected_from_creation(client: AsyncClient, logged_in_headers):
    """A flow with no token cannot be guarded, so the very first concurrent edit would be lost."""
    flow = await _create_flow(client, logged_in_headers)

    assert flow["version_token"] is not None


async def test_batch_created_flow_is_protected_from_creation(client: AsyncClient, logged_in_headers):
    """Project uploads create flows in a batch; a batch flow with no token let its first save through unchecked."""
    payload = {"flows": [{"name": f"conflict-{uuid.uuid4()}", "data": _graph("base")}]}
    created = await client.post("api/v1/flows/batch/", json=payload, headers=logged_in_headers)
    assert created.status_code == status.HTTP_201_CREATED, created.text
    flow = created.json()[0]

    response = await client.get(f"api/v1/flows/{flow['id']}/version-state", headers=logged_in_headers)

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["version_token"] is not None
    assert body["version_token"] == flow["version_token"]
    assert body["last_modified_by_username"]


async def test_graph_change_rotates_the_token(client: AsyncClient, logged_in_headers):
    flow = await _create_flow(client, logged_in_headers)

    response = await client.patch(
        f"api/v1/flows/{flow['id']}", json={"data": _graph("changed")}, headers=logged_in_headers
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["version_token"] != flow["version_token"]


async def test_rename_does_not_rotate_the_token(client: AsyncClient, logged_in_headers):
    """Only a graph change takes the writer's turn; otherwise every open editor conflicts on a rename."""
    flow = await _create_flow(client, logged_in_headers)

    response = await client.patch(
        f"api/v1/flows/{flow['id']}",
        json={"name": f"renamed-{uuid.uuid4()}"},
        headers={**logged_in_headers, "If-Match": flow["version_token"]},
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["version_token"] == flow["version_token"]


async def test_no_op_graph_save_does_not_rotate_the_token(client: AsyncClient, logged_in_headers):
    flow = await _create_flow(client, logged_in_headers)

    response = await client.patch(
        f"api/v1/flows/{flow['id']}",
        json={"data": flow["data"]},
        headers={**logged_in_headers, "If-Match": flow["version_token"]},
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["version_token"] == flow["version_token"]


async def test_fresh_token_is_accepted(client: AsyncClient, logged_in_headers):
    flow = await _create_flow(client, logged_in_headers)

    response = await client.patch(
        f"api/v1/flows/{flow['id']}",
        json={"data": _graph("second")},
        headers={**logged_in_headers, "If-Match": flow["version_token"]},
    )

    assert response.status_code == status.HTTP_200_OK


async def test_stale_token_is_refused_with_context(client: AsyncClient, logged_in_headers):
    """The refusal has to name the other writer, or the dialog has nothing to say."""
    flow = await _create_flow(client, logged_in_headers)
    first = await client.patch(f"api/v1/flows/{flow['id']}", json={"data": _graph("theirs")}, headers=logged_in_headers)
    rotated = first.json()["version_token"]

    response = await client.patch(
        f"api/v1/flows/{flow['id']}",
        json={"data": _graph("mine")},
        headers={**logged_in_headers, "If-Match": flow["version_token"]},
    )

    assert response.status_code == status.HTTP_409_CONFLICT
    detail = response.json()["detail"]
    assert detail["code"] == "flow_version_conflict"
    assert detail["expected_version_token"] == flow["version_token"]
    assert detail["current_version_token"] == rotated
    assert detail["modified_by"]["username"]
    assert detail["modified_at"]


async def test_omitting_the_header_keeps_todays_behaviour(client: AsyncClient, logged_in_headers):
    """The compatibility guarantee: every existing API client keeps working unchanged."""
    flow = await _create_flow(client, logged_in_headers)
    await client.patch(f"api/v1/flows/{flow['id']}", json={"data": _graph("theirs")}, headers=logged_in_headers)

    response = await client.patch(
        f"api/v1/flows/{flow['id']}", json={"data": _graph("unconditional")}, headers=logged_in_headers
    )

    assert response.status_code == status.HTTP_200_OK


async def test_malformed_header_is_rejected_not_ignored(client: AsyncClient, logged_in_headers):
    """Treating a bad header as absent would silently downgrade the write to unconditional."""
    flow = await _create_flow(client, logged_in_headers)

    response = await client.patch(
        f"api/v1/flows/{flow['id']}",
        json={"data": _graph("x")},
        headers={**logged_in_headers, "If-Match": "not-a-uuid"},
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.parametrize("blank", ["", "   ", '""', 'W/""'])
async def test_blank_header_is_rejected_not_ignored(client: AsyncClient, logged_in_headers, blank: str):
    """A present-but-empty header is a malformed precondition, not a missing one."""
    flow = await _create_flow(client, logged_in_headers)

    response = await client.patch(
        f"api/v1/flows/{flow['id']}",
        json={"data": _graph("blank")},
        headers={**logged_in_headers, "If-Match": blank},
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    stored = await client.get(f"api/v1/flows/{flow['id']}", headers=logged_in_headers)
    assert stored.json()["data"] == flow["data"]


async def test_client_cannot_set_its_own_token(client: AsyncClient, logged_in_headers):
    """A caller that could choose its own token could always defeat the precondition."""
    flow = await _create_flow(client, logged_in_headers)
    forged = "11111111-1111-1111-1111-111111111111"

    response = await client.patch(
        f"api/v1/flows/{flow['id']}",
        json={"data": _graph("y"), "version_token": forged},
        headers={**logged_in_headers, "If-Match": flow["version_token"]},
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["version_token"] != forged


async def test_version_state_reports_the_current_version_and_author(client: AsyncClient, logged_in_headers):
    flow = await _create_flow(client, logged_in_headers)

    response = await client.get(f"api/v1/flows/{flow['id']}/version-state", headers=logged_in_headers)

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["version_token"] == flow["version_token"]
    assert body["last_modified_by_username"]


async def test_fork_is_inert(client: AsyncClient, logged_in_headers):
    """A copy that inherited exposure would stand up a second live listener nobody asked for."""
    source = await _create_flow(
        client,
        logged_in_headers,
        endpoint_name=f"exposed-{uuid.uuid4().hex[:8]}",
        mcp_enabled=True,
        access_type="PUBLIC",
    )

    response = await client.post(
        f"api/v1/flows/{source['id']}/fork", json={"data": _graph("merged")}, headers=logged_in_headers
    )

    assert response.status_code == status.HTTP_201_CREATED, response.text
    fork = response.json()
    assert fork["id"] != source["id"]
    assert not fork["endpoint_name"]
    assert not fork["mcp_enabled"]
    assert not fork["locked"]
    assert not fork["webhook"]
    assert fork["access_type"] == "PRIVATE"
    assert fork["data"]["nodes"][0]["id"] == "n-merged"


async def test_fork_never_collides_on_the_name(client: AsyncClient, logged_in_headers):
    """Duplicating is the conflict dialog's only exit, so it must not fail on a repeat."""
    source = await _create_flow(client, logged_in_headers)

    first = await client.post(f"api/v1/flows/{source['id']}/fork", json={}, headers=logged_in_headers)
    second = await client.post(f"api/v1/flows/{source['id']}/fork", json={}, headers=logged_in_headers)

    assert first.status_code == status.HTTP_201_CREATED
    assert second.status_code == status.HTTP_201_CREATED
    assert first.json()["name"] != second.json()["name"]


async def test_fork_leaves_the_source_untouched(client: AsyncClient, logged_in_headers):
    source = await _create_flow(client, logged_in_headers)

    await client.post(f"api/v1/flows/{source['id']}/fork", json={"data": _graph("merged")}, headers=logged_in_headers)

    after = await client.get(f"api/v1/flows/{source['id']}", headers=logged_in_headers)
    assert after.json()["data"]["nodes"][0]["id"] == "n-base"
    assert after.json()["version_token"] == source["version_token"]


async def test_only_one_of_many_simultaneous_writers_wins(client: AsyncClient, logged_in_headers):
    """The precondition has to be atomic, not a compare followed by a write.

    Comparing in Python after ``SELECT ... FOR UPDATE`` looked correct and was not:
    SQLite ignores ``FOR UPDATE``, so every concurrent writer read the same token,
    every comparison passed, and six simultaneous saves were all accepted — the
    lost update this feature exists to prevent, reproduced in full.
    """
    import asyncio

    flow = await _create_flow(client, logged_in_headers)
    headers = {**logged_in_headers, "If-Match": flow["version_token"]}

    responses = await asyncio.gather(
        *(
            client.patch(f"api/v1/flows/{flow['id']}", json={"data": _graph(f"racer-{i}")}, headers=headers)
            for i in range(6)
        )
    )

    codes = [response.status_code for response in responses]
    assert codes.count(status.HTTP_200_OK) == 1, codes
    assert codes.count(status.HTTP_409_CONFLICT) == 5, codes


async def test_a_refused_racer_is_told_who_won(client: AsyncClient, logged_in_headers):
    """A loser needs the author, or the dialog cannot name the person it is protecting."""
    import asyncio

    flow = await _create_flow(client, logged_in_headers)
    headers = {**logged_in_headers, "If-Match": flow["version_token"]}

    responses = await asyncio.gather(
        *(
            client.patch(f"api/v1/flows/{flow['id']}", json={"data": _graph(f"racer-{i}")}, headers=headers)
            for i in range(4)
        )
    )

    refused = [r for r in responses if r.status_code == status.HTTP_409_CONFLICT]
    assert refused
    for response in refused:
        detail = response.json()["detail"]
        assert detail["code"] == "flow_version_conflict"
        assert detail["modified_by"]["username"]
        assert detail["current_version_token"] != flow["version_token"]


async def test_concurrent_losers_are_told_the_real_current_token(client: AsyncClient, logged_in_headers):
    """The token a loser is shown is the one its "Keep my version" sends back, so it must be the flow's.

    End to end only: a loser can be refused by ensure_version_precondition before it reaches the claim,
    and this test cannot tell which refused it. The forced race below covers the claim itself.
    """
    import asyncio
    from datetime import datetime

    flow = await _create_flow(client, logged_in_headers)
    headers = {**logged_in_headers, "If-Match": flow["version_token"]}

    responses = await asyncio.gather(
        *(
            client.patch(f"api/v1/flows/{flow['id']}", json={"data": _graph(f"racer-{i}")}, headers=headers)
            for i in range(4)
        )
    )
    state = (await client.get(f"api/v1/flows/{flow['id']}/version-state", headers=logged_in_headers)).json()

    refused = [r.json()["detail"] for r in responses if r.status_code == status.HTTP_409_CONFLICT]
    assert refused, [r.status_code for r in responses]
    for detail in refused:
        assert detail["current_version_token"] == state["version_token"]
        assert datetime.fromisoformat(detail["modified_at"]) == datetime.fromisoformat(state["updated_at"])
    kept = await client.post(
        f"api/v1/flows/{flow['id']}/overwrite",
        json={"data": _graph("mine")},
        headers={**logged_in_headers, "If-Match": refused[0]["current_version_token"]},
    )
    assert kept.status_code == status.HTTP_200_OK, kept.text


async def test_a_loser_whose_rival_committed_mid_save_reports_the_rivals_token(client: AsyncClient, logged_in_headers):
    """Forces the race: the rival commits after the loser has read the flow and before it claims the turn."""
    from fastapi import HTTPException
    from langflow.api.v1.flow_conflict import claim_version_token
    from langflow.services.database.models.flow.model import Flow
    from langflow.services.deps import session_scope

    flow = await _create_flow(client, logged_in_headers)
    read_token = uuid.UUID(flow["version_token"])
    rival_token = uuid.uuid4()

    async with session_scope() as loser:
        db_flow = await loser.get(Flow, uuid.UUID(flow["id"]))
        assert db_flow is not None
        async with session_scope() as rival:
            rival_flow = await rival.get(Flow, uuid.UUID(flow["id"]))
            assert rival_flow is not None
            rival_flow.version_token = rival_token
            rival.add(rival_flow)

        with pytest.raises(HTTPException) as refused:
            await claim_version_token(loser, db_flow, read_token)
        # The refused caller's cached row keeps the token it read, not the one it failed to claim.
        assert db_flow.version_token == read_token

    detail = refused.value.detail
    assert refused.value.status_code == status.HTTP_409_CONFLICT
    assert isinstance(detail, dict)
    assert detail["current_version_token"] == str(rival_token)


async def test_overwrite_replaces_the_flow_with_the_merged_graph(client: AsyncClient, logged_in_headers):
    flow = await _create_flow(client, logged_in_headers)
    theirs = await client.patch(
        f"api/v1/flows/{flow['id']}", json={"data": _graph("theirs")}, headers=logged_in_headers
    )
    reviewed = theirs.json()["version_token"]

    response = await client.post(
        f"api/v1/flows/{flow['id']}/overwrite",
        json={"data": _graph("merged")},
        headers={**logged_in_headers, "If-Match": reviewed},
    )

    assert response.status_code == status.HTTP_200_OK, response.text
    assert response.json()["data"]["nodes"][0]["id"] == "n-merged"
    assert response.json()["version_token"] != reviewed


async def test_overwrite_keeps_the_replaced_version_in_history(client: AsyncClient, logged_in_headers):
    """The replaced version is what makes overwriting safe to offer at all.

    It is the revision just before the overwrite in the flow's history, not a copy.
    """
    flow = await _create_flow(client, logged_in_headers)
    theirs = await client.patch(
        f"api/v1/flows/{flow['id']}", json={"data": _graph("theirs")}, headers=logged_in_headers
    )

    response = await client.post(
        f"api/v1/flows/{flow['id']}/overwrite",
        json={"data": _graph("merged")},
        headers={**logged_in_headers, "If-Match": theirs.json()["version_token"]},
    )

    assert response.status_code == status.HTTP_200_OK, response.text
    replaced_revision = response.json()["history"]["start_revision"] - 1
    async with session_scope() as session:
        replaced = await reconstruct_graph(
            session,
            uuid.UUID(flow["id"]),
            replaced_revision,
            latest_revision=response.json()["history"]["end_revision"],
        )
    assert replaced["nodes"][0]["id"] == "n-theirs"


@pytest.fixture
def history_off(client):  # noqa: ARG001 - the app (and its settings) must exist first
    """Flow history off for one test: an overwrite then archives the replaced graph as a version."""
    from langflow.services.deps import get_settings_service

    settings = get_settings_service().settings
    original = settings.flow_history_enabled
    settings.flow_history_enabled = False
    yield
    settings.flow_history_enabled = original


async def _overwrite_a_version_written_by(client: AsyncClient, headers, author_id: uuid.UUID) -> dict:
    """Overwrite a flow whose last save is attributed to another user, as a shared editor's is.

    With flow history on, the history keeps the replaced graph and no version is archived.
    These tests cover the archived version, so they use the ``history_off`` fixture.
    """
    from langflow.services.database.models.flow.model import Flow
    from langflow.services.deps import session_scope

    flow = await _create_flow(client, headers)
    theirs = await client.patch(f"api/v1/flows/{flow['id']}", json={"data": _graph("theirs")}, headers=headers)
    async with session_scope() as session:
        db_flow = await session.get(Flow, uuid.UUID(flow["id"]))
        assert db_flow is not None
        db_flow.last_modified_by = author_id
        session.add(db_flow)

    overwritten = await client.post(
        f"api/v1/flows/{flow['id']}/overwrite",
        json={"data": _graph("merged")},
        headers={**headers, "If-Match": theirs.json()["version_token"]},
    )
    assert overwritten.status_code == status.HTTP_200_OK, overwritten.text
    return flow


@pytest.mark.usefixtures("history_off")
async def test_owner_can_recover_a_version_another_user_wrote_after_overwriting(
    client: AsyncClient, logged_in_headers, user_two
):
    """The archive is filed under its author, and the owner must still reach it.

    With two real users the replaced version belongs to whoever wrote it last,
    not to the flow's owner. History scoped to the caller's own entries hid it
    from everyone: the owner listed nothing and the author has no access to the
    flow's history at all, so overwriting lost their work after all.
    """
    flow = await _overwrite_a_version_written_by(client, logged_in_headers, user_two.id)

    versions = await client.get(f"api/v1/flows/{flow['id']}/versions/", headers=logged_in_headers)
    entries = versions.json()["entries"]
    assert len(entries) == 1, "the owner must see the version that was replaced"
    assert entries[0]["username"] == user_two.username, "history must keep naming who wrote it"
    archived = await client.get(f"api/v1/flows/{flow['id']}/versions/{entries[0]['id']}", headers=logged_in_headers)
    assert archived.status_code == status.HTTP_200_OK, archived.text
    assert archived.json()["data"]["nodes"][0]["id"] == "n-theirs"


@pytest.mark.usefixtures("history_off")
async def test_owner_can_delete_a_version_another_user_wrote(client: AsyncClient, logged_in_headers, user_two):
    """An entry the owner can see must also be one the owner can remove."""
    flow = await _overwrite_a_version_written_by(client, logged_in_headers, user_two.id)
    versions = await client.get(f"api/v1/flows/{flow['id']}/versions/", headers=logged_in_headers)
    entry_id = versions.json()["entries"][0]["id"]

    deleted = await client.delete(f"api/v1/flows/{flow['id']}/versions/{entry_id}", headers=logged_in_headers)

    assert deleted.status_code == status.HTTP_204_NO_CONTENT, deleted.text
    remaining = await client.get(f"api/v1/flows/{flow['id']}/versions/", headers=logged_in_headers)
    assert remaining.json()["entries"] == []


@pytest.mark.usefixtures("history_off")
async def test_owner_can_pick_a_version_another_user_wrote_for_deployment(
    client: AsyncClient, logged_in_headers, user_two
):
    """Choosing what to deploy reads versions by id, and must see the same ones history shows."""
    flow = await _overwrite_a_version_written_by(client, logged_in_headers, user_two.id)
    versions = await client.get(f"api/v1/flows/{flow['id']}/versions/", headers=logged_in_headers)
    entry_id = versions.json()["entries"][0]["id"]

    detected = await client.post(
        "api/v1/variables/detections", json={"flow_version_ids": [entry_id]}, headers=logged_in_headers
    )

    assert detected.status_code == status.HTTP_200_OK, detected.text
    assert detected.json() == {"variables": []}


async def test_overwrite_is_still_refused_when_the_flow_moved_again(client: AsyncClient, logged_in_headers):
    """Overwrite means "replace what I reviewed", not "write unconditionally".

    A fourth writer landing while the dialog is open must not be discarded, which
    is the same lost update the precondition exists to stop.
    """
    flow = await _create_flow(client, logged_in_headers)
    reviewed = flow["version_token"]
    await client.patch(f"api/v1/flows/{flow['id']}", json={"data": _graph("moved-again")}, headers=logged_in_headers)

    response = await client.post(
        f"api/v1/flows/{flow['id']}/overwrite",
        json={"data": _graph("merged")},
        headers={**logged_in_headers, "If-Match": reviewed},
    )

    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["detail"]["code"] == "flow_version_conflict"


async def test_a_refused_overwrite_archives_nothing(client: AsyncClient, logged_in_headers):
    """Snapshot and write share one transaction, so a refusal leaves no orphan version."""
    flow = await _create_flow(client, logged_in_headers)
    reviewed = flow["version_token"]
    await client.patch(f"api/v1/flows/{flow['id']}", json={"data": _graph("moved-again")}, headers=logged_in_headers)

    await client.post(
        f"api/v1/flows/{flow['id']}/overwrite",
        json={"data": _graph("merged")},
        headers={**logged_in_headers, "If-Match": reviewed},
    )

    versions = await client.get(f"api/v1/flows/{flow['id']}/versions/", headers=logged_in_headers)
    assert versions.json()["entries"] == []


async def test_version_history_names_the_author(client: AsyncClient, logged_in_headers):
    flow = await _create_flow(client, logged_in_headers)
    await client.post(f"api/v1/flows/{flow['id']}/versions/", json={"description": "snap"}, headers=logged_in_headers)

    versions = await client.get(f"api/v1/flows/{flow['id']}/versions/", headers=logged_in_headers)

    assert versions.json()["entries"][0]["username"]


async def test_a_refused_overwrite_does_not_take_the_writers_turn(client: AsyncClient, logged_in_headers):
    """The token only moves with a write that happens.

    Otherwise the caller's own next save would be refused for a write that never landed.
    """
    flow = await _create_flow(client, logged_in_headers)
    reviewed = flow["version_token"]
    broken = {"nodes": [{"id": "n-broken", "data": {}, "position": {"x": 0, "y": 0}}], "edges": []}

    response = await client.post(
        f"api/v1/flows/{flow['id']}/overwrite",
        json={"data": broken},
        headers={**logged_in_headers, "If-Match": reviewed},
    )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, response.text
    state = await client.get(f"api/v1/flows/{flow['id']}/version-state", headers=logged_in_headers)
    assert state.json()["version_token"] == reviewed, "a write that never happened must not consume the token"


async def test_upsert_rotates_the_token_when_the_graph_changes(client: AsyncClient, logged_in_headers):
    """PUT replaces the graph like any other write, so an open editor has to be told.

    Without this the editor keeps a token the server still calls current, and its
    next save is accepted straight over the version PUT just wrote.
    """
    flow = await _create_flow(client, logged_in_headers)

    response = await client.put(
        f"api/v1/flows/{flow['id']}",
        json={"name": flow["name"], "data": _graph("via-put")},
        headers=logged_in_headers,
    )

    assert response.status_code == status.HTTP_200_OK, response.text
    assert response.json()["version_token"] != flow["version_token"]


async def test_upsert_leaves_the_token_alone_when_the_graph_does_not_change(client: AsyncClient, logged_in_headers):
    flow = await _create_flow(client, logged_in_headers)

    response = await client.put(
        f"api/v1/flows/{flow['id']}",
        json={"name": f"renamed-{uuid.uuid4()}", "data": flow["data"]},
        headers=logged_in_headers,
    )

    assert response.status_code == status.HTTP_200_OK, response.text
    assert response.json()["version_token"] == flow["version_token"]


async def test_upsert_honours_a_stale_precondition(client: AsyncClient, logged_in_headers):
    flow = await _create_flow(client, logged_in_headers)
    await client.patch(f"api/v1/flows/{flow['id']}", json={"data": _graph("moved")}, headers=logged_in_headers)

    response = await client.put(
        f"api/v1/flows/{flow['id']}",
        json={"name": flow["name"], "data": _graph("via-put")},
        headers={**logged_in_headers, "If-Match": flow["version_token"]},
    )

    assert response.status_code == status.HTTP_409_CONFLICT, response.text


async def test_importing_over_a_flow_rotates_the_token(client: AsyncClient, logged_in_headers):
    """Re-importing an exported flow is a graph write, and the commonest one done from outside the editor."""
    import json

    flow = await _create_flow(client, logged_in_headers)
    payload = {"id": flow["id"], "name": flow["name"], "data": _graph("imported"), "is_component": False}

    response = await client.post(
        "api/v1/flows/upload/",
        files={"file": ("flow.json", json.dumps(payload).encode(), "application/json")},
        headers=logged_in_headers,
    )
    assert response.status_code == status.HTTP_201_CREATED, response.text

    after = await client.get(f"api/v1/flows/{flow['id']}", headers=logged_in_headers)
    assert after.json()["version_token"] != flow["version_token"]


async def test_a_stale_editor_cannot_overwrite_an_import(client: AsyncClient, logged_in_headers):
    """The whole point: the tab that was open when someone imported must be refused."""
    import json

    flow = await _create_flow(client, logged_in_headers)
    payload = {"id": flow["id"], "name": flow["name"], "data": _graph("imported"), "is_component": False}
    await client.post(
        "api/v1/flows/upload/",
        files={"file": ("flow.json", json.dumps(payload).encode(), "application/json")},
        headers=logged_in_headers,
    )

    response = await client.patch(
        f"api/v1/flows/{flow['id']}",
        json={"data": _graph("clobber")},
        headers={**logged_in_headers, "If-Match": flow["version_token"]},
    )

    assert response.status_code == status.HTTP_409_CONFLICT, response.text


async def test_someone_elses_rename_does_not_refuse_my_graph_save(client: AsyncClient, logged_in_headers):
    """The reason the precondition covers the graph alone, stated as behaviour.

    Rotating the token on every field would turn a rename into a refusal for
    everyone with the flow open, and the conflict dialog it raised would have no
    graph change in it to resolve. That is a routine false alarm on the path
    people use most, traded against a silent loss on a path they rarely hit.
    """
    flow = await _create_flow(client, logged_in_headers)

    renamed = await client.patch(
        f"api/v1/flows/{flow['id']}",
        json={"name": f"renamed-{uuid.uuid4()}"},
        headers=logged_in_headers,
    )
    assert renamed.status_code == status.HTTP_200_OK

    # My editor still holds the token it loaded, and my graph save must land.
    mine = await client.patch(
        f"api/v1/flows/{flow['id']}",
        json={"data": _graph("mine")},
        headers={**logged_in_headers, "If-Match": flow["version_token"]},
    )

    assert mine.status_code == status.HTTP_200_OK, mine.text
    assert mine.json()["version_token"] != flow["version_token"]


async def test_two_renames_resolve_last_write_wins(client: AsyncClient, logged_in_headers):
    """The cost of that scope, written down so it cannot be lost by accident.

    A name is one visible field its owner can see is wrong and retype. A graph
    edit is an afternoon of work with nothing on screen to say it was replaced,
    which is the case the precondition exists for.
    """
    flow = await _create_flow(client, logged_in_headers)
    first, second = f"first-{uuid.uuid4()}", f"second-{uuid.uuid4()}"

    for name in (first, second):
        response = await client.patch(
            f"api/v1/flows/{flow['id']}",
            json={"name": name},
            headers={**logged_in_headers, "If-Match": flow["version_token"]},
        )
        assert response.status_code == status.HTTP_200_OK, response.text

    current = await client.get(f"api/v1/flows/{flow['id']}", headers=logged_in_headers)
    assert current.json()["name"] == second
