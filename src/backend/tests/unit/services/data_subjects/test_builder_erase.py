from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException
from langflow.services.data_subjects.engine import run_request
from langflow.services.data_subjects.errors import InvalidTransitionError, LastAdministratorError
from langflow.services.data_subjects.requests import approve, create_builder_request, refuse, withdraw
from langflow.services.database.models.a2a.model import A2ATask
from langflow.services.database.models.api_key.model import ApiKey
from langflow.services.database.models.auth.authz import AuthzAccessException, AuthzAuditLog, AuthzShare
from langflow.services.database.models.data_subject_request import (
    DataSubjectRequest,
    DataSubjectRequestSource,
    DataSubjectRequestStatus,
)
from langflow.services.database.models.file.model import File
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.flow_version.model import FlowVersion
from langflow.services.database.models.folder.model import Folder
from langflow.services.database.models.jobs.model import Job, JobEvent
from langflow.services.database.models.message.model import MessageTable
from langflow.services.database.models.session_memory.model import SessionMemoryStateTable
from langflow.services.database.models.traces.model import SpanTable, TraceTable
from langflow.services.database.models.transactions.model import TransactionTable
from langflow.services.database.models.user.model import User
from langflow.services.database.models.variable.model import Variable
from langflow.services.database.models.vertex_builds.model import VertexBuildTable
from langflow.services.deps import get_storage_service, session_scope
from langflow.services.maintenance.state import maintenance_status, set_maintenance
from sqlalchemy import func
from sqlmodel import col, select

from tests.unit.services.data_subjects._seed import create_user, seed_builder


async def _count(session, model, *where) -> int:
    return (await session.exec(select(func.count()).select_from(model).where(*where))).one()


async def _request_and_approve(subject_id, admin_id):
    async with session_scope() as session:
        user = await session.get(User, subject_id)
        request, created = await create_builder_request(
            session, subject=user, requested_by=admin_id, source=DataSubjectRequestSource.ADMIN
        )
        assert created
        await approve(session, request, admin_id)
        return request.id


@pytest.mark.usefixtures("client")
async def test_should_erase_refresh_sessions_and_preserve_other_builders_logins():
    from langflow.services.auth.refresh_tokens import revoke_refresh_token
    from langflow.services.database.models.auth.refresh_token import RefreshTokenSession
    from langflow.services.deps import get_auth_service, get_settings_service

    subject_id = await create_user("session-erase-subject")
    other_id = await create_user("session-erase-other")
    admin_id = await create_user("session-erase-admin", superuser=True)
    auth = get_auth_service()
    async with session_scope() as session:
        await auth.create_user_tokens(subject_id, session)
        revoked = await auth.create_user_tokens(subject_id, session)
        await revoke_refresh_token(revoked["refresh_token"], session, get_settings_service())
        other_tokens = await auth.create_user_tokens(other_id, session)

    request_id = await _request_and_approve(subject_id, admin_id)
    async with session_scope() as session:
        assert (await session.get(User, subject_id)).is_active is False
        with pytest.raises(HTTPException) as exc:
            await auth.create_user_tokens(subject_id, session, update_last_login=True)
        assert exc.value.status_code == 401
    assert await run_request(request_id) == DataSubjectRequestStatus.DONE.value

    async with session_scope() as session:
        assert await session.get(User, subject_id) is None
        sessions = (await session.exec(select(RefreshTokenSession))).all()
        assert len(sessions) == 1
        assert sessions[0].user_id == other_id
        assert (await auth.create_refresh_token(other_tokens["refresh_token"], session))["access_token"]


@pytest.mark.usefixtures("client")
async def test_should_leave_no_rows_or_files_when_builder_erase_completes():
    seeded = await seed_builder()
    admin_id = await create_user("dsr-admin", superuser=True)
    storage = get_storage_service()
    await storage.save_file(f"user-{seeded.user_id}", "typed-user.txt", b"typed user")
    await storage.save_file(f"flow-{seeded.flow_id}", "typed-flow.txt", b"typed flow")

    request_id = await _request_and_approve(seeded.user_id, admin_id)
    status = await run_request(request_id)

    assert status == DataSubjectRequestStatus.DONE.value
    uid, flow_id = seeded.user_id, seeded.flow_id
    async with session_scope() as session:
        assert await session.get(User, uid) is None
        leftovers = {
            "flows": await _count(session, Flow, Flow.user_id == uid),
            "folders": await _count(session, Folder, Folder.user_id == uid),
            "messages_in_flow": await _count(session, MessageTable, MessageTable.flow_id == flow_id),
            "messages_by_user": await _count(session, MessageTable, MessageTable.user_id == uid),
            "transactions": await _count(session, TransactionTable, TransactionTable.flow_id == flow_id),
            "vertex_builds": await _count(session, VertexBuildTable, VertexBuildTable.flow_id == flow_id),
            "traces": await _count(session, TraceTable, TraceTable.flow_id == flow_id),
            "spans": await _count(session, SpanTable),
            "jobs": await _count(session, Job, Job.flow_id == flow_id),
            "job_events": await _count(session, JobEvent),
            "a2a": await _count(session, A2ATask, col(A2ATask.owner).startswith(f"{flow_id}:")),
            "variables": await _count(session, Variable, Variable.user_id == uid),
            "api_keys": await _count(session, ApiKey, ApiKey.user_id == uid),
            "files": await _count(session, File, File.user_id == uid),
            "shares": await _count(
                session, AuthzShare, (AuthzShare.target_id == uid) | (AuthzShare.resource_id == flow_id)
            ),
        }
        assert leftovers == dict.fromkeys(leftovers, 0)
        assert await _count(session, Flow, Flow.id == seeded.colleague_flow_id) == 1
        assert await _count(session, MessageTable, MessageTable.user_id == seeded.colleague_id) == 1
    assert not seeded.file_path.exists()
    assert not await (storage.data_dir / f"user-{uid}").exists()
    assert not await (storage.data_dir / f"flow-{flow_id}").exists()


@pytest.mark.usefixtures("client")
async def test_should_preserve_another_users_flow_when_its_id_collides_with_the_builder():
    from langflow.services.data_subjects.storage_steps import KIND_SKIPPED

    seeded = await seed_builder("collision-subject")
    admin_id = await create_user("dsr-collision-admin", superuser=True)
    async with session_scope() as session:
        session.add(
            Flow(
                id=seeded.user_id,
                user_id=seeded.colleague_id,
                name="Flow sharing the builder's raw storage ID",
                data={"nodes": [], "edges": []},
            )
        )
        await session.commit()
    storage = get_storage_service()
    await storage.save_file(str(seeded.user_id), "other-flow.txt", b"colleague attachment")

    request_id = await _request_and_approve(seeded.user_id, admin_id)
    async with session_scope() as session:
        request = await session.get(DataSubjectRequest, request_id)
        approved_plan = list(request.pending_paths or [])
    status = await run_request(request_id)

    assert status == DataSubjectRequestStatus.DONE.value
    assert {
        "kind": KIND_SKIPPED,
        "value": "builder_user_namespace_collides_with_flow",
    } in approved_plan
    assert await storage.get_file(str(seeded.user_id), "other-flow.txt") == b"colleague attachment"
    async with session_scope() as session:
        preserved_flow = await session.get(Flow, seeded.user_id)
        assert preserved_flow is not None
        assert preserved_flow.user_id == seeded.colleague_id


@pytest.mark.usefixtures("client")
async def test_should_delete_summaries_in_other_peoples_flows_when_builder_erase_completes():
    seeded = await seed_builder()
    admin_id = await create_user("dsr-admin", superuser=True)
    now = datetime.now(timezone.utc)
    async with session_scope() as session:
        session.add_all(
            [
                SessionMemoryStateTable(
                    flow_id=seeded.colleague_flow_id, user_id=owner, session_id="s1", created_at=now, updated_at=now
                )
                for owner in (seeded.user_id, seeded.colleague_id)
            ]
        )

    status = await run_request(await _request_and_approve(seeded.user_id, admin_id))

    assert status == DataSubjectRequestStatus.DONE.value
    async with session_scope() as session:
        remaining = (await session.exec(select(SessionMemoryStateTable.user_id))).all()
    assert remaining == [seeded.colleague_id]


@pytest.mark.usefixtures("client")
async def test_should_delete_access_exceptions_naming_the_builder_and_keep_ones_they_created():
    seeded = await seed_builder()
    admin_id = await create_user("dsr-admin", superuser=True)
    async with session_scope() as session:
        naming_builder = AuthzAccessException(
            user_id=seeded.user_id,
            resource_type="flow",
            resource_id=seeded.colleague_flow_id,
            created_by=seeded.colleague_id,
        )
        created_by_builder = AuthzAccessException(
            user_id=seeded.colleague_id,
            resource_type="flow",
            resource_id=seeded.colleague_flow_id,
            created_by=seeded.user_id,
        )
        session.add_all([naming_builder, created_by_builder])
        await session.commit()
        naming_id, created_id = naming_builder.id, created_by_builder.id

    status = await run_request(await _request_and_approve(seeded.user_id, admin_id))

    assert status == DataSubjectRequestStatus.DONE.value
    async with session_scope() as session:
        assert await session.get(AuthzAccessException, naming_id) is None
        kept = await session.get(AuthzAccessException, created_id)
        assert kept is not None
        assert kept.user_id == seeded.colleague_id
        assert kept.created_by is None
        assert await _count(session, AuthzAccessException, AuthzAccessException.user_id == seeded.user_id) == 0


@pytest.mark.usefixtures("client")
async def test_should_keep_an_owners_trigger_capture_and_forget_the_collaborator_who_started_it():
    from datetime import datetime, timedelta, timezone

    from langflow.services.database.models.trigger.model import Trigger, TriggerCapture

    seeded = await seed_builder()
    admin_id = await create_user("capture-erase-admin", superuser=True)
    async with session_scope() as session:
        trigger = Trigger(
            flow_id=seeded.colleague_flow_id,
            user_id=seeded.colleague_id,
            name="incoming",
            kind="inbound_webhook",
            config={},
            provider_state={},
            state="active",
            concurrency_limit=1,
            max_attempts=3,
        )
        session.add(trigger)
        await session.flush()
        started = TriggerCapture(
            trigger_id=trigger.id,
            started_by_user_id=seeded.user_id,
            mode="observe",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
        )
        session.add(started)
        await session.commit()
        capture_id = started.id

    status = await run_request(await _request_and_approve(seeded.user_id, admin_id))

    assert status == DataSubjectRequestStatus.DONE.value
    async with session_scope() as session:
        kept = await session.get(TriggerCapture, capture_id)
        assert kept is not None
        assert kept.started_by_user_id is None
        assert kept.state == "listening"


@pytest.mark.usefixtures("client")
@pytest.mark.parametrize("erase_setter", [True, False], ids=["setter", "other-account"])
async def test_should_clear_erased_maintenance_setter_and_preserve_active_maintenance(erase_setter):
    setter_id = await create_user("maintenance-setter", superuser=True)
    admin_id = await create_user("maintenance-erase-admin", superuser=True)
    subject_id = setter_id if erase_setter else await create_user("maintenance-erase-other")
    async with session_scope() as session:
        await set_maintenance(session, enabled=True, reason="Database backup", actor_id=setter_id)
        before = await maintenance_status(session)
        assert before.set_by == setter_id

    assert await run_request(await _request_and_approve(subject_id, admin_id)) == DataSubjectRequestStatus.DONE.value

    async with session_scope() as session:
        assert await session.get(User, subject_id) is None
        after = await maintenance_status(session)
        assert after.maintenance is True
        assert after.set_by == (None if erase_setter else setter_id)
        assert after.reason == before.reason
        assert after.set_at == before.set_at


@pytest.mark.usefixtures("client")
async def test_should_clear_the_builder_as_author_of_a_colleagues_flow_version():
    seeded = await seed_builder()
    admin_id = await create_user("dsr-admin", superuser=True)
    async with session_scope() as session:
        version = FlowVersion(
            flow_id=seeded.colleague_flow_id,
            user_id=seeded.colleague_id,
            saved_by_user_id=seeded.user_id,
            data={},
            version_number=1,
        )
        session.add(version)
        await session.commit()
        version_id = version.id

    status = await run_request(await _request_and_approve(seeded.user_id, admin_id))

    assert status == DataSubjectRequestStatus.DONE.value
    async with session_scope() as session:
        kept = await session.get(FlowVersion, version_id)
        assert kept is not None
        assert kept.user_id == seeded.colleague_id
        assert kept.saved_by_user_id is None


@pytest.mark.usefixtures("client")
async def test_should_redact_audit_rows_and_record_dsar_events_when_builder_is_erased():
    seeded = await seed_builder("joana")
    admin_id = await create_user("dsr-admin-2", superuser=True)

    request_id = await _request_and_approve(seeded.user_id, admin_id)
    await run_request(request_id)

    async with session_scope() as session:
        rows = (await session.exec(select(AuthzAuditLog).where(AuthzAuditLog.actor_id == seeded.user_id))).all()
        assert rows
        for row in rows:
            assert row.user_id is None
            assert "username" not in (row.details or {})
            assert "client_ip" not in (row.details or {})
        actions = set(
            (await session.exec(select(AuthzAuditLog.action).where(AuthzAuditLog.resource_id == request_id))).all()
        )
        assert {"dsar:request", "dsar:approve", "dsar:erase"} <= actions
        request = await session.get(DataSubjectRequest, request_id)
        assert request.subject_label is not None
        assert request.pending_paths is None
        assert request.counts["flows"] >= 1


@pytest.mark.usefixtures("client")
async def test_should_resume_and_finish_when_a_step_fails_once(monkeypatch):
    seeded = await seed_builder("pedro-b")
    admin_id = await create_user("dsr-admin-3", superuser=True)
    request_id = await _request_and_approve(seeded.user_id, admin_id)
    from langflow.services.data_subjects import engine

    calls = {"n": 0}
    original = engine.run_storage_item

    async def _flaky(item):
        calls["n"] += 1
        if calls["n"] == 1:
            msg = "storage briefly unavailable"
            raise OSError(msg)
        await original(item)

    monkeypatch.setattr(engine, "run_storage_item", _flaky)

    first = await run_request(request_id)
    async with session_scope() as session:
        request = await session.get(DataSubjectRequest, request_id)
        assert first == DataSubjectRequestStatus.ERASING.value
        assert request.error["code"] == "OSError"
        assert "storage briefly" not in str(request.error)
        request.error = {**request.error, "retry_at": None}
        session.add(request)

    second = await run_request(request_id)

    assert second == DataSubjectRequestStatus.DONE.value
    async with session_scope() as session:
        assert await session.get(User, seeded.user_id) is None


@pytest.mark.usefixtures("client")
async def test_should_refuse_to_erase_the_last_active_superuser():
    async with session_scope() as session:
        for user in (await session.exec(select(User).where(col(User.is_superuser).is_(True)))).all():
            user.is_active = False
            session.add(user)
    lone_admin = await create_user("lone-admin", superuser=True)

    async with session_scope() as session:
        user = await session.get(User, lone_admin)
        request, _ = await create_builder_request(
            session, subject=user, requested_by=lone_admin, source=DataSubjectRequestSource.SELF
        )
        with pytest.raises(LastAdministratorError):
            await approve(session, request, uuid4())


@pytest.mark.usefixtures("client")
async def test_should_reuse_the_open_request_when_the_same_builder_asks_twice():
    uid = await create_user("twice")
    async with session_scope() as session:
        user = await session.get(User, uid)
        first, created_first = await create_builder_request(
            session, subject=user, requested_by=uid, source=DataSubjectRequestSource.SELF
        )
        second, created_second = await create_builder_request(
            session, subject=user, requested_by=uid, source=DataSubjectRequestSource.SELF
        )

    assert (created_first, created_second) == (True, False)
    assert first.id == second.id


@pytest.mark.usefixtures("client")
async def test_should_only_let_the_requester_withdraw_a_pending_request():
    uid = await create_user("withdrawer")
    other = await create_user("someone-else")
    async with session_scope() as session:
        user = await session.get(User, uid)
        request, _ = await create_builder_request(
            session, subject=user, requested_by=uid, source=DataSubjectRequestSource.SELF
        )
        with pytest.raises(InvalidTransitionError):
            await withdraw(session, request, other)
        await withdraw(session, request, uid)

        assert request.status == DataSubjectRequestStatus.WITHDRAWN.value
        assert request.subject_label is not None
        with pytest.raises(InvalidTransitionError):
            await refuse(session, request, other, "too late")


@pytest.mark.usefixtures("client")
@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("actor_matches_subject", [False, True])
async def test_should_clear_erased_maintenance_actor_without_changing_instance_state(enabled, actor_matches_subject):
    from langflow.services.database.models.maintenance import MAINTENANCE_ID, MaintenanceState
    from langflow.services.maintenance.state import set_maintenance

    subject_id = await create_user("maintenance-subject", superuser=True)
    admin_id = await create_user("maintenance-approver", superuser=True)
    actor_id = subject_id if actor_matches_subject else admin_id
    async with session_scope() as session:
        await set_maintenance(session, enabled=enabled, reason="Upgrade rehearsal", actor_id=actor_id)
        state = await session.get(MaintenanceState, MAINTENANCE_ID, populate_existing=True)
        retained_state = state.model_dump(exclude={"set_by"})

    status = await run_request(await _request_and_approve(subject_id, admin_id))

    assert status == DataSubjectRequestStatus.DONE.value
    async with session_scope() as session:
        assert await session.get(User, subject_id) is None
        assert await session.get(User, admin_id) is not None
        state = await session.get(MaintenanceState, MAINTENANCE_ID)
        assert state is not None
        assert state.set_by == (None if actor_matches_subject else admin_id)
        assert state.model_dump(exclude={"set_by"}) == retained_state


@pytest.mark.usefixtures("client")
async def test_should_keep_a_replacement_maintenance_actor():
    from langflow.services.data_subjects.builder_account_steps import BUILDER_ACCOUNT_STEPS
    from langflow.services.data_subjects.context import EraseContext
    from langflow.services.database.models.maintenance import MAINTENANCE_ID, MaintenanceState
    from langflow.services.deps import get_db_service
    from langflow.services.maintenance.state import set_maintenance
    from sqlalchemy import event, update

    subject_id = await create_user("maintenance-race-subject")
    replacement_id = await create_user("maintenance-race-admin", superuser=True)
    async with session_scope() as session:
        await set_maintenance(session, enabled=True, reason="Upgrade rehearsal", actor_id=subject_id)

    replaced = False

    def replace_actor_before_scrub(connection, _cursor, statement, _parameters, _context, _executemany):
        nonlocal replaced
        if replaced or not statement.startswith("UPDATE maintenance_state SET set_by="):
            return
        replaced = True
        connection.execute(
            update(MaintenanceState).where(MaintenanceState.id == MAINTENANCE_ID).values(set_by=replacement_id)
        )

    engine = get_db_service().engine.sync_engine
    event.listen(engine, "before_cursor_execute", replace_actor_before_scrub)
    try:
        async with session_scope() as session:
            step = dict(BUILDER_ACCOUNT_STEPS)["maintenance_setter"]
            cleared = await step(session, EraseContext(request_id=uuid4(), subject_user_id=subject_id))
    finally:
        event.remove(engine, "before_cursor_execute", replace_actor_before_scrub)

    assert replaced
    assert cleared == 0
    async with session_scope() as session:
        state = await session.get(MaintenanceState, MAINTENANCE_ID)
        assert state is not None
        assert state.set_by == replacement_id
        assert state.enabled is True
        assert state.reason == "Upgrade rehearsal"
