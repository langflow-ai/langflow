"""Regression tests for find_existing_flow / upsert_flow_from_file.

Covers the CI/CD upgrade scenario where a flow file's id differs from the DB
row's id but the flow name is the same. Before the fix the loader hit the
``unique_flow_name`` UniqueConstraint on INSERT and Langflow failed to start.
"""

from __future__ import annotations

import copy
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import orjson
import pytest
from langflow.api.utils.core import normalize_flow_for_export
from langflow.initial_setup.setup import (
    find_existing_flow,
    get_or_create_default_folder,
    session_scope,
    upsert_flow_from_file,
)
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.flow_operation import FlowOperation
from langflow.services.database.models.user.model import User
from langflow.services.flow_history.envelope import decode_row
from langflow.services.flow_history.recorder import projection_matches
from lfx.services.deps import get_settings_service
from lfx.services.flow_operations.edge_rules import escape_handle
from sqlmodel import select

import lfx


@contextmanager
def _overwrite_on_name_match(*, enabled: bool):
    """Temporarily override the load_flows_overwrite_on_name_match setting."""
    settings = get_settings_service().settings
    original = settings.load_flows_overwrite_on_name_match
    settings.load_flows_overwrite_on_name_match = enabled
    try:
        yield
    finally:
        settings.load_flows_overwrite_on_name_match = original


@contextmanager
def _preserve_variable_bindings(*, enabled: bool):
    """Temporarily override the load_flows_preserve_variable_bindings setting."""
    settings = get_settings_service().settings
    original = settings.load_flows_preserve_variable_bindings
    settings.load_flows_preserve_variable_bindings = enabled
    try:
        yield
    finally:
        settings.load_flows_preserve_variable_bindings = original


def _node_with_field(node_id: str, *, value: str, load_from_db: bool) -> dict:
    return {
        "id": node_id,
        "data": {
            "node": {
                "template": {
                    "api_key": {
                        "value": value,
                        "load_from_db": load_from_db,
                    }
                }
            }
        },
    }


def _self_edge(edge_id: str, node_id: str) -> dict:
    """An edge from a node's output into its own api_key field, with both forms of its handles."""
    source_handle, target_handle = {"id": node_id, "name": "out"}, {"fieldName": "api_key", "id": node_id}
    return {
        "id": edge_id,
        "source": node_id,
        "target": node_id,
        "sourceHandle": escape_handle(source_handle),
        "targetHandle": escape_handle(target_handle),
        "data": {"sourceHandle": source_handle, "targetHandle": target_handle},
    }


def _group_node(node_id: str, *nodes: dict) -> dict:
    return {
        "id": node_id,
        "data": {
            "node": {
                "template": {},
                "flow": {"data": {"nodes": list(nodes), "edges": []}},
            }
        },
    }


async def _create_flow(
    *,
    name: str,
    user_id,
    flow_id=None,
    endpoint_name=None,
    data=None,
) -> Flow:
    """Insert a minimal Flow row and return it."""
    async with session_scope() as session:
        folder = await get_or_create_default_folder(session, user_id)
        flow = Flow(
            id=flow_id or uuid4(),
            name=name,
            description="initial",
            data=data or {"nodes": [], "edges": []},
            user_id=user_id,
            folder_id=folder.id,
            endpoint_name=endpoint_name,
        )
        session.add(flow)
        await session.flush()
        await session.refresh(flow)
        return flow


@pytest.mark.usefixtures("client")
@pytest.mark.parametrize("existing", [False, True])
async def test_upsert_flow_from_file_normalizes_exported_code(existing) -> None:
    user_id = uuid4()
    flow_id = uuid4()
    code = "def build(self):\n    return 'exported'\n"
    if existing:
        await _create_flow(name="ExportedFlow", user_id=user_id, flow_id=flow_id)
    file_content = orjson.dumps(
        {
            "id": str(flow_id),
            "name": "ExportedFlow",
            "data": {
                "nodes": [
                    {
                        "id": "n1",
                        "data": {
                            "node": {
                                "template": {
                                    "code": {"type": "code", "value": code.split("\n")},
                                }
                            }
                        },
                    }
                ],
                "edges": [],
            },
        }
    )

    async with session_scope() as session:
        await upsert_flow_from_file(file_content, "ExportedFlow", session, user_id)
        await session.commit()

    async with session_scope() as session:
        stored = await session.get(Flow, flow_id)
        assert stored.data["nodes"][0]["data"]["node"]["template"]["code"]["value"] == code


@pytest.mark.usefixtures("client")
async def test_find_existing_flow_by_name_when_id_differs() -> None:
    """Match by (user_id, name) when the file's id doesn't exist in the DB."""
    user_id = uuid4()
    original = await _create_flow(name="MyFlow", user_id=user_id)

    async with session_scope() as session:
        result = await find_existing_flow(
            session,
            flow_id=uuid4(),  # different from the one in the DB
            flow_endpoint_name=None,
            user_id=user_id,
            name="MyFlow",
        )
        assert result is not None
        assert result.id == original.id


@pytest.mark.usefixtures("client")
async def test_find_existing_flow_returns_none_for_unmatched_name() -> None:
    user_id = uuid4()
    await _create_flow(name="MyFlow", user_id=user_id)

    async with session_scope() as session:
        result = await find_existing_flow(
            session,
            flow_id=uuid4(),
            flow_endpoint_name=None,
            user_id=user_id,
            name="OtherFlow",
        )
        assert result is None


@pytest.mark.usefixtures("client")
async def test_find_existing_flow_id_match_still_wins() -> None:
    """The id branch still runs first; name fallback only fires on no id match."""
    user_id = uuid4()
    original = await _create_flow(name="N1", user_id=user_id)

    async with session_scope() as session:
        # Mismatched name -- should still match by id and return the original.
        result = await find_existing_flow(
            session,
            flow_id=original.id,
            flow_endpoint_name=None,
            user_id=user_id,
            name="N2",
        )
        assert result is not None
        assert result.id == original.id
        assert result.name == "N1"


@pytest.mark.usefixtures("client")
async def test_find_existing_flow_endpoint_name_scoped_by_user() -> None:
    """Endpoint-name lookup must not return another user's flow when user_id is supplied."""
    user_a = uuid4()
    user_b = uuid4()
    flow_a = await _create_flow(name="A", user_id=user_a, endpoint_name="shared")

    # user_b doesn't have any flow at all -- but unscoped lookup would still match flow_a.
    async with session_scope() as session:
        result = await find_existing_flow(
            session,
            flow_id=uuid4(),
            flow_endpoint_name="shared",
            user_id=user_b,
        )
        assert result is None, "endpoint_name lookup must be scoped by user_id"

        # Scoping to flow_a's user returns it.
        result = await find_existing_flow(
            session,
            flow_id=uuid4(),
            flow_endpoint_name="shared",
            user_id=user_a,
        )
        assert result is not None
        assert result.id == flow_a.id


@pytest.mark.usefixtures("client")
async def test_upsert_flow_from_file_updates_existing_by_name() -> None:
    """Reporter's CI/CD scenario with overwrite enabled: name match updates existing row."""
    user_id = uuid4()
    original = await _create_flow(
        name="MyFlow",
        user_id=user_id,
        data={"nodes": [], "edges": []},
    )

    file_id = uuid4()
    file_content = orjson.dumps(
        {
            "id": str(file_id),
            "name": "MyFlow",
            "description": "updated from file",
            "data": {"nodes": [{"id": "n1", "data": {"node": {"template": {}}}}], "edges": []},
        }
    )

    with _overwrite_on_name_match(enabled=True):
        async with session_scope() as session:
            # Must not raise IntegrityError on the unique_flow_name constraint.
            await upsert_flow_from_file(file_content, "MyFlow", session, user_id)
            await session.commit()

    # Confirm: exactly one row, DB id preserved, content updated.
    async with session_scope() as session:
        flows = (await session.exec(select(Flow).where(Flow.user_id == user_id))).all()
        assert len(flows) == 1
        updated = flows[0]
        assert updated.id == original.id, "DB id must be preserved on name-matched update"
        assert updated.description == "updated from file"
        assert updated.data == {"nodes": [{"id": "n1", "data": {"node": {"template": {}}}}], "edges": []}


@pytest.mark.usefixtures("client")
async def test_upsert_flow_from_file_default_skips_name_match() -> None:
    """Default (overwrite=False): name match with differing id does NOT crash and does NOT overwrite."""
    user_id = uuid4()
    original = await _create_flow(
        name="MyFlow",
        user_id=user_id,
        data={"nodes": [{"id": "user-node"}], "edges": []},
    )

    file_id = uuid4()
    file_content = orjson.dumps(
        {
            "id": str(file_id),
            "name": "MyFlow",
            "description": "would overwrite",
            "data": {"nodes": [], "edges": []},
        }
    )

    async with session_scope() as session:
        # Must not raise IntegrityError; must not overwrite.
        await upsert_flow_from_file(file_content, "MyFlow", session, user_id)
        await session.commit()

    async with session_scope() as session:
        flows = (await session.exec(select(Flow).where(Flow.user_id == user_id))).all()
        assert len(flows) == 1
        preserved = flows[0]
        assert preserved.id == original.id
        assert preserved.description == "initial"
        assert preserved.data == {"nodes": [{"id": "user-node"}], "edges": []}


@pytest.mark.usefixtures("client")
async def test_upsert_flow_from_file_creates_when_no_match() -> None:
    """Empty DB -> upsert creates the row with the file's id."""
    user_id = uuid4()
    # Need a default folder for the user so upsert can assign folder_id.
    async with session_scope() as session:
        await get_or_create_default_folder(session, user_id)

    file_id = uuid4()
    file_content = orjson.dumps(
        {
            "id": str(file_id),
            "name": "FreshFlow",
            "description": "brand new",
            "data": {"nodes": [], "edges": []},
        }
    )

    async with session_scope() as session:
        await upsert_flow_from_file(file_content, "FreshFlow", session, user_id)
        await session.commit()

    async with session_scope() as session:
        result = (await session.exec(select(Flow).where(Flow.user_id == user_id))).all()
        assert len(result) == 1
        assert result[0].id == file_id
        assert result[0].name == "FreshFlow"


@pytest.mark.usefixtures("client")
@pytest.mark.parametrize("file_token", [{}, {"version_token": None}], ids=["no-token-key", "null-token"])
async def test_upsert_flow_from_file_created_flow_gets_a_version_token(file_token) -> None:
    """A loaded flow with no token saved unchecked, so an edit made elsewhere could be overwritten."""
    user_id = uuid4()
    file_id = uuid4()
    file_content = orjson.dumps(
        {"id": str(file_id), "name": "LoadedFlow", "data": {"nodes": [], "edges": []}, **file_token}
    )

    async with session_scope() as session:
        await upsert_flow_from_file(file_content, "LoadedFlow", session, user_id)
        await session.commit()

    async with session_scope() as session:
        stored = await session.get(Flow, file_id)
        assert stored.version_token is not None


@pytest.mark.usefixtures("client")
async def test_upsert_flow_from_file_no_unique_violation_on_repeat() -> None:
    """Calling upsert twice with different file ids and the same name must not raise.

    With overwrite enabled this is the CI/CD nightly-rebuild path: second import updates.
    """
    user_id = uuid4()
    async with session_scope() as session:
        await get_or_create_default_folder(session, user_id)

    def make_payload(flow_id, description: str) -> bytes:
        return orjson.dumps(
            {
                "id": str(flow_id),
                "name": "Recurring",
                "description": description,
                "data": {"nodes": [], "edges": []},
            }
        )

    with _overwrite_on_name_match(enabled=True):
        # First import: row inserted with id=A.
        id_a = uuid4()
        async with session_scope() as session:
            await upsert_flow_from_file(make_payload(id_a, "first"), "Recurring", session, user_id)
            await session.commit()

        # Second import (e.g. nightly upgrade with regenerated UUIDs): same name, id=B.
        # Must update the existing row, not raise IntegrityError.
        id_b = uuid4()
        async with session_scope() as session:
            await upsert_flow_from_file(make_payload(id_b, "second"), "Recurring", session, user_id)
            await session.commit()

    async with session_scope() as session:
        rows = (await session.exec(select(Flow).where(Flow.user_id == user_id))).all()
        assert len(rows) == 1
        assert rows[0].id == id_a, "DB id from first import is preserved"
        assert rows[0].description == "second"


@pytest.mark.usefixtures("client")
async def test_upsert_flow_from_file_id_match_still_overwrites_id_field() -> None:
    """When matched by id, the existing setattr loop is unchanged (no regression)."""
    user_id = uuid4()
    original = await _create_flow(name="IdMatch", user_id=user_id)

    file_content = orjson.dumps(
        {
            "id": str(original.id),  # same id -> matched_by_id is True
            "name": "IdMatch",
            "description": "updated",
            "data": {"nodes": [], "edges": []},
        }
    )

    async with session_scope() as session:
        await upsert_flow_from_file(file_content, "IdMatch", session, user_id)
        await session.commit()

    async with session_scope() as session:
        rows = (await session.exec(select(Flow).where(Flow.user_id == user_id))).all()
        assert len(rows) == 1
        assert rows[0].id == original.id
        assert rows[0].description == "updated"


@pytest.mark.usefixtures("client")
@pytest.mark.parametrize("incoming_load_from_db", [False, True])
async def test_upsert_flow_from_file_preserves_existing_variable_binding(incoming_load_from_db) -> None:
    """A UI-configured global-variable binding survives a same-id startup re-import."""
    user_id = uuid4()
    existing_node = _node_with_field("n1", value="OPENAI_API_KEY", load_from_db=True)
    existing_node["data"]["node"]["template"]["api_key"]["display_name"] = "Old label"
    original = await _create_flow(
        name="BoundFlow",
        user_id=user_id,
        data={"nodes": [existing_node], "edges": []},
    )
    incoming_node = _node_with_field("n1", value="", load_from_db=incoming_load_from_db)
    incoming_node["data"]["node"]["outputs"] = [{"name": "out"}]
    incoming_data = {"nodes": [incoming_node], "edges": [_self_edge("updated-edge", "n1")]}
    incoming_data["nodes"][0]["data"]["node"]["template"]["api_key"]["display_name"] = "New label"
    file_content = orjson.dumps({"id": str(original.id), "name": original.name, "data": incoming_data})

    with _preserve_variable_bindings(enabled=True):
        async with session_scope() as session:
            await upsert_flow_from_file(file_content, original.name, session, user_id)
            await session.commit()

    async with session_scope() as session:
        updated = (await session.exec(select(Flow).where(Flow.id == original.id))).one()
        field = updated.data["nodes"][0]["data"]["node"]["template"]["api_key"]
        assert field == {"value": "OPENAI_API_KEY", "load_from_db": True, "display_name": "New label"}
        assert updated.data["edges"] == incoming_data["edges"]


@pytest.mark.usefixtures("client")
async def test_upsert_flow_from_file_explicit_file_variable_binding_wins() -> None:
    """An explicit binding in the file remains the source of truth."""
    user_id = uuid4()
    original = await _create_flow(
        name="ReboundFlow",
        user_id=user_id,
        data={"nodes": [_node_with_field("n1", value="OLD_API_KEY", load_from_db=True)], "edges": []},
    )
    incoming_data = {
        "nodes": [_node_with_field("n1", value="NEW_API_KEY", load_from_db=True)],
        "edges": [],
    }
    file_content = orjson.dumps({"id": str(original.id), "name": original.name, "data": incoming_data})

    with _preserve_variable_bindings(enabled=True):
        async with session_scope() as session:
            await upsert_flow_from_file(file_content, original.name, session, user_id)
            await session.commit()

    async with session_scope() as session:
        updated = (await session.exec(select(Flow).where(Flow.id == original.id))).one()
        field = updated.data["nodes"][0]["data"]["node"]["template"]["api_key"]
        assert field == {"value": "NEW_API_KEY", "load_from_db": True}


@pytest.mark.usefixtures("client")
async def test_upsert_flow_from_file_preserves_nested_variable_binding() -> None:
    """Bindings inside grouped flows survive the same recursive startup merge."""
    user_id = uuid4()
    existing_group = _group_node("group", _node_with_field("nested", value="NESTED_API_KEY", load_from_db=True))
    original = await _create_flow(
        name="GroupedFlow",
        user_id=user_id,
        data={"nodes": [existing_group], "edges": []},
    )
    incoming_group = _group_node("group", _node_with_field("nested", value="", load_from_db=False))
    incoming_data = {"nodes": [incoming_group], "edges": []}
    file_content = orjson.dumps({"id": str(original.id), "name": original.name, "data": incoming_data})

    with _preserve_variable_bindings(enabled=True):
        async with session_scope() as session:
            await upsert_flow_from_file(file_content, original.name, session, user_id)
            await session.commit()

    async with session_scope() as session:
        updated = (await session.exec(select(Flow).where(Flow.id == original.id))).one()
        nested_node = updated.data["nodes"][0]["data"]["node"]["flow"]["data"]["nodes"][0]
        field = nested_node["data"]["node"]["template"]["api_key"]
        assert field == {"value": "NESTED_API_KEY", "load_from_db": True}


@pytest.mark.usefixtures("client")
async def test_upsert_flow_from_file_keeps_new_file_nodes_unchanged() -> None:
    """Nodes without a DB counterpart pass through the merge unchanged."""
    user_id = uuid4()
    original = await _create_flow(
        name="ExpandedFlow",
        user_id=user_id,
        data={"nodes": [_node_with_field("existing", value="API_KEY", load_from_db=True)], "edges": []},
    )
    new_node = _node_with_field("new", value="literal-from-file", load_from_db=False)
    incoming_data = {"nodes": [new_node], "edges": []}
    file_content = orjson.dumps({"id": str(original.id), "name": original.name, "data": incoming_data})

    with _preserve_variable_bindings(enabled=True):
        async with session_scope() as session:
            await upsert_flow_from_file(file_content, original.name, session, user_id)
            await session.commit()

    async with session_scope() as session:
        updated = (await session.exec(select(Flow).where(Flow.id == original.id))).one()
        assert updated.data == incoming_data


@pytest.mark.usefixtures("client")
async def test_upsert_flow_from_file_can_disable_variable_binding_preservation() -> None:
    """The opt-out restores the previous blind-overwrite behavior."""
    user_id = uuid4()
    original = await _create_flow(
        name="GitOpsFlow",
        user_id=user_id,
        data={"nodes": [_node_with_field("n1", value="API_KEY", load_from_db=True)], "edges": []},
    )
    incoming_data = {
        "nodes": [_node_with_field("n1", value="literal-from-file", load_from_db=False)],
        "edges": [],
    }
    file_content = orjson.dumps({"id": str(original.id), "name": original.name, "data": incoming_data})

    with _preserve_variable_bindings(enabled=False):
        async with session_scope() as session:
            await upsert_flow_from_file(file_content, original.name, session, user_id)
            await session.commit()

    async with session_scope() as session:
        updated = (await session.exec(select(Flow).where(Flow.id == original.id))).one()
        assert updated.data == incoming_data


@pytest.mark.usefixtures("client")
async def test_upsert_flow_from_file_does_not_preserve_empty_default_binding() -> None:
    """An empty load-from-DB default must not override a literal value from the file."""
    user_id = uuid4()
    original = await _create_flow(
        name="DefaultSecretFlow",
        user_id=user_id,
        data={"nodes": [_node_with_field("n1", value="", load_from_db=True)], "edges": []},
    )
    incoming_data = {
        "nodes": [_node_with_field("n1", value="literal-from-file", load_from_db=False)],
        "edges": [],
    }
    file_content = orjson.dumps({"id": str(original.id), "name": original.name, "data": incoming_data})

    with _preserve_variable_bindings(enabled=True):
        async with session_scope() as session:
            await upsert_flow_from_file(file_content, original.name, session, user_id)
            await session.commit()

    async with session_scope() as session:
        updated = (await session.exec(select(Flow).where(Flow.id == original.id))).one()
        assert updated.data == incoming_data


@pytest.mark.usefixtures("client")
async def test_upsert_flow_from_file_skips_name_match_when_overwrite_disabled() -> None:
    """When load_flows_overwrite_on_name_match=False, name-matched rows are NOT overwritten.

    Protects the case where a user edited a flow in the UI and Langflow restarts with a
    regenerated file id; the on-disk JSON should not silently wipe the user's changes.
    """
    user_id = uuid4()
    original = await _create_flow(
        name="UserEdited",
        user_id=user_id,
        data={"nodes": [{"id": "user-node"}], "edges": []},
    )

    with _overwrite_on_name_match(enabled=False):
        file_content = orjson.dumps(
            {
                "id": str(uuid4()),  # regenerated id -> name match only
                "name": "UserEdited",
                "description": "from disk (should be ignored)",
                "data": {"nodes": [], "edges": []},
            }
        )
        async with session_scope() as session:
            await upsert_flow_from_file(file_content, "UserEdited", session, user_id)
            await session.commit()

    async with session_scope() as session:
        rows = (await session.exec(select(Flow).where(Flow.user_id == user_id))).all()
        assert len(rows) == 1
        assert rows[0].id == original.id
        # User's UI edits preserved -- file contents did not overwrite them.
        assert rows[0].description == "initial"
        assert rows[0].data == {"nodes": [{"id": "user-node"}], "edges": []}


@pytest.mark.usefixtures("client")
async def test_upsert_flow_from_file_ignores_relationship_keys_in_json() -> None:
    """BUG-001 regression: JSON keys that collide with SQLAlchemy relationships must not crash.

    Previously the loader used ``hasattr(existing, key)`` + ``setattr``. ``hasattr`` returns
    True for relationship attributes (``user``, ``folder``), and ``getattr`` on an unloaded
    relationship under an async session triggers an implicit lazy load outside greenlet
    context, raising ``MissingGreenlet`` ("greenlet_spawn has not been called; can't call
    await_only() here.") and crashing Langflow startup.
    """
    user_id = uuid4()
    original = await _create_flow(name="WithRel", user_id=user_id)

    file_content = orjson.dumps(
        {
            "id": str(uuid4()),  # name-matched path (different id)
            "name": "WithRel",
            "description": "updated",
            "data": {"nodes": [], "edges": []},
            # Adversarial keys that match Flow relationship attribute names.
            # The loader must skip these instead of triggering a lazy load.
            "user": {"id": str(uuid4()), "username": "ghost"},
            "folder": {"id": str(uuid4()), "name": "ghost-folder"},
        }
    )

    with _overwrite_on_name_match(enabled=True):
        async with session_scope() as session:
            await upsert_flow_from_file(file_content, "WithRel", session, user_id)

    async with session_scope() as session:
        rows = (await session.exec(select(Flow).where(Flow.user_id == user_id))).all()
        assert len(rows) == 1
        assert rows[0].id == original.id
        assert rows[0].description == "updated"


@pytest.mark.usefixtures("client")
async def test_upsert_flow_from_file_with_user_loaded_in_same_session() -> None:
    """BUG-001 regression: mimics ``load_flows_from_directory`` session shape.

    ``load_flows_from_directory`` loads the superuser into the session *before* calling
    ``upsert_flow_from_file``. With ``back_populates`` on ``User.flows``, setting
    ``existing.user_id`` (or relying on autoflush at commit) can attempt to sync the
    back-reference and load relationships lazily. Letting ``session_scope`` auto-commit
    here (no explicit ``await session.commit()``) is the exact production code path that
    crashed with ``MissingGreenlet``.
    """
    username = f"u_{uuid4().hex}"
    # Real User row + flow already linked, mirroring a flow created via the UI before
    # the load_flows_path file was added.
    async with session_scope() as session:
        user_row = User(
            username=username,
            password="x",  # noqa: S106
            is_active=True,
            is_superuser=True,
        )
        session.add(user_row)
        await session.flush()
        await session.refresh(user_row)
        user_id = user_row.id
        folder = await get_or_create_default_folder(session, user_id)
        session.add(
            Flow(
                id=uuid4(),
                name=f"le-1134-test-flow-{username}",
                description="initial",
                data={"nodes": [], "edges": []},
                user_id=user_id,
                folder_id=folder.id,
            )
        )

    file_content = orjson.dumps(
        {
            "id": str(uuid4()),  # different id -> name-match path
            "name": f"le-1134-test-flow-{username}",
            "description": "updated from file",
            "data": {"nodes": [{"id": "n1", "data": {"node": {"template": {}}}}], "edges": []},
        }
    )

    with _overwrite_on_name_match(enabled=True):
        async with session_scope() as session:
            # Load *our* user into the session (mirrors load_flows_from_directory loading
            # the superuser). Filter by username so we don't pick up the default langflow
            # superuser the test fixture creates.
            stmt = select(User).where(User.username == username)
            loaded_user = (await session.exec(stmt)).first()
            assert loaded_user is not None
            await upsert_flow_from_file(file_content, f"le-1134-test-flow-{username}", session, loaded_user.id)
            # No explicit commit: session_scope must auto-commit without MissingGreenlet.

    async with session_scope() as session:
        rows = (await session.exec(select(Flow).where(Flow.user_id == user_id))).all()
        assert len(rows) == 1
        assert rows[0].description == "updated from file"


@pytest.mark.usefixtures("client")
async def test_upsert_flow_from_file_id_match_still_overwrites_when_flag_disabled() -> None:
    """The flag only gates name-matched overwrites; id-matched overwrites are unchanged."""
    user_id = uuid4()
    original = await _create_flow(name="IdMatchFlag", user_id=user_id)

    with _overwrite_on_name_match(enabled=False):
        file_content = orjson.dumps(
            {
                "id": str(original.id),  # same id -> matched_by_id is True
                "name": "IdMatchFlag",
                "description": "updated via id-match",
                "data": {"nodes": [], "edges": []},
            }
        )
        async with session_scope() as session:
            await upsert_flow_from_file(file_content, "IdMatchFlag", session, user_id)
            await session.commit()

    async with session_scope() as session:
        rows = (await session.exec(select(Flow).where(Flow.user_id == user_id))).all()
        assert len(rows) == 1
        assert rows[0].description == "updated via id-match"


def _text_node(node_id: str, text: str) -> dict:
    return {"id": node_id, "data": {"node": {"template": {"text": {"value": text}}}}}


@pytest.mark.usefixtures("client")
async def test_upsert_flow_from_file_records_the_change_in_history() -> None:
    """Overwriting a flow from a file is a save like any other, recorded as the loading user's."""
    user_id = uuid4()
    original = await _create_flow(
        name="FromFile", user_id=user_id, data={"nodes": [_text_node("a", "hi")], "edges": []}
    )
    file_content = orjson.dumps(
        {"id": str(original.id), "name": "FromFile", "data": {"nodes": [_text_node("a", "hello")], "edges": []}}
    )

    async with session_scope() as session:
        await upsert_flow_from_file(file_content, "FromFile", session, user_id)

    async with session_scope() as session:
        flow = await session.get(Flow, original.id)
        rows = (await session.exec(select(FlowOperation).where(FlowOperation.flow_id == original.id))).all()
        assert flow.latest_revision == 1
        assert {actor for row in rows for actor in row.actor_user_ids} == {str(user_id)}
        # The stored graph is the one its history replays to, so the next save is accepted.
        assert await projection_matches(session, flow)


@pytest.mark.usefixtures("client")
async def test_upsert_flow_from_file_repairs_a_file_whose_graph_breaks_the_rules() -> None:
    """Files hold exported flows, so a graph that breaks the rules is repaired and recorded, not refused."""
    user_id = uuid4()
    graph = {"nodes": [_text_node("a", "hi")], "edges": []}
    original = await _create_flow(name="Broken", user_id=user_id, data=graph)
    file_content = orjson.dumps(
        {
            "id": str(original.id),
            "name": "Broken",
            "description": "from file",
            "data": {"nodes": [_text_node("a", "x"), _text_node("a", "y")], "edges": []},
        }
    )

    async with session_scope() as session:
        await upsert_flow_from_file(file_content, "Broken", session, user_id)
        await session.commit()

    async with session_scope() as session:
        flow = await session.get(Flow, original.id)
        assert flow.data["nodes"][0]["id"] == "a"
        assert len({node["id"] for node in flow.data["nodes"]}) == 2
        assert flow.description == "from file"
        assert flow.latest_revision >= 1
        assert await projection_matches(session, flow)


def _api_request_node(node_id: str) -> dict:
    """An API Request node as the editor stores it: its default header row carries a row id and position."""
    index = orjson.loads(Path(lfx.__file__).with_name("_assets").joinpath("component_index.json").read_bytes())
    template = next(
        components["APIRequest"]
        for _category, components in index["entries"]
        if isinstance(components, dict) and "APIRequest" in components
    )
    node = {
        "id": node_id,
        "type": "genericNode",
        "position": {"x": 0, "y": 0},
        "data": {"id": node_id, "type": "APIRequest", "node": copy.deepcopy(template)},
    }
    headers = node["data"]["node"]["template"]["headers"]
    assert headers["value"], "the API Request component has default header rows"
    headers["value"] = [{**row, "__id__": f"editor{i}", "__pos__": i} for i, row in enumerate(headers["value"], 1)]
    return node


def _headers(flow_data: dict) -> list[dict]:
    return flow_data["nodes"][0]["data"]["node"]["template"]["headers"]["value"]


async def _operations(flow_id) -> list:
    async with session_scope() as session:
        rows = (await session.exec(select(FlowOperation).where(FlowOperation.flow_id == flow_id))).all()
        return [operation for row in rows for operation in decode_row(row)]


@pytest.mark.usefixtures("client")
async def test_syncing_an_exported_flow_assigns_table_row_ids_and_records_a_file_sync() -> None:
    """Export strips table row ids; writing the file back repairs them instead of refusing the graph."""
    user_id = uuid4()
    stored_data = {"nodes": [_api_request_node("APIRequest-1")], "edges": []}
    original = await _create_flow(name="ApiFlow", user_id=user_id, data=stored_data)

    exported = normalize_flow_for_export({"id": str(original.id), "name": "ApiFlow", "data": stored_data})
    assert all("__id__" not in row and "__pos__" not in row for row in _headers(exported["data"]))
    exported["data"]["nodes"][0]["data"]["node"]["template"]["url_input"]["value"] = "https://example.com"

    async with session_scope() as session:
        await upsert_flow_from_file(orjson.dumps(exported), "ApiFlow", session, user_id)
        await session.commit()

    async with session_scope() as session:
        updated = await session.get(Flow, original.id)
        assert updated.data["nodes"][0]["data"]["node"]["template"]["url_input"]["value"] == "https://example.com"
        rows = _headers(updated.data)
        # The rows the file sent back are the stored rows, so they keep their ids.
        assert [row["__id__"] for row in rows] == [row["__id__"] for row in _headers(stored_data)]
        assert [{k: v for k, v in row.items() if k not in {"__id__", "__pos__"}} for row in rows] == _headers(
            exported["data"]
        )
        assert await projection_matches(session, updated)
    operations = await _operations(original.id)
    assert operations
    assert {operation.cause for operation in operations} == {"file_sync"}


@pytest.mark.usefixtures("client")
async def test_syncing_the_same_exported_file_again_records_nothing() -> None:
    """A synced table keeps the stored rows' ids, so the same file changes nothing the second time."""
    user_id = uuid4()
    stored_data = {"nodes": [_api_request_node("APIRequest-1")], "edges": []}
    original = await _create_flow(name="ApiFlowTwice", user_id=user_id, data=stored_data)
    exported = normalize_flow_for_export({"id": str(original.id), "name": "ApiFlowTwice", "data": stored_data})

    async def sync() -> None:
        async with session_scope() as session:
            await upsert_flow_from_file(orjson.dumps(exported), "ApiFlowTwice", session, user_id)
            await session.commit()

    await sync()
    after_first = await _operations(original.id)
    await sync()

    assert after_first
    assert len(await _operations(original.id)) == len(after_first)


@pytest.mark.usefixtures("client")
async def test_syncing_a_file_that_adds_a_row_records_only_that_row() -> None:
    """The rows the stored table already held keep their ids; only the new row is recorded."""
    user_id = uuid4()
    stored_data = {"nodes": [_api_request_node("APIRequest-1")], "edges": []}
    original = await _create_flow(name="ApiFlowNewRow", user_id=user_id, data=stored_data)
    exported = normalize_flow_for_export({"id": str(original.id), "name": "ApiFlowNewRow", "data": stored_data})
    _headers(exported["data"]).insert(0, {"key": "X-Trace", "value": "on"})

    async with session_scope() as session:
        await upsert_flow_from_file(orjson.dumps(exported), "ApiFlowNewRow", session, user_id)
        await session.commit()

    async with session_scope() as session:
        updated = await session.get(Flow, original.id)
        rows = _headers(updated.data)
        assert rows[0]["key"] == "X-Trace"
        assert [row["__id__"] for row in rows[1:]] == [row["__id__"] for row in _headers(stored_data)]
    writes = [
        update
        for operation in await _operations(original.id)
        if operation.operation.type == "update_nodes"
        for update in operation.operation.updates
        if "headers" in update.path
    ]
    assert len(writes) == 1
    assert writes[0].op == "set_field"
    assert writes[0].value["key"] == "X-Trace"


@pytest.mark.usefixtures("client")
async def test_a_file_whose_edges_only_the_client_can_fix_is_skipped() -> None:
    """Repair cannot choose which handle an edge meant, so the sync leaves the stored flow as it is."""
    user_id = uuid4()
    stored = {"nodes": [_node_with_field("n1", value="kept", load_from_db=False)], "edges": []}
    original = await _create_flow(name="BadEdgeFlow", user_id=user_id, data=stored)
    incoming = copy.deepcopy(stored)
    incoming["nodes"][0]["data"]["node"]["outputs"] = [{"name": "out"}]
    incoming["edges"] = [{"id": "no-handles", "source": "n1", "target": "n1"}]
    file_content = orjson.dumps({"id": str(original.id), "name": original.name, "data": incoming})

    async with session_scope() as session:
        await upsert_flow_from_file(file_content, original.name, session, user_id)
        await session.commit()

    async with session_scope() as session:
        unchanged = await session.get(Flow, original.id)
        assert unchanged.data == stored
    assert await _operations(original.id) == []
