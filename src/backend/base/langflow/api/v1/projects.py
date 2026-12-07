import asyncio
import random
import re
import warnings
from collections.abc import Sequence
from typing import Annotated, Any, cast
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Response, UploadFile, status
from fastapi.encoders import jsonable_encoder
from fastapi_pagination import Params
from fastapi_pagination.ext.sqlmodel import apaginate
from lfx.log.logger import logger
from lfx.projects import SlotDefinition, all_project_types, get_project_type
from lfx.projects.bindings import flow_revision
from lfx.projects.flow_slots import binding_slot
from lfx.services.mcp_composer.service import MCPComposerService
from lfx.utils.util_strings import escape_like_pattern
from pydantic import BaseModel, ConfigDict
from sqlalchemy import literal, null, or_, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import selectinload
from sqlmodel import col, select

from langflow.api.utils import (
    CurrentActiveUser,
    DbSession,
    DbSessionReadOnly,
    PageQuery,
    SizeQuery,
    cascade_delete_flow,
    custom_params,
)
from langflow.api.utils.flow_utils import begin_flow_deletion_transaction
from langflow.api.utils.mcp.flow_secrets import extract_and_strip_mcp_secrets, mcp_server_names, stage_mcp_secrets
from langflow.api.v1.auth_helpers import get_default_project_auth_settings, handle_auth_settings_update
from langflow.api.v1.flows import (
    _flow_read_for_caller,
    _handle_unique_constraint_error,
    _validate_catalog_policy_for_write,
)
from langflow.api.v1.flows_helpers import _new_flow, _save_flow_to_fs, _update_existing_flow
from langflow.api.v1.mappers.deployments.sync import (
    retry_flow_operation_on_deployment_guard,
    retry_project_operation_on_deployment_guard,
)
from langflow.api.v1.mcp_projects import register_project_with_composer
from langflow.api.v1.projects_files import download_project_flows, upload_project_flows
from langflow.api.v1.projects_mcp_helpers import (
    delete_project_mcp_registration,
    handle_mcp_server_rename,
    reconcile_mcp_server_for_auth_update,
    register_mcp_servers_for_project,
    stop_deleted_project_composer,
)
from langflow.api.v1.schemas.deployment_snapshot import (
    DeploymentSnapshot,
    DeploymentSnapshotFlow,
    DeploymentSnapshotProject,
    DeploymentSnapshotRequiredConnection,
    DeploymentSnapshotRequiredMcpProject,
    DeploymentSnapshotRequiredModel,
    DeploymentSnapshotRequiredVariable,
)
from langflow.api.v1.schemas.replacement_operations import (
    ProjectReplacementRequest,
    ProjectReplacementResult,
)
from langflow.api.v2.mcp import mcp_stdio_restricted_for_user
from langflow.initial_setup.constants import ASSISTANT_FOLDER_NAME, STARTER_FOLDER_NAME
from langflow.services.audit import vocabulary as audit_vocab
from langflow.services.audit.operations import (
    audited_permission,
    audited_route,
    current_operation,
    describe_project_body,
    mark_committed,
    stage_flow_succeeded,
    stage_project_succeeded,
)
from langflow.services.audit.writer import batch_audit_events, flush_audit_event_batch
from langflow.services.auth.context import current_auth_is_restricted_api_key
from langflow.services.auth.mcp_encryption import encrypt_auth_settings
from langflow.services.authorization import (
    FlowAction,
    ProjectAction,
    ensure_flow_permission,
    ensure_flows_permission,
    ensure_project_permission,
    filter_visible_resources,
    resource_visible_in_scope,
    restrict_to_owned_or_visible_scope,
    visible_scope_prefilter,
)
from langflow.services.authorization.fetch import (
    authorized_or_owner_scoped,
    deny_to_404,
    deny_to_404_unless_readable,
)
from langflow.services.authorization.utils import _resolve_authz_domain
from langflow.services.creation_hooks import (
    ERROR_CODE_HEADER,
    RESOURCE_PROJECT,
    PreCreationContext,
    enforce_pre_creation,
)
from langflow.services.database.lock_retry import (
    is_database_lock_error,
    run_with_lock_retry,
    sanitize_database_error,
)
from langflow.services.database.models.api_key.policy import ApiKeyIssuanceDeniedError
from langflow.services.database.models.audit_event.model import AuditEvent
from langflow.services.database.models.deployment.exceptions import (
    araise_if_deployment_guard_error_or_skip,
    remap_flow_guard_for_project_delete,
)
from langflow.services.database.models.deployment.guards import check_project_has_deployments
from langflow.services.database.models.deployment.orm_guards import ensure_flow_moves_allowed
from langflow.services.database.models.flow.model import Flow, FlowRead, is_virtual_flow_id
from langflow.services.database.models.folder.config_writer import ProjectConfigWrite, config_from_request
from langflow.services.database.models.folder.constants import DEFAULT_FOLDER_NAME
from langflow.services.database.models.folder.model import (
    Folder,
    FolderCreate,
    FolderListRead,
    FolderRead,
    FolderReadWithFlows,
    FolderSaveRead,
    FolderUpdate,
)
from langflow.services.database.models.folder.pagination_model import FolderWithPaginatedFlows
from langflow.services.database.models.folder.utils import validate_project_type, write_project_config_to_flows
from langflow.services.database.models.project_replacement_operation import ProjectReplacementOperation
from langflow.services.database.models.user.model import User
from langflow.services.deletion_hooks import DeletionContext, run_post_deletion_after_commit, run_pre_deletion_hooks
from langflow.services.deployment_artifacts import (
    EmptyProjectArtifactError,
    ProjectArtifactError,
    ProjectArtifactLimitError,
    ProjectArtifactNotFoundError,
    build_project_deployment_snapshot,
)
from langflow.services.deps import (
    get_authorization_service,
    get_catalog_policy_service,
    get_service,
    get_settings_service,
    get_storage_service,
)
from langflow.services.evaluations.cleanup import delete_project_evaluations
from langflow.services.replacement_hooks import (
    ReplacementCommittedContext,
    ReplacementContext,
    registered_replacement_committed_hooks,
    run_replacement_committed_hooks,
    run_replacement_hooks,
)
from langflow.services.schema import ServiceType
from langflow.services.storage.service import StorageService
from langflow.services.triggers.reconciliation import reconcile_flow_triggers_safely
from langflow.utils.canonical_json import canonical_json_digest

router = APIRouter(prefix="/projects", tags=["Projects"])

PROJECT_READ_FAILED = "Could not read the project."
PROJECT_CREATE_FAILED = "Could not create the project."
PROJECT_UPDATE_FAILED = "Could not update the project."
PROJECT_SAVE_FAILED = "Could not save the project."
PROJECT_DELETE_FAILED = "Could not delete the project."
PROJECT_DELETE_BUSY = "The database is busy. Please retry the request."
PROJECT_WRITE_DENIED_DETAIL = "You don't have permission to edit this project."
PROJECT_DELETE_DENIED_DETAIL = "You don't have permission to delete this project."
_REPLACEMENT_MAX_ATTEMPTS = 3
# Retain only the newest N replacement receipts per project so the table does
# not grow without bound; older receipts are pruned in the same transaction
# that commits a new one. Mirrors the per-flow cap in flow_version/crud.py.
_MAX_REPLACEMENT_RECEIPTS_PER_PROJECT = 10
REPLACEMENT_OPERATION_NOT_FOUND = "Replacement operation not found"
_DEPLOYMENT_PROJECT_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
# Machine-readable error codes for the replacement endpoints, carried on the
# X-Langflow-Error-Code response header — the convention creation_hooks.py and
# users.py already use — alongside the unchanged plain-text `detail`.
_REPLACEMENT_PROJECT_NOT_FOUND_CODE = "replacement_project_not_found"
_REPLACEMENT_RECEIPT_EXPIRED_CODE = "replacement_receipt_expired"
REPLACEMENT_RECEIPT_EXPIRED_DETAIL = "Replacement receipt has expired"

# Backwards-compatible local alias; the implementation now lives in lfx.utils.util_strings so the
# same LIKE-escaping is shared across the API endpoints + the tracing repository.
_escape_like = escape_like_pattern


def _record_flow_moves(
    moved: dict[UUID, tuple[UUID | None, UUID]],
    rows: Sequence[tuple[UUID, UUID | None]],
    after_id: UUID,
) -> None:
    """Note where each Flow is being moved to, keeping the folder it started in.

    One request can write the same Flow twice — a component is both excluded
    from ``flows`` and listed in ``components`` — and the second pass reads a
    ``folder_id`` the first UPDATE already changed. Keeping the first ``before``
    is what stops a Flow that ends up where it started from being recorded as
    moved, and a Flow that really moved from reporting the wrong origin.
    """
    for flow_id, folder_id in rows:
        before_id = moved[flow_id][0] if flow_id in moved else folder_id
        moved[flow_id] = (before_id, after_id)


async def _stage_flow_moves(session: DbSession, moved: dict[UUID, tuple[UUID | None, UUID]]) -> None:
    """Record, on each Flow, a move a Project write performed.

    A Flow's own history has to read the same whichever route moved it, so a
    membership change made through a Project write stages the same Flow event
    ``PATCH /flows/{id}`` stages for the same move.
    """
    changed = {flow_id: pair for flow_id, pair in moved.items() if pair[0] != pair[1]}
    if current_operation() is None or not changed:
        return
    names = dict(
        (await session.exec(select(Flow.id, Flow.name).where(Flow.id.in_(list(changed))))).all()  # type: ignore[attr-defined]
    )
    for flow_id, (before_id, after_id) in changed.items():
        await stage_flow_succeeded(
            session,
            action=audit_vocab.FLOW_WRITE,
            operation=audit_vocab.AuditOperation.PATCH,
            flow_id=flow_id,
            flow_name=names.get(flow_id),
            written_fields=["folder_id"],
            project_before=before_id,
            project_after=after_id,
        )


async def _write_config_through(
    session: DbSession,
    project: Folder,
    *,
    current_user: User,
    previous_config: dict | None = None,
    creating: bool = False,
) -> ProjectConfigWrite:
    """Apply the project's form to its flows, and keep any file-backed copy in step.

    A flow with an ``fs_path`` is also a file on disk, and that file is what lfx loads. Leaving
    it behind would defeat the point of writing through at all.
    """
    changed = await write_project_config_to_flows(
        session, project, current_user=current_user, previous_config=previous_config, creating=creating
    )
    if changed.flows:
        if project.user_id is None:
            raise HTTPException(422, "The project has no owner and cannot save its flows.")
        storage_service = get_storage_service()
        for flow in changed.flows:
            await _save_flow_to_fs(flow, project.user_id, storage_service)
    return changed


async def _new_project(
    *,
    session: DbSession,
    project: FolderCreate,
    current_user: User,
    project_id: UUID | None = None,
    fail_on_name_conflict: bool = False,
    owns_transaction: bool = True,
) -> FolderRead:
    """Create a project (folder), optionally at a caller-specified id (PUT upsert).

    Mirrors ``_new_flow``:
    - ``project_id`` overrides the ``uuid4`` default when provided so a project can be
      synced across instances under the same UUID.
    - ``fail_on_name_conflict`` skips the auto-rename dedup loop so a name collision fails
      loud via the ``(user_id, name)`` unique constraint (mapped to 409 by the caller) instead
      of silently appending ``" (N)"``.

    Runs the same MCP server auto-registration + AUTO_LOGIN apikey auth + flow-move side
    effects as ``POST /projects/``. Raises on unique-constraint / deployment-guard errors;
    callers map those to HTTP status.

    ``owns_transaction=False`` is for callers that make further writes in the same transaction
    and must be able to roll the project back with them: the MCP registration (this helper's
    only commit) then flushes instead of committing.

    ``current_user`` (the full ``User``) is required because the MCP registration and flow-move
    side effects operate on the owning user, not just their id.

    Runs the ``project`` pre-creation hooks first, so an enterprise plugin can refuse the
    creation before anything is written (403 with the denial contract). Both routes that
    reach this helper — ``POST /projects/`` and the create branch of ``PUT /projects/{id}``
    — re-raise ``HTTPException`` untouched, so the denial reaches the client verbatim.
    """
    await enforce_pre_creation(
        PreCreationContext(
            resource=RESOURCE_PROJECT,
            session=session,
            actor_user_id=current_user.id,
            workspace_id=getattr(project, "workspace_id", None),
            requested_name=project.name,
        )
    )

    new_project = Folder.model_validate(project, from_attributes=True)
    new_project.project_type = validate_project_type(new_project.project_type)
    new_project.project_config = config_from_request(new_project.project_config)
    new_project.user_id = current_user.id
    # Apply the stable id: an explicit ``project_id`` (PUT upsert) overrides the uuid4 default.
    if project_id is not None:
        new_project.id = project_id

    # POST auto-renames on a name collision; PUT (fail_on_name_conflict) skips the dedup so the
    # unique constraint fires and the caller can surface a 409. Dedup uses a LIKE scan over
    # existing project names (e.g. "MyProject", "MyProject (1)", "MyProject (2)") to find the
    # highest suffix and append N+1.
    if (
        not fail_on_name_conflict
        and (
            await session.exec(
                statement=select(Folder).where(Folder.name == new_project.name).where(Folder.user_id == current_user.id)
            )
        ).first()
    ):
        escaped_project_name = _escape_like(new_project.name)
        project_results = await session.exec(
            select(Folder).where(
                Folder.name.like(f"{escaped_project_name}%", escape="\\"),  # type: ignore[attr-defined]
                Folder.user_id == current_user.id,
            )
        )
        # No emptiness guard: session.exec() returns a ScalarResult, which is always truthy even
        # when it yields no rows. Iterating an empty result simply leaves project_numbers empty.
        project_numbers = []
        for name in (existing.name for existing in project_results):
            if "(" not in name:
                continue
            try:
                project_numbers.append(int(name.split("(")[-1].split(")")[0]))
            except ValueError:
                continue
        if project_numbers:
            new_project.name = f"{new_project.name} ({max(project_numbers) + 1})"
        else:
            new_project.name = f"{new_project.name} (1)"

    settings_service = get_settings_service()
    mcp_auth = get_default_project_auth_settings(settings_service.auth_settings, current_user)
    # Whether the API key below is something the caller asked for or something
    # this endpoint chose for them. It decides what happens if the deployment
    # refuses to issue one: a request is answered, a convenience is dropped.
    auth_was_chosen_for_caller = False

    if project.auth_settings:
        mcp_auth = project.auth_settings.copy()
        new_project.auth_settings = encrypt_auth_settings(mcp_auth)
    elif mcp_auth["auth_type"] == "apikey":
        auth_was_chosen_for_caller = True
        new_project.auth_settings = encrypt_auth_settings(mcp_auth)
        await logger.adebug(
            "Auto-enabled API key authentication for project %s (%s) to match MCP authentication requirements",
            new_project.name,
            new_project.id,
        )

    session.add(new_project)
    await session.flush()
    await session.refresh(new_project)

    # Auto-register MCP server for this project with configured default auth
    if settings_service.settings.add_projects_to_mcp_servers and not mcp_stdio_restricted_for_user(
        current_user, settings_service.settings
    ):
        try:
            await register_mcp_servers_for_project(
                new_project, mcp_auth, current_user, session, owns_transaction=owns_transaction
            )
        except ApiKeyIssuanceDeniedError as denial:
            if not auth_was_chosen_for_caller:
                raise HTTPException(status_code=403, detail=str(denial)) from denial
            # The caller never asked for a key. Create the project without the
            # MCP server rather than failing on a credential they did not
            # request and cannot be given.
            new_project.auth_settings = None
            await logger.awarning(
                "Skipped MCP auto-registration for project %s (%s): %s",
                new_project.name,
                new_project.id,
                denial,
            )

    flow_ids_for_sync = list(dict.fromkeys((project.flows_list or []) + (project.components_list or [])))
    authorized_flow_owner_ids: dict[UUID, UUID] = {}
    moved_flows: dict[UUID, tuple[UUID | None, UUID]] = {}

    async def _move_flows_into_project() -> None:
        moved_flows.clear()
        if project.components_list:
            component_flows = (
                await session.exec(
                    select(Flow.id, Flow.folder_id).where(
                        Flow.id.in_(project.components_list),  # type: ignore[attr-defined]
                        Flow.user_id == current_user.id,
                    )
                )
            ).all()
            authorized_flow_owner_ids.update((flow_id, current_user.id) for flow_id, _folder_id in component_flows)
            _record_flow_moves(moved_flows, component_flows, new_project.id)
            await ensure_flow_moves_allowed(
                session,
                flow_folder_pairs=list(component_flows),
                new_folder_id=new_project.id,
            )
            update_statement_components = (
                update(Flow)
                .where(Flow.id.in_(project.components_list), Flow.user_id == current_user.id)  # type: ignore[attr-defined]
                .values(folder_id=new_project.id, workspace_id=new_project.workspace_id)
            )
            await session.exec(update_statement_components)

        if project.flows_list:
            project_flows = (
                await session.exec(
                    select(Flow.id, Flow.folder_id).where(
                        Flow.id.in_(project.flows_list),  # type: ignore[attr-defined]
                        Flow.user_id == current_user.id,
                    )
                )
            ).all()
            authorized_flow_owner_ids.update((flow_id, current_user.id) for flow_id, _folder_id in project_flows)
            _record_flow_moves(moved_flows, project_flows, new_project.id)
            await ensure_flow_moves_allowed(
                session,
                flow_folder_pairs=list(project_flows),
                new_folder_id=new_project.id,
            )
            update_statement_flows = (
                update(Flow)
                .where(Flow.id.in_(project.flows_list), Flow.user_id == current_user.id)  # type: ignore[attr-defined]
                .values(folder_id=new_project.id, workspace_id=new_project.workspace_id)
            )
            await session.exec(update_statement_flows)

    if flow_ids_for_sync:
        await retry_flow_operation_on_deployment_guard(
            db=session,
            flow_owner_ids=authorized_flow_owner_ids,
            operation=_move_flows_into_project,
        )
    else:
        await _move_flows_into_project()

    await _stage_flow_moves(session, moved_flows)

    if current_operation() is not None:
        flows_after = dict(
            (await session.exec(select(Flow.id, Flow.name).where(Flow.folder_id == new_project.id))).all()
        )
        written = {"description": new_project.description} if "description" in project.model_fields_set else {}
        await stage_project_succeeded(
            session,
            action=audit_vocab.PROJECT_CREATE,
            operation=audit_vocab.AuditOperation.CREATE,
            project_id=new_project.id,
            project_name=new_project.name,
            flows_before={},
            flows_after=flows_after,
            **written,
        )

    flows_updated = await _write_config_through(session, new_project, current_user=current_user, creating=True)

    # Convert to FolderRead while session is still active to avoid detached instance errors
    saved = FolderSaveRead.model_validate(new_project, from_attributes=True)
    saved.flows_updated = len(flows_updated.flows)
    saved.fields_skipped = flows_updated.fields_skipped
    saved.flows_locked = flows_updated.flows_locked
    saved.restore_version_ids = flows_updated.restore_version_ids
    return saved


@router.post("/", response_model=FolderSaveRead, status_code=201)
@audited_route(
    audit_vocab.AuditResourceType.PROJECT,
    audit_vocab.PROJECT_CREATE,
    audit_vocab.AuditOperation.CREATE,
    describe=describe_project_body("project"),
)
async def create_project(
    *,
    session: DbSession,
    project: FolderCreate,
    current_user: CurrentActiveUser,
):
    await audited_permission(
        ensure_project_permission(
            current_user, ProjectAction.CREATE, workspace_id=getattr(project, "workspace_id", None)
        )
    )
    try:
        return await _new_project(
            session=session,
            project=project,
            current_user=current_user,
            # The flow moves and the audit event are staged in this transaction
            # after the project row, so the MCP registration must not commit it:
            # a guard that refuses a move has to take the project back with it.
            owns_transaction=False,
        )
    except HTTPException:
        # Re-raise HTTP exceptions (like 409 conflicts) without modification
        raise
    except Exception as e:
        await araise_if_deployment_guard_error_or_skip(
            e,
            log_message="op=create_project",
        )
        raise HTTPException(status_code=500, detail=sanitize_database_error(e, PROJECT_CREATE_FAILED)) from e


class ProjectStarterRead(BaseModel):
    name: str
    display_name: str
    description: str


class ProjectTypeRead(BaseModel):
    """A project type and the form the UI renders for it."""

    name: str
    display_name: str
    icon: str
    description: str
    allows_empty_project: bool = False
    exportable: bool = True
    panels: tuple[str, ...] = ()
    #: The form, keyed by field name, in the same shape as a component's template. The frontend
    #: renders it with the field renderer it already uses on the canvas.
    template: dict[str, dict]
    starters: tuple[ProjectStarterRead, ...] = ()


@router.post("/starters/{starter_name}", response_model=FolderRead, status_code=201)
async def create_project_starter(*, session: DbSession, current_user: CurrentActiveUser, starter_name: str):
    """Create an editable starter composition with fresh project/flow/snapshot identities."""
    from fastapi.concurrency import run_in_threadpool
    from lfx.projects.starters import build_research_starter

    from langflow.api.v1.project_compositions import composition_error, import_composition

    if starter_name != "research":
        raise HTTPException(404, "Project starter not found.")
    await ensure_project_permission(current_user, ProjectAction.CREATE)
    try:
        composition = await run_in_threadpool(build_research_starter)
        flows = await import_composition(session, current_user, composition)
        return await session.get(Folder, flows[0].folder_id)
    except (ValueError, KeyError, TypeError) as exc:
        raise composition_error(exc) from exc


# Declared before ``/{project_id}`` so "types" is not parsed as a project id.
@router.get("/types", response_model=list[ProjectTypeRead], status_code=200)
async def read_project_types(
    *,
    current_user: CurrentActiveUser,  # noqa: ARG001
):
    """The project types a project may be set to.

    Read straight out of the lfx registry. There is no database and no component cache behind
    this, so it answers before the component index is built.
    """
    from lfx.projects.starters import PROJECT_STARTERS

    return [
        ProjectTypeRead(
            name=project_type.name,
            display_name=project_type.display_name,
            icon=project_type.icon,
            description=project_type.description,
            allows_empty_project=project_type.allows_empty_project,
            exportable=project_type.exportable,
            panels=project_type.panels,
            template=project_type.to_template(),
            starters=tuple(
                ProjectStarterRead(**starter)
                for starter in PROJECT_STARTERS
                if starter["project_type"] == project_type.name
            ),
        )
        for project_type in all_project_types()
    ]


async def _owned_project(session: DbSession, current_user: User, project_id: UUID) -> Folder:
    project = (
        await session.exec(select(Folder).where(Folder.id == project_id, Folder.user_id == current_user.id))
    ).first()
    if project is None:
        raise HTTPException(404, "Project not found")
    await ensure_project_permission(
        current_user,
        ProjectAction.READ,
        project_id=project.id,
        project_user_id=project.user_id,
        workspace_id=project.workspace_id,
    )
    return project


async def _harness_project(session: DbSession, current_user: User, project_id: UUID) -> Folder:
    project = await _owned_project(session, current_user, project_id)
    if project.project_type != "agent-harness":
        raise HTTPException(422, "Choose an Agent Harness project.")
    return project


async def _binding_project(
    session: DbSession, current_user: User, project_id: UUID, field_name: str
) -> tuple[Folder, SlotDefinition]:
    """Authorize first, then resolve the contract declared on this project's field."""
    project = await _owned_project(session, current_user, project_id)
    try:
        slot = binding_slot(field_name, get_project_type(project.project_type))
        slot.binding_contract()
    except ValueError as exc:
        raise HTTPException(422, "Choose a supported project field for this flow binding.") from exc
    return project, slot


@router.get("/{project_id}/tool-definitions")
async def read_local_tool_definitions(*, session: DbSession, project_id: UUID, current_user: CurrentActiveUser):
    """Return authorized, statically validated local tool definitions for explicit review."""
    from lfx.projects.local_tools import local_tool_definition

    from langflow.services.database.models.folder.flow_bindings import flow_definitions, resolve_binding_flows

    await _harness_project(session, current_user, project_id)
    flows = (
        await session.exec(select(Flow).where(Flow.folder_id == project_id, col(Flow.is_component).is_(False)))
    ).all()
    definitions = []
    for flow in flows:
        try:
            sources = await resolve_binding_flows(session, current_user, flow)
            definition = local_tool_definition(flow_definitions([flow])[0], flow_definitions(sources.values()))
        except (ValueError, KeyError, TypeError, AttributeError, HTTPException):
            continue
        definitions.append(definition.model_dump(mode="json"))
    return sorted(definitions, key=lambda item: (item["name"], item["flow_id"]))


class FlowBaselineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    initial_value: str | None = None
    initial_config: dict | None = None


class FlowValidationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    data: dict


@router.post("/{project_id}/flow-baseline")
async def prepare_project_flow_baseline(
    *,
    session: DbSession,
    project_id: UUID,
    current_user: CurrentActiveUser,
    request: FlowBaselineRequest,
    field_name: str = "system_prompt",
):
    """Prepare a working template. Persist it through the normal authorized flow creation API."""
    project, slot = await _binding_project(session, current_user, project_id, field_name)
    if not slot.default_flow_ref:
        raise HTTPException(422, "This field does not yet provide a working baseline.")
    try:
        baseline = slot.build_baseline(request.initial_value, initial_config=request.initial_config)
    except ValueError as exc:
        raise HTTPException(
            422, slot.baseline_error_hint or "Check this field's settings before creating its flow."
        ) from exc
    baseline["data"]["harness_contract"] = {"slot": slot.name, "field_name": field_name}
    return {**baseline, "folder_id": str(project.id)}


@router.post("/{project_id}/flow-outputs/validate")
async def validate_project_flow_outputs(
    *,
    session: DbSession,
    project_id: UUID,
    current_user: CurrentActiveUser,
    request: FlowValidationRequest,
    field_name: str = "system_prompt",
):
    """Inspect an unsaved graph's contract, without running or persisting its code."""
    _, slot = await _binding_project(session, current_user, project_id, field_name)
    hint = slot.validation_hint or "Configure required inputs and connect a compatible terminal output."
    try:
        outputs = slot.binding_outputs(request.data)
    except (ValueError, TypeError, KeyError, AttributeError):
        # Saved code and arbitrary payload content must never leak through parser exceptions.
        return {
            "outputs": [],
            "valid": False,
            "reason": hint,
        }
    return {
        "outputs": outputs,
        "valid": bool(outputs),
        "reason": None if outputs else hint,
    }


@router.get("/{project_id}/flow-outputs")
async def read_project_flow_outputs(
    *,
    session: DbSession,
    project_id: UUID,
    current_user: CurrentActiveUser,
    field_name: str = "system_prompt",
):
    """List compatible local outputs without executing any saved component code."""
    project, slot = await _binding_project(session, current_user, project_id, field_name)
    flows = (
        await session.exec(
            select(Flow).where(
                Flow.folder_id == project_id, Flow.user_id == current_user.id, col(Flow.is_component).is_(False)
            )
        )
    ).all()
    flows = await filter_visible_resources(
        current_user,
        resource_type="flow",
        candidates=list(flows),
        domain_extractor=lambda flow: _resolve_authz_domain(project.workspace_id, flow.folder_id),
        owner_extractor=lambda flow: flow.user_id,
        act=FlowAction.READ,
    )
    candidates = []
    from lfx.projects.dependencies import binding_dependencies

    from langflow.services.database.models.folder.flow_bindings import flow_definitions, resolve_binding_flows

    for flow in flows:
        try:
            outputs = slot.binding_outputs(flow.data or {})
            if not outputs:
                continue
            revision = flow_revision(flow.data or {})
            sources = await resolve_binding_flows(session, current_user, flow)
            dependencies = binding_dependencies(str(flow.id), flow_definitions(sources.values()))
        except (ValueError, TypeError, KeyError, HTTPException):
            continue
        candidates.extend(
            {
                "flow_id": str(flow.id),
                "flow_name": flow.name,
                "revision": revision,
                **({"dependencies": [item.model_dump() for item in dependencies]} if dependencies else {}),
                **output,
            }
            for output in outputs
        )
    return sorted(
        candidates, key=lambda candidate: (candidate["flow_name"], candidate["node_id"], candidate["output_name"])
    )


@router.get("/", response_model=list[FolderListRead], status_code=200)
async def read_projects(
    *,
    session: DbSession,
    current_user: CurrentActiveUser,
):
    try:
        # Rows the caller owns outright. The legacy owner-scoped fallback also
        # surfaces null-owner projects (e.g. the starter project), but those must
        # be policy-checked rather than blanket-included: ``filter_visible_resources``
        # below treats a null owner as un-owned (its ``owner_extractor`` returns
        # None, which never equals a real user id) and routes them through
        # ``batch_enforce``. So the SQL prefilter union uses the owned-only clause
        # — a null-owner project is visible only when the plugin lists its id —
        # keeping both paths' null semantics identical (the name filter below is
        # then a convenience, not the thing preventing a null-owner leak).
        owned_clause = Folder.user_id == current_user.id
        # DB-layer authz prefilter: when a plugin returns the concrete set of
        # project ids the caller may read, widen the owner-scoped query to
        # (owned ⊕ visible) in SQL and skip the per-row in-memory filter below.
        # OSS pass-through returns None → owner-scoped query + filter unchanged.
        visibility_scope = await visible_scope_prefilter(current_user, resource_type="project", act=ProjectAction.READ)
        if visibility_scope is not None:
            stmt = restrict_to_owned_or_visible_scope(
                select(Folder),
                id_column=Folder.id,
                owner_clause=owned_clause,
                workspace_column=Folder.workspace_id,
                project_column=Folder.id,
                visibility=visibility_scope,
            )
        else:
            stmt = select(Folder).where(or_(owned_clause, Folder.user_id == None))  # noqa: E711
        projects = (await session.exec(stmt)).all()
        projects = [
            project for project in projects if not (project.name == STARTER_FOLDER_NAME and project.user_id is None)
        ]
        # When no DB prefilter is available (OSS pass-through), drop projects the
        # user can't read in memory. ``domain_extractor`` groups requests by
        # concrete project so each batch is evaluated against the same policy
        # tuple as the single-resource guard. When the prefilter is active the
        # SQL union is already authoritative — skip the per-row enforce to
        # avoid an N+1.
        if visibility_scope is None:
            projects = await filter_visible_resources(
                current_user,
                resource_type="project",
                candidates=list(projects),
                domain_extractor=lambda project: _resolve_authz_domain(project.workspace_id, project.id),
                owner_extractor=lambda project: project.user_id,
                act=ProjectAction.READ,
            )
        sorted_projects = sorted(projects, key=lambda x: x.name != DEFAULT_FOLDER_NAME)

        owner_ids = {project.user_id for project in sorted_projects if project.user_id is not None}
        owners_by_id: dict[str, str] = {}
        if owner_ids:
            owner_rows = (await session.exec(select(User.id, User.username).where(User.id.in_(owner_ids)))).all()
            owners_by_id = {str(owner_id): username for owner_id, username in owner_rows}

        # Convert while the session is active so owner-qualified project lists
        # do not trigger lazy loads after the request-scoped session closes.
        return [
            FolderListRead.model_validate(
                project,
                from_attributes=True,
                update={
                    "owner_username": owners_by_id.get(str(project.user_id)) if project.user_id is not None else None,
                    "is_owner": str(project.user_id) == str(current_user.id),
                },
            )
            for project in sorted_projects
        ]
    except Exception as e:
        raise HTTPException(status_code=500, detail=sanitize_database_error(e, PROJECT_READ_FAILED)) from e


async def _begin_deployment_snapshot_transaction(session: DbSessionReadOnly) -> None:
    """Start the snapshot transaction before the first serving-plane read."""
    if session.in_transaction():
        await session.rollback()
    bind = session.get_bind()
    dialect = getattr(getattr(bind, "dialect", None), "name", None)
    if dialect == "postgresql":
        await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    elif dialect == "sqlite":
        # SQLite's legacy transaction mode does not begin a read transaction
        # for a SELECT. Explicit BEGIN makes every query below observe one
        # stable database snapshot until the request-scoped session closes.
        await session.execute(text("BEGIN"))
    else:
        await session.begin()


@router.get(
    "/{project_id}/deployment-snapshot",
    status_code=200,
    responses={404: {"description": "Project not found"}, 413: {"description": "Snapshot is too large"}},
)
async def read_project_deployment_snapshot(
    *,
    session: DbSessionReadOnly,
    project_id: UUID,
    current_user: CurrentActiveUser,
    response: Response,
) -> DeploymentSnapshot:
    """Return one bounded, read-only, secret-safe serving snapshot."""
    await _begin_deployment_snapshot_transaction(session)
    try:
        snapshot = await build_project_deployment_snapshot(session, current_user, project_id)
    except HTTPException as exc:
        # Reuses the replacement endpoints' deny-to-404 + error-code convention
        # (_deny_to_404_with_code only attaches the code when this actually
        # remaps a 403 to 404; any other status passes through unchanged).
        raise _deny_to_404_with_code(exc, detail="Project not found", code="snapshot_project_not_found") from exc
    except ProjectArtifactNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
            headers={ERROR_CODE_HEADER: "snapshot_project_not_found"},
        ) from exc
    except ProjectArtifactLimitError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=str(exc),
            headers={ERROR_CODE_HEADER: "snapshot_too_large"},
        ) from exc
    except EmptyProjectArtifactError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
            headers={ERROR_CODE_HEADER: "snapshot_empty"},
        ) from exc
    except ProjectArtifactError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Project snapshot could not be captured safely",
            headers={ERROR_CODE_HEADER: "snapshot_unsafe"},
        ) from exc

    response.headers["Cache-Control"] = "no-store"
    return DeploymentSnapshot(
        project=DeploymentSnapshotProject(
            id=snapshot.project_id,
            name=snapshot.project_name,
            description=snapshot.project_description,
        ),
        flows=[
            DeploymentSnapshotFlow(
                id=flow.flow_id,
                name=flow.name,
                endpoint_name=flow.endpoint_name,
                description=flow.description,
                data=flow.data,
                is_component=flow.is_component,
                locked=flow.locked,
                mcp_enabled=flow.mcp_enabled,
                action_name=flow.action_name,
                action_description=flow.action_description,
                access_type=flow.access_type,
                flow_type=flow.flow_type,
                a2a_enabled=flow.a2a_enabled,
                a2a_card_overrides=flow.a2a_card_overrides,
                tags=flow.tags,
                icon=flow.icon,
                icon_bg_color=flow.icon_bg_color,
                gradient=flow.gradient,
            )
            for flow in snapshot.flows
        ],
        dependencies=snapshot.dependencies,
        required_variables=list(snapshot.required_variables),
        required_variable_declarations=[
            DeploymentSnapshotRequiredVariable(name=item.name, kind=item.kind)
            for item in snapshot.required_variable_declarations
        ],
        schema_version=snapshot.schema_version,
        required_connections=[
            DeploymentSnapshotRequiredConnection(
                provider=connection.provider,
                name=connection.name,
                scopes=list(connection.scopes),
            )
            for connection in snapshot.required_connections
        ],
        required_providers=list(snapshot.required_providers),
        required_models=[
            DeploymentSnapshotRequiredModel(
                provider=model.provider,
                name=model.name,
                model_type=model.model_type,
            )
            for model in snapshot.required_models
        ],
        unresolved_model_fields=snapshot.unresolved_model_fields,
        required_mcp_variables=list(snapshot.required_mcp_variables),
        required_mcp_projects=[
            DeploymentSnapshotRequiredMcpProject(server_name=project.server_name, project_id=project.project_id)
            for project in snapshot.required_mcp_projects
        ],
    )


@router.get("/{project_id}", response_model=FolderWithPaginatedFlows | FolderReadWithFlows, status_code=200)
async def read_project(
    *,
    session: DbSession,
    project_id: UUID,
    current_user: CurrentActiveUser,
    params: Annotated[Params | None, Depends(custom_params)],
    page: PageQuery = None,
    size: SizeQuery = None,
    is_component: bool = False,
    is_flow: bool = False,
    search: str = "",
):
    try:
        # Share-aware fetch: when an authorization plugin is
        # registered (``SUPPORTS_CROSS_USER_FETCH=True``) the project is
        # loaded by id alone and ``ensure_project_permission`` below decides
        # access. The OSS pass-through keeps the owner-scoped query so the
        # strict-pass-through stub cannot widen visibility.
        from langflow.services.deps import get_authorization_service

        authz = get_authorization_service()
        # Cross-user fetch only when both the plugin capability and the
        # ``AUTHZ_ENABLED`` flag are on — otherwise route guards are no-ops
        # and widening the lookup would expose foreign projects without any
        # policy check.
        share_aware = await authz.supports_cross_user_fetch() and await authz.is_enabled()
        is_paginated = page is not None and size is not None
        stmt = select(Folder).where(Folder.id == project_id)
        if not is_paginated:
            stmt = stmt.options(selectinload(Folder.flows))
        if not share_aware:
            stmt = stmt.where(Folder.user_id == current_user.id)
        project = (await session.exec(stmt)).first()
    except Exception as e:
        if "No result found" in str(e):
            raise HTTPException(status_code=404, detail="Project not found") from e
        raise HTTPException(status_code=500, detail=sanitize_database_error(e, PROJECT_READ_FAILED)) from e

    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    try:
        await ensure_project_permission(
            current_user,
            ProjectAction.READ,
            project_id=project_id,
            project_user_id=project.user_id,
            workspace_id=project.workspace_id,
        )
    except HTTPException as exc:
        raise deny_to_404(exc, detail="Project not found") from exc

    try:
        # When share-aware fetch is on and the project is not owned by the
        # caller (i.e. reached via a share grant), show all flows in the
        # project — the share grant on the project implies access to its
        # contents. Otherwise keep the existing owner-scoped flow filter.
        treat_as_shared = share_aware and (project.user_id != current_user.id or current_auth_is_restricted_api_key())

        # DB-layer authz prefilter for the project's flows. Only meaningful for
        # shared-project reads (owner reads are already owner-scoped and run no
        # per-flow enforce). A concrete list lets us constrain the paginated SQL
        # query / set-filter the eager-loaded collection to (owned ⊕ visible) and
        # skip the per-row enforce; None keeps the in-memory fallback. The flows
        # all live in this project, so a single project-scoped domain applies.
        visibility_scope = (
            await visible_scope_prefilter(
                current_user,
                resource_type="flow",
                domain=_resolve_authz_domain(project.workspace_id, project_id),
                act=FlowAction.READ,
            )
            if treat_as_shared
            else None
        )

        # Check if pagination is explicitly requested by the user (both page and size provided)
        if is_paginated:
            stmt = select(Flow).where(Flow.folder_id == project_id)
            if not treat_as_shared:
                stmt = stmt.where(Flow.user_id == current_user.id)
            elif visibility_scope is not None:
                # Shared project with a concrete prefilter: widen to
                # (owned ⊕ visible) at the DB layer so ``page.total`` reflects the
                # prefilter and no per-row enforce runs.
                stmt = restrict_to_owned_or_visible_scope(
                    stmt,
                    id_column=Flow.id,
                    owner_clause=Flow.user_id == current_user.id,
                    workspace_expression=null() if project.workspace_id is None else literal(project.workspace_id),
                    project_column=Flow.folder_id,
                    visibility=visibility_scope,
                )

            if Flow.updated_at is not None:
                stmt = stmt.order_by(Flow.updated_at.desc())  # type: ignore[attr-defined]
            if is_component:
                stmt = stmt.where(Flow.is_component == True)  # noqa: E712
            if is_flow:
                stmt = stmt.where(Flow.is_component == False)  # noqa: E712
            if search:
                _search = _escape_like(search)
                stmt = stmt.where(Flow.name.like(f"%{_search}%", escape="\\"))  # type: ignore[attr-defined]

            with warnings.catch_warnings():
                warnings.filterwarnings(
                    "ignore", category=DeprecationWarning, module=r"fastapi_pagination\.ext\.sqlalchemy"
                )
                paginated_flows = await apaginate(session, stmt, params=params)

            # Apply the same per-flow authz filter the non-paginated branch
            # uses so shared-project reads behave identically regardless of
            # page/size. Without this, a project READ grant would expose
            # every flow in the page even when finer-grained per-flow
            # policy (deny rules, lower-permission shares) should narrow
            # the result. OSS pass-through returns the input unchanged.
            # Only runs as the in-memory fallback: when a concrete prefilter is
            # available the SQL union above already narrowed the page (and
            # ``page.total``); this fallback path's ``page.total`` may overcount
            # when items are dropped — same caveat as ``read_flows``.
            if treat_as_shared and visibility_scope is None:
                paginated_flows.items = await filter_visible_resources(
                    current_user,
                    resource_type="flow",
                    candidates=list(paginated_flows.items),
                    domain_extractor=lambda flow: _resolve_authz_domain(project.workspace_id, flow.folder_id),
                    owner_extractor=lambda flow: flow.user_id,
                    act=FlowAction.READ,
                )

            paginated_flows.items = [_flow_read_for_caller(flow, current_user.id) for flow in paginated_flows.items]
            return FolderWithPaginatedFlows(folder=FolderRead.model_validate(project), flows=paginated_flows)

        # If no pagination requested, return flows visible to the caller.
        if treat_as_shared:
            # A project share grant implies access to the project itself, but
            # per-flow policy (deny rules, lower scopes) still applies. Without
            # this, ``list(project.flows)`` would leak every flow in the project
            # regardless of finer-grained policy engine rules the plugin may
            # have. OSS pass-through returns the input list unchanged, so this
            # has no effect on default OSS installs.
            if visibility_scope is not None:
                # Eager-loaded ``project.flows`` constrained to (owned ⊕ visible)
                # by set membership — the same union as the SQL prefilter, applied
                # in memory because the relationship is already materialized
                # (still no per-row enforce, so no N+1).
                visible_flows = [
                    flow
                    for flow in project.flows
                    if resource_visible_in_scope(
                        resource_id=flow.id,
                        workspace_id=project.workspace_id,
                        project_id=flow.folder_id,
                        project_is_personal=project.is_personal,
                        visibility=visibility_scope,
                        is_owner=flow.user_id == current_user.id,
                    )
                ]
            else:
                visible_flows = await filter_visible_resources(
                    current_user,
                    resource_type="flow",
                    candidates=list(project.flows),
                    domain_extractor=lambda flow: _resolve_authz_domain(project.workspace_id, flow.folder_id),
                    owner_extractor=lambda flow: flow.user_id,
                    act=FlowAction.READ,
                )
        else:
            visible_flows = [flow for flow in project.flows if flow.user_id == current_user.id]
        # Convert without assigning the filtered list back to the ORM
        # relationship. ``Folder.flows`` owns delete-orphan cascade; mutating it
        # in this GET handler would delete every hidden flow when the request
        # session commits.
        project_read = FolderReadWithFlows.model_validate(project, from_attributes=True)
        project_read.flows = [_flow_read_for_caller(flow, current_user.id) for flow in visible_flows]
        return project_read  # noqa: TRY300 - conversion must happen while the ORM session is active

    except Exception as e:
        raise HTTPException(status_code=500, detail=sanitize_database_error(e, PROJECT_READ_FAILED)) from e


def _replacement_request_digest(request_body: ProjectReplacementRequest) -> str:
    """Hash the normalized caller body before save helpers mutate graph data."""
    normalized = request_body.model_dump(mode="json", exclude_unset=True)
    # An omitted (or explicitly empty) dependency declaration means the same
    # thing as the historical request shape. Keep that digest byte-for-byte
    # compatible while binding any non-empty opaque manifest to the operation.
    if not request_body.dependencies:
        normalized.pop("dependencies", None)
    if request_body.variables is None:
        normalized.pop("variables", None)
    # Same for the optional hook carrier: absent and explicit null mean the same thing, so old digests stay unchanged.
    if request_body.execution_principal_id is None:
        normalized.pop("execution_principal_id", None)
    if not request_body.prepare_memory_bases:
        normalized.pop("prepare_memory_bases", None)
    try:
        return canonical_json_digest(normalized)
    except UnicodeEncodeError as exc:
        # A lone (unpaired) Unicode surrogate is a legal Python str, so it
        # passes pydantic validation, but it cannot be UTF-8 encoded -
        # canonical_json_digest's ``.encode()`` raises before this request
        # reaches any place that fails closed with a client-facing error. Map
        # it to the same 422 + error-code shape every other replacement
        # validation failure uses instead of letting it surface as an
        # unhandled 500.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Request contains invalid Unicode content",
            headers={ERROR_CODE_HEADER: "replacement_invalid_unicode"},
        ) from exc


def _is_deployment_project_slug(name: str) -> bool:
    return _DEPLOYMENT_PROJECT_SLUG_RE.fullmatch(name) is not None


def _deny_to_404_with_code(exc: HTTPException, *, detail: str, code: str) -> HTTPException:
    """Like ``deny_to_404``, but also attaches the machine-readable error-code header.

    A non-403 error passes through ``deny_to_404`` unchanged, so it must not be
    relabelled with a 404 code here either.
    """
    mapped = deny_to_404(exc, detail=detail)
    if mapped is exc:
        return mapped
    # Keep the permission-denial marker when returning 404 instead of 403.
    # The audit wrapper uses it to distinguish denied requests from failed mutations.
    mapped.headers = {**(mapped.headers or {}), ERROR_CODE_HEADER: code}
    return mapped


async def _lock_replacement_operation(session: DbSession, project_id: UUID) -> str:
    """Serialize concurrent replacements of the same project and start SQLite writes before reads.

    Keyed on the project id alone — not the operation id — so two concurrent
    creates of a not-yet-existing project under different operation ids still
    serialize instead of racing each other into the same row.
    """
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 1944042026))"),
            {"lock_key": f"project-replacement:{project_id}"},
        )
    elif dialect == "sqlite":
        # SQLite serializes writers database-wide. This no-op write obtains that
        # writer slot before the receipt lookup, including for a missing project.
        await session.exec(update(Folder).where(Folder.id == project_id).values(description=Folder.description))
    else:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail=f"Atomic project replacement is unsupported for database dialect '{dialect}'.",
            headers={ERROR_CODE_HEADER: "replacement_dialect_unsupported"},
        )
    return dialect


async def _lock_project_for_delete(session: DbSession, project_id: UUID) -> None:
    """On PostgreSQL, lock the project's Folder row before any flow is cascade-deleted.

    Replacement (``_lock_replacement_operation`` plus the Folder ``with_for_update()``
    load in ``_replace_project_operation_once``) locks the Folder row before its flow
    rows. Delete used to remove flows first and the Folder last — the opposite order —
    which can deadlock (40P01) against a concurrent replacement. Taking the Folder lock
    first here restores a single lock order across both operations. SQLite already
    serializes writers database-wide (see ``run_with_lock_retry``), so only PostgreSQL
    needs an explicit lock here.
    """
    if session.get_bind().dialect.name == "postgresql":
        await session.exec(select(Folder).where(Folder.id == project_id).with_for_update())


async def _authorize_replacement_receipt_project_only(
    *,
    current_user: User,
    project_id: UUID,
    project_user_id: UUID | None,
    workspace_id: UUID | None,
    project_action: ProjectAction,
    denied_detail: str,
    denied_error_code: str,
) -> None:
    """Authorize a receipt by project alone, for when its saved flows are unavailable.

    A tombstoned receipt (see ``_MAX_REPLACEMENT_RECEIPTS_PER_PROJECT`` pruning)
    has no ``result`` left to read flow ids from, so this only checks project-level
    permission - the same check ``_authorize_replacement_result`` does before its
    per-flow batch, using the caller's own ``project_id`` instead of one read back
    out of the (absent) result.
    """
    authorization_service = get_authorization_service()
    can_widen = await authorization_service.supports_cross_user_fetch() and await authorization_service.is_enabled()
    if not can_widen and project_user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=denied_detail,
            headers={ERROR_CODE_HEADER: denied_error_code},
        )
    try:
        await audited_permission(
            ensure_project_permission(
                current_user,
                project_action,
                project_id=project_id,
                project_user_id=project_user_id,
                workspace_id=workspace_id,
            ),
        )
    except HTTPException as exc:
        raise _deny_to_404_with_code(exc, detail=denied_detail, code=denied_error_code) from exc


async def _authorize_replacement_result(
    *,
    current_user: User,
    result: ProjectReplacementResult,
    project_user_id: UUID | None,
    workspace_id: UUID | None,
    project_action: ProjectAction,
    denied_detail: str,
    denied_error_code: str,
) -> None:
    """Authorize the saved projection, including full graph bodies in receipts."""
    if (audited := current_operation()) is not None:
        audited.identify(resource_name=result.project.name)
    await _authorize_replacement_receipt_project_only(
        current_user=current_user,
        project_id=result.project.id,
        project_user_id=project_user_id,
        workspace_id=workspace_id,
        project_action=project_action,
        denied_detail=denied_detail,
        denied_error_code=denied_error_code,
    )

    # Every flow in a replacement result shares the project owner and lives in
    # the project (enforced when the replacement was written), so one batched
    # enforce call covers the whole set.
    if result.flows:
        try:
            await ensure_flows_permission(
                current_user,
                FlowAction.READ,
                flow_ids=[flow.id for flow in result.flows],
                flow_user_id=project_user_id,
                workspace_id=workspace_id,
                folder_id=result.project.id,
            )
        except HTTPException as exc:
            raise _deny_to_404_with_code(exc, detail=denied_detail, code=denied_error_code) from exc


async def _read_replacement_receipt(
    *,
    session: DbSession | DbSessionReadOnly,
    project_id: UUID,
    operation_id: UUID,
) -> ProjectReplacementOperation | None:
    return (
        await session.exec(
            select(ProjectReplacementOperation).where(
                ProjectReplacementOperation.project_id == project_id,
                ProjectReplacementOperation.operation_id == operation_id,
            )
        )
    ).first()


@router.put(
    "/{project_id}/replacement-operations/{operation_id}",
    response_model=ProjectReplacementResult,
    status_code=status.HTTP_200_OK,
)
@audited_route(
    audit_vocab.AuditResourceType.PROJECT,
    audit_vocab.PROJECT_WRITE,
    audit_vocab.AuditOperation.REPLACE,
    resource_id_param="project_id",
    describe=describe_project_body("request_body"),
)
async def replace_project_operation(
    *,
    session: DbSession,
    project_id: UUID,
    operation_id: UUID,
    request_body: ProjectReplacementRequest,
    current_user: CurrentActiveUser,
    storage_service: Annotated[StorageService, Depends(get_storage_service)],
):
    """Replace a project's full flow set and persist an immutable retry receipt."""
    from langflow.services.deployment_artifacts.activation import activation_attempt

    if request_body.project_name is not None and (audited := current_operation()) is not None:
        audited.identify(
            action=audit_vocab.PROJECT_CREATE,
            operation=audit_vocab.AuditOperation.CREATE,
        )
    for attempt in range(_REPLACEMENT_MAX_ATTEMPTS):
        try:
            # Save helpers mutate the body. Each aborted transaction must start
            # from the original graph and its original receipt digest.
            async with activation_attempt(session):
                with batch_audit_events(session):
                    return await _replace_project_operation_once(
                        session=session,
                        project_id=project_id,
                        operation_id=operation_id,
                        request_body=request_body.model_copy(deep=True),
                        current_user=current_user,
                        storage_service=storage_service,
                    )
        except DBAPIError as exc:
            # Replacement locks the project's Folder row and then its existing
            # Flow rows (see the ``with_for_update()`` loads below). A concurrent
            # INSERT, or an UPDATE that moves a flow into this project, takes
            # FOR KEY SHARE on the Folder row via its FK check (PostgreSQL skips
            # that check on an ordinary content-only edit, since folder_id is
            # unchanged) and can deadlock against this lock order; retry the
            # entire transaction, never a partial save.
            is_deadlock = getattr(exc.orig, "sqlstate", None) == "40P01"
            retryable = is_deadlock or is_database_lock_error(exc)
            actor_in_session = isinstance(current_user, User) and current_user in session
            await session.rollback()
            if not retryable:
                await araise_if_deployment_guard_error_or_skip(
                    exc, log_message=f"op=replace_project_operation project_id={project_id}"
                )
                raise _handle_unique_constraint_error(exc, status_code=status.HTTP_409_CONFLICT) from exc
            if attempt == _REPLACEMENT_MAX_ATTEMPTS - 1:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="The database is busy. Please retry the request.",
                    headers={ERROR_CODE_HEADER: "replacement_retry_exhausted"},
                ) from exc
            if actor_in_session:
                await session.refresh(current_user)
            # Jitter on top of the linear backoff so concurrent retriers don't
            # keep re-colliding on the same lock in lockstep.
            await asyncio.sleep(0.05 * (attempt + 1) + random.uniform(0, 0.05))  # noqa: S311 - jitter, not crypto
    message = "Replacement retry budget exhausted"
    raise RuntimeError(message)


async def _replace_project_operation_once(
    *,
    session: DbSession,
    project_id: UUID,
    operation_id: UUID,
    request_body: ProjectReplacementRequest,
    current_user: User,
    storage_service: StorageService,
):
    """Apply one replacement attempt, committing its content and receipt together."""
    request_digest = _replacement_request_digest(request_body)
    activation_request = request_body.model_copy(deep=True)
    memory_base_cleanups = []
    newly_created_project: Folder | None = None
    try:
        dialect = await _lock_replacement_operation(session, project_id)

        receipt = await _read_replacement_receipt(
            session=session,
            project_id=project_id,
            operation_id=operation_id,
        )
        if receipt is not None:
            if receipt.result is None:
                # Pruned beyond _MAX_REPLACEMENT_RECEIPTS_PER_PROJECT: the row (and
                # its digest) survives as a tombstone so a retry can be told the
                # receipt is gone, but replaying it - even with a matching digest -
                # must never silently re-execute and overwrite newer content.
                await _authorize_replacement_receipt_project_only(
                    current_user=current_user,
                    project_id=project_id,
                    project_user_id=receipt.project_user_id,
                    workspace_id=receipt.workspace_id,
                    project_action=ProjectAction.WRITE,
                    denied_detail="Project not found",
                    denied_error_code=_REPLACEMENT_PROJECT_NOT_FOUND_CODE,
                )
                if (audited := current_operation()) is not None:
                    name = receipt.project_name
                    if name is None:
                        name = (
                            await session.exec(
                                select(Folder.name).where(
                                    Folder.id == project_id, Folder.user_id == receipt.project_user_id
                                )
                            )
                        ).first()
                    if name is None:
                        # The receipt can outlive the project. Reuse a committed
                        # audit name rather than the retry's caller-supplied name.
                        await logger.ainfo(
                            "Expired replacement receipt: looking up the project name in audit history "
                            "(project_id={}, operation_id={})",
                            project_id,
                            operation_id,
                        )
                        name = (
                            await session.exec(
                                select(AuditEvent.resource_name)
                                .where(
                                    AuditEvent.resource_type == audit_vocab.AuditResourceType.PROJECT.value,
                                    AuditEvent.resource_id == project_id,
                                    AuditEvent.user_id == receipt.project_user_id,
                                    AuditEvent.result == audit_vocab.AuditResult.SUCCEEDED.value,
                                    AuditEvent.resource_name.is_not(None),
                                )
                                .order_by(AuditEvent.timestamp.desc(), AuditEvent.id.desc())
                                .limit(1)
                            )
                        ).first()
                        if name is None:
                            await logger.awarning(
                                "Expired replacement receipt: no project name remains in audit history "
                                "(project_id={}, operation_id={})",
                                project_id,
                                operation_id,
                            )
                    # Clear the attempted name if retention removed the fallback.
                    audited.resource_name = name
                raise HTTPException(
                    status_code=status.HTTP_410_GONE,
                    detail=REPLACEMENT_RECEIPT_EXPIRED_DETAIL,
                    headers={ERROR_CODE_HEADER: _REPLACEMENT_RECEIPT_EXPIRED_CODE},
                )
            saved_result = ProjectReplacementResult.model_validate(receipt.result)
            await _authorize_replacement_result(
                current_user=current_user,
                result=saved_result,
                project_user_id=receipt.project_user_id,
                workspace_id=receipt.workspace_id,
                project_action=ProjectAction.WRITE,
                denied_detail="Project not found",
                denied_error_code=_REPLACEMENT_PROJECT_NOT_FOUND_CODE,
            )
            if receipt.request_digest != request_digest:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Operation ID already used with a different request",
                    headers={ERROR_CODE_HEADER: "replacement_operation_id_conflict"},
                )
            if registered_replacement_committed_hooks():
                # Nothing was written, but the project lock is still held. Release it before the hooks, which open
                # their own sessions (SQLite would otherwise refuse their writes). Without hooks nothing changes.
                await session.commit()
                mark_committed()
                await run_replacement_committed_hooks(
                    ReplacementCommittedContext(
                        current_user=current_user,
                        project_id=project_id,
                        project_user_id=receipt.project_user_id,
                        operation_id=operation_id,
                        request=activation_request,
                        flows_before=None,
                        flows_after={flow.id: flow.name for flow in saved_result.flows},
                        replayed=True,
                    )
                )
            return saved_result

        requested_ids = [flow.id for flow in request_body.flows]
        if len(set(requested_ids)) != len(requested_ids):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Flow ids must be unique",
                headers={ERROR_CODE_HEADER: "replacement_duplicate_flow_ids"},
            )

        # Load under the shared project guard. PostgreSQL uses the Folder row lock;
        # SQLite already holds its database-wide writer slot from the no-op UPDATE.
        authorization_service = get_authorization_service()
        can_widen_project_fetch = (
            await authorization_service.supports_cross_user_fetch() and await authorization_service.is_enabled()
        )
        project_query = select(Folder).where(Folder.id == project_id)
        if dialect == "postgresql":
            project_query = project_query.with_for_update()
        project = (await session.exec(project_query)).first()
        if project is not None and not can_widen_project_fetch and project.user_id != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Project not found",
                headers={ERROR_CODE_HEADER: _REPLACEMENT_PROJECT_NOT_FOUND_CODE},
            )

        if project is None:
            if request_body.project_name is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Project not found",
                    headers={ERROR_CODE_HEADER: _REPLACEMENT_PROJECT_NOT_FOUND_CODE},
                )
            if not _is_deployment_project_slug(request_body.project_name):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="project_name must be a lowercase deployment slug of at most 63 characters",
                    headers={ERROR_CODE_HEADER: "replacement_invalid_project_name"},
                )
            workspace_ids = {flow.workspace_id for flow in request_body.flows if flow.workspace_id is not None}
            if len(workspace_ids) > 1:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Flows span multiple workspaces",
                    headers={ERROR_CODE_HEADER: "replacement_flows_span_multiple_workspaces"},
                )
            workspace_id = next(iter(workspace_ids), None)
            await audited_permission(
                ensure_project_permission(current_user, ProjectAction.CREATE, workspace_id=workspace_id),
            )
            await enforce_pre_creation(
                PreCreationContext(
                    resource=RESOURCE_PROJECT,
                    session=session,
                    actor_user_id=current_user.id,
                    workspace_id=workspace_id,
                    requested_name=request_body.project_name,
                )
            )
            name_taken = (
                await session.exec(
                    select(Folder.id).where(
                        Folder.user_id == current_user.id,
                        Folder.name == request_body.project_name,
                    )
                )
            ).first()
            if name_taken is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Project name must be unique",
                    headers={ERROR_CODE_HEADER: "replacement_project_name_conflict"},
                )

            settings_service = get_settings_service()
            mcp_auth = get_default_project_auth_settings(settings_service.auth_settings, current_user)
            project_auth_settings = encrypt_auth_settings(mcp_auth) if mcp_auth["auth_type"] == "apikey" else None
            project = Folder(
                id=project_id,
                name=request_body.project_name,
                description=request_body.description,
                user_id=current_user.id,
                workspace_id=workspace_id,
                auth_settings=project_auth_settings,
            )
            session.add(project)
            await session.flush()
            newly_created_project = project
            if settings_service.settings.add_projects_to_mcp_servers and not mcp_stdio_restricted_for_user(
                current_user, settings_service.settings
            ):
                try:
                    await register_mcp_servers_for_project(
                        project,
                        mcp_auth,
                        current_user,
                        session,
                        raise_on_error=True,
                        owns_transaction=False,
                    )
                except ApiKeyIssuanceDeniedError as denial:
                    # A refused default key skips MCP registration without failing project creation.
                    project.auth_settings = None
                    await logger.awarning(
                        "Skipped MCP auto-registration for project %s (%s): %s",
                        project.name,
                        project.id,
                        denial,
                    )
        else:
            try:
                await audited_permission(
                    ensure_project_permission(
                        current_user,
                        ProjectAction.WRITE,
                        project_id=project_id,
                        project_user_id=project.user_id,
                        workspace_id=project.workspace_id,
                    ),
                    resource_name=project.name,
                )
            except HTTPException as exc:
                raise _deny_to_404_with_code(
                    exc, detail="Project not found", code=_REPLACEMENT_PROJECT_NOT_FOUND_CODE
                ) from exc
            if project.user_id is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Project not found",
                    headers={ERROR_CODE_HEADER: _REPLACEMENT_PROJECT_NOT_FOUND_CODE},
                )
            if request_body.project_name is not None:
                if not _is_deployment_project_slug(request_body.project_name):
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail="project_name must be a lowercase deployment slug of at most 63 characters",
                        headers={ERROR_CODE_HEADER: "replacement_invalid_project_name"},
                    )
                # `project_name` marks a restore/create operation. Do not adopt
                # a project that reappeared after the Editor observed it gone:
                # it may belong to an external recreation with the same UUID
                # and name. Receipt replay was checked above, so an exact retry
                # of a successful create still returns its original result.
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Project already exists",
                    headers={ERROR_CODE_HEADER: "replacement_project_already_exists"},
                )
            if not _is_deployment_project_slug(project.name):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Project not found",
                    headers={ERROR_CODE_HEADER: _REPLACEMENT_PROJECT_NOT_FOUND_CODE},
                )
            workspace_id = project.workspace_id

        if project.user_id is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Project not found",
                headers={ERROR_CODE_HEADER: _REPLACEMENT_PROJECT_NOT_FOUND_CODE},
            )
        for flow in request_body.flows:
            if flow.folder_id is not None and flow.folder_id != project_id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Flow folder_id does not match project",
                    headers={ERROR_CODE_HEADER: "replacement_flow_folder_mismatch"},
                )
            if flow.workspace_id is not None and flow.workspace_id != project.workspace_id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Flow workspace_id does not match project",
                    headers={ERROR_CODE_HEADER: "replacement_flow_workspace_mismatch"},
                )
            flow.folder_id = project_id
            flow.workspace_id = project.workspace_id

        existing_flows_query = select(Flow).where(Flow.folder_id == project_id)
        if dialect == "postgresql":
            # Lock the project's current flow rows too, ordered by id for a
            # deterministic lock order. A concurrent insert or move into this
            # project already blocks on the Folder row lock above (the flow's
            # FK takes FOR KEY SHARE on folder, which conflicts with FOR
            # UPDATE); this closes the remaining gap — an ordinary edit of a
            # flow already in the project.
            existing_flows_query = existing_flows_query.order_by(Flow.id).with_for_update()
        existing_flows = list((await session.exec(existing_flows_query)).all())
        if any(flow.user_id != project.user_id for flow in existing_flows):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Project contains flows outside the project owner's scope",
                headers={ERROR_CODE_HEADER: "replacement_flows_outside_owner_scope"},
            )
        if any(flow.fs_path for flow in existing_flows) or any(flow.fs_path for flow in request_body.flows):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Atomic replacement does not support filesystem-backed flows",
                headers={ERROR_CODE_HEADER: "replacement_filesystem_flows_unsupported"},
            )

        existing_by_id = {flow.id: flow for flow in existing_flows}
        membership_before = {flow.id: flow.name for flow in existing_flows}
        requested_id_set = set(requested_ids)
        stale_flows = [flow for flow in existing_flows if flow.id not in requested_id_set]
        updated_flows = [existing_by_id[flow_id] for flow_id in requested_ids if flow_id in existing_by_id]
        original_endpoint_names = {flow.id: flow.endpoint_name for flow in updated_flows}
        # Captured before the temporary rename below so the locked-flow guard
        # diffs the request against the flow's real persisted name/endpoint,
        # not the interim `__lf_replace_...` placeholder (see its use in the
        # update loop further down).
        original_names_by_id = {flow.id: flow.name for flow in updated_flows}

        if requested_ids:
            other_flows = list((await session.exec(select(Flow).where(Flow.id.in_(requested_ids)))).all())
            if any(flow.id not in existing_by_id for flow in other_flows):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Flow id belongs to another project",
                    headers={ERROR_CODE_HEADER: "replacement_flow_belongs_to_another_project"},
                )

        # Every existing flow in this project shares the project owner (checked
        # above), so one batched enforce call covers the whole DELETE/WRITE set
        # instead of one plugin round-trip per flow.
        if stale_flows:
            try:
                await ensure_flows_permission(
                    current_user,
                    FlowAction.DELETE,
                    flow_ids=[flow.id for flow in stale_flows],
                    flow_user_id=project.user_id,
                    workspace_id=project.workspace_id,
                    folder_id=project_id,
                )
            except HTTPException as exc:
                raise _deny_to_404_with_code(
                    exc, detail="Project not found", code=_REPLACEMENT_PROJECT_NOT_FOUND_CODE
                ) from exc
        if updated_flows:
            try:
                await ensure_flows_permission(
                    current_user,
                    FlowAction.WRITE,
                    flow_ids=[flow.id for flow in updated_flows],
                    flow_user_id=project.user_id,
                    workspace_id=project.workspace_id,
                    folder_id=project_id,
                )
            except HTTPException as exc:
                raise _deny_to_404_with_code(
                    exc, detail="Project not found", code=_REPLACEMENT_PROJECT_NOT_FOUND_CODE
                ) from exc
        if any(flow.id not in existing_by_id for flow in request_body.flows):
            # A new flow has no owner yet, so there is no per-flow object to
            # batch against — and every new flow in this replacement lands in
            # the same project, so the CREATE decision is identical for all of
            # them. One check suffices.
            try:
                await ensure_flow_permission(
                    current_user,
                    FlowAction.CREATE,
                    workspace_id=project.workspace_id,
                    folder_id=project_id,
                    folder_user_id=project.user_id,
                )
            except HTTPException as exc:
                raise _deny_to_404_with_code(
                    exc, detail="Project not found", code=_REPLACEMENT_PROJECT_NOT_FOUND_CODE
                ) from exc

        flow_names = [flow.name for flow in request_body.flows]
        endpoint_names = [flow.endpoint_name for flow in request_body.flows if flow.endpoint_name]
        if len(set(flow_names)) != len(flow_names) or len(set(endpoint_names)) != len(endpoint_names):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Flow names and endpoint names must be unique",
                headers={ERROR_CODE_HEADER: "replacement_duplicate_flow_names"},
            )
        current_ids = [flow.id for flow in existing_flows]
        external_name_conflict = (
            (
                await session.exec(
                    select(Flow.id)
                    .where(Flow.user_id == project.user_id)
                    .where(Flow.name.in_(flow_names))
                    .where(Flow.id.not_in(current_ids))
                )
            ).first()
            if flow_names
            else None
        )
        external_endpoint_conflict = (
            (
                await session.exec(
                    select(Flow.id)
                    .where(Flow.user_id == project.user_id)
                    .where(Flow.endpoint_name.in_(endpoint_names))
                    .where(Flow.id.not_in(current_ids))
                )
            ).first()
            if endpoint_names
            else None
        )
        if external_name_conflict is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Flow name must be unique",
                headers={ERROR_CODE_HEADER: "replacement_flow_name_conflict"},
            )
        if external_endpoint_conflict is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Endpoint name must be unique",
                headers={ERROR_CODE_HEADER: "replacement_endpoint_name_conflict"},
            )

        catalog_policy_snapshot = get_catalog_policy_service().snapshot
        carried_secrets_by_id: dict[UUID, tuple[list[tuple[str, dict]], dict[str, str]]] = {}
        for flow in request_body.flows:
            carried, variables = extract_and_strip_mcp_secrets(flow.data, flow_id=flow.id)
            if variables and current_user.id != project.user_id:
                # MCP credentials are staged as the project owner's global
                # variables, which rotation would overwrite for every flow the
                # owner has. Only the owner may carry literal MCP secrets.
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Only the project owner can replace flows carrying literal MCP credentials",
                    headers={ERROR_CODE_HEADER: "replacement_mcp_secret_requires_owner"},
                )
            _validate_catalog_policy_for_write(flow.data, snapshot=catalog_policy_snapshot)
            carried_secrets_by_id[flow.id] = (carried, variables)

        project.description = request_body.description
        session.add(project)

        for stale_flow in stale_flows:
            if not await cascade_delete_flow(session, stale_flow.id, memory_base_cleanups=memory_base_cleanups):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Flow not found",
                    headers={ERROR_CODE_HEADER: "replacement_flow_not_found"},
                )

        # Free project-local names before applying the requested set, allowing a
        # replacement to swap names/endpoints without ever exposing the interim rows.
        temporary_suffix = uuid4().hex
        for existing_flow in updated_flows:
            existing_flow.name = f"__lf_replace_{temporary_suffix}_{existing_flow.id.hex}"
            existing_flow.endpoint_name = f"lf_replace_{temporary_suffix}_{existing_flow.id.hex}"
            session.add(existing_flow)
        if updated_flows:
            await session.flush()

        result_flows: list[FlowRead] = []
        for flow in request_body.flows:
            carried, variables = carried_secrets_by_id[flow.id]
            existing_flow = existing_by_id.get(flow.id)
            if existing_flow is None:
                await stage_mcp_secrets(carried, variables, project.user_id, session)
                flow_read = await _new_flow(
                    session=session,
                    flow=flow,
                    user_id=project.user_id,
                    storage_service=storage_service,
                    flow_id=flow.id,
                    fail_on_endpoint_conflict=True,
                    fail_on_name_conflict=True,
                    validate_folder=True,
                    widen_for_authz=False,
                    propagate_unhandled_errors=True,
                    save_to_fs=False,
                    reconcile_triggers=False,
                    update_webhook=True,
                )
            else:
                if "endpoint_name" not in flow.model_fields_set:
                    flow.endpoint_name = original_endpoint_names[flow.id]
                await stage_mcp_secrets(
                    carried,
                    variables,
                    project.user_id,
                    session,
                    rotatable_servers=(
                        mcp_server_names(existing_flow.data) if current_user.id == project.user_id else None
                    ),
                )
                flow_read = await _update_existing_flow(
                    session=session,
                    existing_flow=existing_flow,
                    flow=flow,
                    current_user=current_user,
                    storage_service=storage_service,
                    save_to_fs=False,
                    reconcile_triggers=False,
                    preserve_explicit_nulls=True,
                    locked_flow_persisted_values={
                        "name": original_names_by_id[flow.id],
                        "endpoint_name": original_endpoint_names[flow.id],
                    },
                )

            await reconcile_flow_triggers_safely(
                session,
                flow_id=flow_read.id,
                owner_id=flow_read.user_id,
                flow_data=flow_read.data,
                # A database error here (lock timeout, deadlock) must reach the
                # whole-transaction retry in replace_project_operation, not be
                # swallowed as best-effort — see reconcile_flow_triggers_safely.
                reraise_database_errors=True,
            )
            result_flows.append(flow_read)

        from langflow.services.deployment_artifacts.activation import (
            guard_project_activation,
            mark_activation_committed,
        )

        await guard_project_activation(
            session=session,
            project=project,
            current_user=current_user,
            request=activation_request,
        )

        flows_after = {flow.id: flow.name for flow in result_flows}
        await run_replacement_hooks(
            ReplacementContext(
                session=session,
                current_user=current_user,
                project=project,
                created=newly_created_project is not None,
                request=activation_request,
                flows_before=membership_before,
                flows_after=flows_after,
            )
        )
        committed_context = ReplacementCommittedContext(
            current_user=current_user,
            project_id=project_id,
            project_user_id=project.user_id,
            operation_id=operation_id,
            request=activation_request,
            flows_before=membership_before,
            flows_after=flows_after,
            replayed=False,
        )

        result = ProjectReplacementResult(
            project=FolderRead.model_validate(project, from_attributes=True, update={"auth_settings": None}),
            flows=result_flows,
            dependencies=request_body.dependencies,
        )
        await _authorize_replacement_result(
            current_user=current_user,
            result=result,
            project_user_id=project.user_id,
            workspace_id=project.workspace_id,
            project_action=ProjectAction.READ,
            denied_detail="Project not found",
            denied_error_code=_REPLACEMENT_PROJECT_NOT_FOUND_CODE,
        )
        result_json = result.model_dump(mode="json")
        if result.dependencies is None:
            # Keep newly written no-dependency receipts compatible with the
            # historical JSON shape while the typed result remains backwards
            # compatible with old rows that have no field at all.
            result_json.pop("dependencies", None)
        receipt = ProjectReplacementOperation(
            project_id=project_id,
            operation_id=operation_id,
            request_digest=request_digest,
            result=result_json,
            project_user_id=project.user_id,
            workspace_id=project.workspace_id,
        )
        session.add(receipt)
        await session.flush()

        # Keep the newest receipts readable. For older receipts, clear the result
        # and keep the Project name, digest, owner and workspace. A retry returns
        # 410 and cannot overwrite newer content. Break timestamp ties by operation ID.
        #
        # Ranking (and therefore the offset boundary) includes the just-inserted
        # receipt like every other row - excluding it from the ranking itself
        # would shrink the "others" count by one and permanently under-prune by
        # one row. It is excluded only from the resulting tombstone set, as a
        # belt-and-suspenders guard: the newest row should never rank beyond the
        # offset, but nothing here must ever tombstone the receipt this same
        # transaction just committed.
        stale_receipt_ids = (
            await session.exec(
                select(ProjectReplacementOperation.operation_id)
                .where(ProjectReplacementOperation.project_id == project_id)
                .order_by(
                    ProjectReplacementOperation.created_at.desc(),
                    ProjectReplacementOperation.operation_id.desc(),
                )
                .offset(_MAX_REPLACEMENT_RECEIPTS_PER_PROJECT)
            )
        ).all()
        stale_receipt_ids = [stale_id for stale_id in stale_receipt_ids if stale_id != operation_id]
        if stale_receipt_ids:
            await session.exec(
                update(ProjectReplacementOperation)
                .where(
                    ProjectReplacementOperation.project_id == project_id,
                    ProjectReplacementOperation.operation_id.in_(stale_receipt_ids),
                    ProjectReplacementOperation.result.is_not(None),
                )
                .values(
                    project_name=ProjectReplacementOperation.result["project"]["name"].as_string(),
                    result=null(),
                )
            )

        for stale_flow in stale_flows:
            await stage_flow_succeeded(
                session,
                action=audit_vocab.FLOW_DELETE,
                operation=audit_vocab.AuditOperation.DELETE,
                flow_id=stale_flow.id,
                flow_name=membership_before[stale_flow.id],
                project_before=project_id,
            )
        await stage_project_succeeded(
            session,
            action=audit_vocab.PROJECT_CREATE if newly_created_project is not None else audit_vocab.PROJECT_WRITE,
            operation=(
                audit_vocab.AuditOperation.CREATE
                if newly_created_project is not None
                else audit_vocab.AuditOperation.REPLACE
            ),
            project_id=project_id,
            project_name=result.project.name,
            description=result.project.description,
            flows_before=membership_before,
            flows_after=flows_after,
        )
        await flush_audit_event_batch(session)
        await session.commit()
        mark_activation_committed()
        mark_committed()
    except (HTTPException, DBAPIError):
        raise
    except Exception as exc:
        # cascade_delete_flow wraps its database failure in RuntimeError.
        # Preserve that typed error for the whole-transaction retry boundary.
        if isinstance(exc.__cause__, DBAPIError):
            raise exc.__cause__ from None
        await araise_if_deployment_guard_error_or_skip(
            exc,
            log_message=f"op=replace_project_operation project_id={project_id}",
        )
        raise _handle_unique_constraint_error(exc, status_code=status.HTTP_409_CONFLICT) from exc

    # Post-commit side effects are best-effort: the replacement is already
    # durable at this point, so a cleanup/cache failure here must never
    # surface as an error to the caller (the except clauses above only ever
    # see failures that happened before commit).
    if memory_base_cleanups:
        from langflow.services.memory_base.flow_cleanup import finalize_flow_memory_base_cleanup

        try:
            await finalize_flow_memory_base_cleanup(memory_base_cleanups)
        except Exception:  # noqa: BLE001 - best-effort cleanup must never fail the response
            await logger.aexception("Memory Base cleanup failed after replacement commit for project %s", project_id)
    if newly_created_project is not None and get_settings_service().settings.add_projects_to_mcp_servers:
        from lfx.base.mcp.constants import MAX_MCP_SERVER_NAME_LENGTH
        from lfx.base.mcp.util import sanitize_mcp_name

        from langflow.api.v2.mcp import _clear_server_cache

        server_name = f"lf-{sanitize_mcp_name(newly_created_project.name)[: MAX_MCP_SERVER_NAME_LENGTH - 4]}"
        try:
            _clear_server_cache(server_name)
        except Exception:  # noqa: BLE001 - best-effort cache invalidation must never fail the response
            await logger.awarning(
                "Failed to clear MCP server cache for %s after replacement commit", server_name, exc_info=True
            )
    # Last, so a failing hook cannot skip the best-effort cleanup above. The replacement is durable; a failure here
    # answers an error and the caller's retry replays the receipt and runs the hooks again.
    await run_replacement_committed_hooks(committed_context)
    return result


@router.get(
    "/{project_id}/replacement-operations/{operation_id}",
    response_model=ProjectReplacementResult,
    status_code=status.HTTP_200_OK,
)
async def get_project_replacement_operation(
    *,
    session: DbSessionReadOnly,
    project_id: UUID,
    operation_id: UUID,
    current_user: CurrentActiveUser,
):
    """Read only a committed replacement receipt, even if live content changed."""
    receipt = await _read_replacement_receipt(
        session=session,
        project_id=project_id,
        operation_id=operation_id,
    )
    if receipt is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=REPLACEMENT_OPERATION_NOT_FOUND,
            headers={ERROR_CODE_HEADER: "replacement_operation_not_found"},
        )
    if receipt.result is None:
        # Pruned beyond _MAX_REPLACEMENT_RECEIPTS_PER_PROJECT: tombstoned, not gone
        # outright, so this still authorizes against the stored project identity
        # before telling the caller the content itself is no longer available.
        await _authorize_replacement_receipt_project_only(
            current_user=current_user,
            project_id=project_id,
            project_user_id=receipt.project_user_id,
            workspace_id=receipt.workspace_id,
            project_action=ProjectAction.READ,
            denied_detail=REPLACEMENT_OPERATION_NOT_FOUND,
            denied_error_code="replacement_operation_not_found",
        )
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail=REPLACEMENT_RECEIPT_EXPIRED_DETAIL,
            headers={ERROR_CODE_HEADER: _REPLACEMENT_RECEIPT_EXPIRED_CODE},
        )

    result = ProjectReplacementResult.model_validate(receipt.result)
    await _authorize_replacement_result(
        current_user=current_user,
        result=result,
        project_user_id=receipt.project_user_id,
        workspace_id=receipt.workspace_id,
        project_action=ProjectAction.READ,
        denied_detail=REPLACEMENT_OPERATION_NOT_FOUND,
        denied_error_code="replacement_operation_not_found",
    )
    return result


async def _apply_project_update(
    *,
    session: DbSession,
    existing_project: Folder,
    project: FolderUpdate,
    current_user: User,
    background_tasks: BackgroundTasks,
) -> FolderRead:
    """Apply an in-place project update, shared by PATCH and the PUT upsert update branch.

    A rename onto a name the owner already uses fails loud as 409 *before* the row is mutated.
    Relying on the ``(user_id, name)`` constraint instead does not work here: assigning the name
    dirties the ORM row, the next query autoflushes, and ``handle_mcp_server_rename``'s blanket
    ``except Exception`` swallows the resulting IntegrityError — leaving the session needing
    rollback so the later flush raises PendingRollbackError, which reached callers as a 500
    carrying the SQL statement and bound parameters.

    A concurrent rename that slips between that check and the flush still hits the constraint;
    both callers map it through _handle_unique_constraint_error, so it also surfaces as a 409.

    Raises on deployment-guard errors; callers map those to their own status.
    """
    if {"project_config", "project_type"} & project.model_fields_set:
        # Capture previous config only after acquiring the write transaction. The
        # no-op update provides the same serialization on SQLite as a row lock.
        try:
            await session.exec(update(Folder).where(col(Folder.id) == existing_project.id).values(id=Folder.id))
        except Exception as exc:
            if is_database_lock_error(exc):
                raise HTTPException(409, "The project changed during save. Reload and try again.") from exc
            raise
        await session.refresh(existing_project)
    if (
        project.name is not None
        and project.name != existing_project.name
        and existing_project.name == STARTER_FOLDER_NAME
        and existing_project.user_id is None
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"The system-managed '{STARTER_FOLDER_NAME}' project cannot be renamed.",
        )

    # Rename collision -> 409, checked before the mutation (see docstring). Scoped to the project
    # owner because the constraint is ``(user_id, name)``; the constraint still backstops a
    # concurrent rename that slips between this check and the flush.
    if project.name is not None and project.name != existing_project.name:
        name_taken = (
            await session.exec(
                select(Folder.id).where(
                    Folder.name == project.name,
                    Folder.user_id == existing_project.user_id,
                    Folder.id != existing_project.id,
                )
            )
        ).first()
        if name_taken is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Project name must be unique")

    # Flow rollup uses the project owner — a non-owner editing a shared
    # project must touch the owner's flows, not the actor's same-folder
    # flows (which would be empty for a non-owner anyway).
    project_owner_id = existing_project.user_id
    result = await session.exec(
        select(Flow.id, Flow.is_component).where(
            Flow.folder_id == existing_project.id, Flow.user_id == project_owner_id
        )
    )
    flows_and_components = result.all()

    project.flows = [flow_id for flow_id, is_component in flows_and_components if not is_component]
    project.components = [flow_id for flow_id, is_component in flows_and_components if is_component]

    # Track if MCP Composer needs to be started or stopped
    should_start_mcp_composer = False
    should_stop_mcp_composer = False
    new_auth_type: str | None = None
    auth_settings_updated = False

    # Check if auth_settings is being updated
    if "auth_settings" in project.model_fields_set:  # Check if auth_settings was explicitly provided
        auth_result = handle_auth_settings_update(
            existing_project=existing_project,
            new_auth_settings=project.auth_settings,
        )

        should_start_mcp_composer = auth_result["should_start_composer"]
        should_stop_mcp_composer = auth_result["should_stop_composer"]
        new_auth_type = auth_result["new_auth_type"]
        auth_settings_updated = True

    # Handle project rename and corresponding MCP server rename
    if project.name and project.name != existing_project.name:
        old_project_name = existing_project.name
        existing_project.name = project.name

        if get_settings_service().settings.add_projects_to_mcp_servers:
            await handle_mcp_server_rename(
                existing_project, old_project_name, project.name, current_user, session, owns_transaction=False
            )

    if project.description is not None:
        existing_project.description = project.description

    # An omitted project_type means "leave it alone". An explicit null is a value the caller
    # asked for, and the column is NOT NULL, so it cannot be honoured. Answering 200 for a
    # request that changed nothing is the same silent no-op this endpoint already avoids
    # elsewhere, and `validate_project_type` already refuses every other invalid value.
    if "project_type" in project.model_fields_set:
        if project.project_type is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="project_type must not be null.",
            )
        requested_type = validate_project_type(project.project_type)
        if requested_type != existing_project.project_type and existing_project.project_config:
            raise HTTPException(422, "Clear this project's configuration before changing its type.")
        existing_project.project_type = requested_type

    # project_config uses model_fields_set, not a None check: clearing the config and leaving
    # it untouched are different requests, and a None check cannot tell them apart.
    previous_config = existing_project.project_config
    if "project_config" in project.model_fields_set:
        existing_project.project_config = config_from_request(project.project_config, existing_project.project_config)

    if project.parent_id is not None:
        # Validate the supplied parent references a folder owned by the project owner, so
        # shared-project writes cannot create cross-owner folder hierarchies.
        parent = (
            await session.exec(select(Folder).where(Folder.id == project.parent_id, Folder.user_id == project_owner_id))
        ).first()
        if parent is None:
            raise HTTPException(status_code=404, detail="Parent project not found")
        existing_project.parent_id = project.parent_id

    session.add(existing_project)
    await session.flush()
    await session.refresh(existing_project)

    # Start MCP Composer if auth changed to OAuth
    if should_start_mcp_composer:
        await logger.adebug(
            "Auth settings changed to OAuth for project %s (%s), starting MCP Composer",
            existing_project.name,
            existing_project.id,
        )
        background_tasks.add_task(register_project_with_composer, existing_project)

    # Stop MCP Composer if auth changed FROM OAuth to something else
    elif should_stop_mcp_composer:
        await logger.ainfo(
            "Auth settings changed from OAuth for project %s (%s), stopping MCP Composer",
            existing_project.name,
            existing_project.id,
        )

        mcp_composer_service: MCPComposerService = cast(
            MCPComposerService, get_service(ServiceType.MCP_COMPOSER_SERVICE)
        )
        await mcp_composer_service.stop_project_composer(str(existing_project.id))

    # Sync MCP server config for apikey/none auth; OAuth is handled by MCP Composer above.
    if auth_settings_updated and new_auth_type in {"apikey", "none"}:
        try:
            await reconcile_mcp_server_for_auth_update(
                existing_project,
                new_auth_type,
                current_user,
                session,
                owns_transaction=False,
            )
        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001
            await logger.awarning(
                "Failed to reconcile MCP server config for project %s after auth update: %s",
                existing_project.id,
                e,
            )

    concat_project_components = project.components + project.flows

    # Both queries scope to the project owner. Every user gets their own folder named
    # DEFAULT_FOLDER_NAME (see get_or_create_default_folder), so an unscoped ``.first()`` can
    # return a *different* user's folder and this code would move the owner's excluded flows into
    # it, copying that stranger's workspace_id. get_default_folder_id() scopes the same lookup by
    # user_id; match it. If the owner has no default folder the move is skipped by the guard
    # below, which is the safe outcome.
    membership_before = dict(
        (
            await session.exec(
                select(Flow.id, Flow.name).where(
                    Flow.folder_id == existing_project.id, Flow.user_id == project_owner_id
                )
            )
        ).all()
    )
    flows_ids = list(membership_before)

    excluded_flows = list(set(flows_ids) - set(project.flows))

    my_collection_project = (
        await session.exec(select(Folder).where(Folder.name == DEFAULT_FOLDER_NAME, Folder.user_id == project_owner_id))
    ).first()
    flow_ids_for_sync = list(dict.fromkeys(excluded_flows + concat_project_components))
    authorized_flow_owner_ids: dict[UUID, UUID] = {}
    moved_flows: dict[UUID, tuple[UUID | None, UUID]] = {}

    async def _move_flows_for_project_update() -> None:
        moved_flows.clear()
        # Both SELECT and UPDATE must scope to the project owner — a
        # non-owner editing a shared project must touch the *owner's*
        # flows, not the actor's. The previous code filtered the SELECT
        # by ``current_user.id`` (returning zero rows for non-owners) but
        # then ran an UPDATE without any owner filter, so an id collision
        # would have moved cross-user flows without per-flow authz.
        # Scoping both statements to ``project_owner_id`` closes the gap.
        if my_collection_project:
            excluded_flow_rows = (
                await session.exec(
                    select(Flow.id, Flow.folder_id).where(
                        Flow.id.in_(excluded_flows),  # type: ignore[attr-defined]
                        Flow.user_id == project_owner_id,
                    )
                )
            ).all()
            authorized_flow_owner_ids.update((flow_id, project_owner_id) for flow_id, _folder_id in excluded_flow_rows)
            _record_flow_moves(moved_flows, excluded_flow_rows, my_collection_project.id)
            await ensure_flow_moves_allowed(
                session,
                flow_folder_pairs=list(excluded_flow_rows),
                new_folder_id=my_collection_project.id,
            )
            update_statement_my_collection = (
                update(Flow)
                .where(
                    Flow.id.in_(excluded_flows),  # type: ignore[attr-defined]
                    Flow.user_id == project_owner_id,
                )
                .values(folder_id=my_collection_project.id, workspace_id=my_collection_project.workspace_id)
            )
            await session.exec(update_statement_my_collection)

        if concat_project_components:
            component_flow_rows = (
                await session.exec(
                    select(Flow.id, Flow.folder_id).where(
                        Flow.id.in_(concat_project_components),  # type: ignore[attr-defined]
                        Flow.user_id == project_owner_id,
                    )
                )
            ).all()
            authorized_flow_owner_ids.update((flow_id, project_owner_id) for flow_id, _folder_id in component_flow_rows)
            _record_flow_moves(moved_flows, component_flow_rows, existing_project.id)
            await ensure_flow_moves_allowed(
                session,
                flow_folder_pairs=list(component_flow_rows),
                new_folder_id=existing_project.id,
            )
            update_statement_components = (
                update(Flow)
                .where(
                    Flow.id.in_(concat_project_components),  # type: ignore[attr-defined]
                    Flow.user_id == project_owner_id,
                )
                .values(folder_id=existing_project.id, workspace_id=existing_project.workspace_id)
            )
            await session.exec(update_statement_components)

    if flow_ids_for_sync:
        await retry_flow_operation_on_deployment_guard(
            db=session,
            flow_owner_ids=authorized_flow_owner_ids,
            operation=_move_flows_for_project_update,
        )
    else:
        await _move_flows_for_project_update()

    await _stage_flow_moves(session, moved_flows)

    membership: dict[str, Any] = {}
    if any(before_id != after_id for before_id, after_id in moved_flows.values()):
        membership_after = dict(
            (
                await session.exec(
                    select(Flow.id, Flow.name).where(
                        Flow.folder_id == existing_project.id, Flow.user_id == project_owner_id
                    )
                )
            ).all()
        )
        membership = {"flows_before": membership_before, "flows_after": membership_after}

    await stage_project_succeeded(
        session,
        action=audit_vocab.PROJECT_WRITE,
        operation=audit_vocab.AuditOperation.PATCH,
        project_id=existing_project.id,
        project_name=existing_project.name,
        **({"description": project.description} if project.description is not None else {}),
        **membership,
    )

    # Last, after the flow moves, so whatever set of flows the project ends this request with
    # is the set the form is written into.
    flows_updated = (
        await _write_config_through(
            session, existing_project, current_user=current_user, previous_config=previous_config
        )
        if "project_config" in project.model_fields_set
        else ProjectConfigWrite()
    )

    # Convert to FolderRead while session is still active to avoid detached instance errors
    saved = FolderSaveRead.model_validate(existing_project, from_attributes=True)
    saved.flows_updated = len(flows_updated.flows)
    saved.fields_skipped = flows_updated.fields_skipped
    saved.flows_locked = flows_updated.flows_locked
    saved.restore_version_ids = flows_updated.restore_version_ids
    return saved


def _folder_create_to_update(project: FolderCreate) -> FolderUpdate:
    """Map a ``FolderCreate`` (PUT upsert body) onto a ``FolderUpdate`` for the shared update core.

    Only fields explicitly set on the incoming body are carried over so the PUT update branch
    matches PATCH semantics (unset fields are left untouched). ``flows``/``components`` are not
    mapped because ``_apply_project_update`` recomputes them from the project's current DB
    contents; ``parent_id`` is not part of ``FolderCreate``.
    """
    # exclude_unset carries only fields explicitly set on the body; include restricts to the
    # fields FolderUpdate shares with FolderCreate (flows/components/parent_id handled per docstring).
    data = project.model_dump(
        include={"name", "description", "auth_settings", "project_type", "project_config"}, exclude_unset=True
    )
    return FolderUpdate(**data)


@router.patch("/{project_id}", response_model=FolderSaveRead, status_code=200)
@audited_route(
    audit_vocab.AuditResourceType.PROJECT,
    audit_vocab.PROJECT_WRITE,
    audit_vocab.AuditOperation.PATCH,
    resource_id_param="project_id",
    describe=describe_project_body("project"),
)
async def update_project(
    *,
    session: DbSession,
    project_id: UUID,
    project: FolderUpdate,  # Assuming FolderUpdate is a Pydantic model defining updatable fields
    current_user: CurrentActiveUser,
    background_tasks: BackgroundTasks,
):
    try:
        existing_project = await authorized_or_owner_scoped(
            session,
            Folder,
            id_column=Folder.id,
            resource_id=project_id,
            owner_column=Folder.user_id,
            owner_id=current_user.id,
        )
    except Exception as e:
        # authorized_or_owner_scoped runs SQL, so the raw str() would carry the statement and its
        # bound parameters — sanitize like the rest of this module.
        raise HTTPException(status_code=500, detail=sanitize_database_error(e, PROJECT_UPDATE_FAILED)) from e

    if not existing_project:
        raise HTTPException(status_code=404, detail="Project not found")

    try:
        await audited_permission(
            ensure_project_permission(
                current_user,
                ProjectAction.WRITE,
                project_id=project_id,
                project_user_id=existing_project.user_id,
                workspace_id=existing_project.workspace_id,
            ),
            resource_name=existing_project.name,
        )
    except HTTPException as exc:
        # A caller who can read this project already knows it exists, so the
        # 404 mask only hides *why* the edit failed. Match the flow-edit path:
        # readable -> 403 with a permission message, unreadable -> 404.
        raise await deny_to_404_unless_readable(
            exc,
            lambda: ensure_project_permission(
                current_user,
                ProjectAction.READ,
                project_id=project_id,
                project_user_id=existing_project.user_id,
                workspace_id=existing_project.workspace_id,
            ),
            denied_detail=PROJECT_WRITE_DENIED_DETAIL,
            not_found_detail="Project not found",
        ) from exc

    try:
        return await _apply_project_update(
            session=session,
            existing_project=existing_project,
            project=project,
            current_user=current_user,
            background_tasks=background_tasks,
        )
    except HTTPException:
        # Re-raise HTTP exceptions (like 409 conflicts) without modification
        raise
    except Exception as e:
        await araise_if_deployment_guard_error_or_skip(
            e,
            log_message=f"op=update_project project_id={project_id}",
        )
        # Same mapping as the PUT upsert so both verbs answer a constraint backstop identically:
        # 409 for a unique violation that slipped past the pre-check, sanitized 500 otherwise.
        raise _handle_unique_constraint_error(e, status_code=status.HTTP_409_CONFLICT) from e


@router.put(
    "/{project_id}",
    response_model=FolderRead,
    # The handler returns 201 on create and 200 on update, so the 201 needs declaring for the
    # schema to be accurate for generated clients (FastAPI infers only the 200 default).
    responses={status.HTTP_201_CREATED: {"model": FolderRead, "description": "Project created."}},
)
@audited_route(
    audit_vocab.AuditResourceType.PROJECT,
    audit_vocab.PROJECT_WRITE,
    audit_vocab.AuditOperation.PATCH,
    resource_id_param="project_id",
    describe=describe_project_body("project"),
)
async def upsert_project(
    *,
    session: DbSession,
    project_id: UUID,
    project: FolderCreate,
    current_user: CurrentActiveUser,
    background_tasks: BackgroundTasks,
):
    """Create or update a project with a specific ID (upsert).

    Returns 201 for creation, 200 for update. Returns 404 if owned by another user (avoids
    leaking existence). A name collision fails loud as 409 on both the create and update paths
    (unlike POST, which auto-renames).

    ``workspace_id`` is out of scope: ``FolderCreate`` cannot express it, so a synced project
    inherits ``NULL`` exactly like one created via POST. Workspace assignment is not part of the
    upsert contract.
    """
    from fastapi.responses import JSONResponse

    try:
        # Existence check WITHOUT user filter to distinguish ownership vs CREATE.
        existing_project = (await session.exec(select(Folder).where(Folder.id == project_id))).first()

        if existing_project is not None:
            # Block non-owner upsert when cross-user fetch is off (UUID privacy).
            from langflow.services.deps import get_authorization_service

            authz = get_authorization_service()
            can_widen = await authz.supports_cross_user_fetch() and await authz.is_enabled()
            if not can_widen and existing_project.user_id != current_user.id:
                raise HTTPException(status_code=404, detail="Project not found")

            try:
                await audited_permission(
                    ensure_project_permission(
                        current_user,
                        ProjectAction.WRITE,
                        project_id=project_id,
                        project_user_id=existing_project.user_id,
                        workspace_id=existing_project.workspace_id,
                    ),
                    resource_name=existing_project.name,
                )
            except HTTPException as exc:
                raise deny_to_404(exc, detail="Project not found") from exc

            # The update core recomputes membership from the project's current flows, so
            # flows_list/components_list on the body cannot be honored here. Fail loud rather
            # than silently discarding them (unlike the CREATE branch, which moves them).
            if project.flows_list or project.components_list:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "flows_list/components_list are not supported when updating an existing "
                        "project; set a flow's project via PUT /api/v1/flows/{flow_id} instead."
                    ),
                )

            # Reuse the PATCH update core, which raises the 409 on a rename collision itself.
            # Map the PUT body onto a FolderUpdate so unset fields are left untouched.
            folder_read = await _apply_project_update(
                session=session,
                existing_project=existing_project,
                project=_folder_create_to_update(project),
                current_user=current_user,
                background_tasks=background_tasks,
            )
            status_code = 200
        else:
            # CREATE path - project doesn't exist. Create it at the caller-specified id and fail
            # loud (409) on a name collision instead of auto-renaming.
            await audited_permission(
                ensure_project_permission(
                    current_user, ProjectAction.CREATE, workspace_id=getattr(project, "workspace_id", None)
                ),
                action=audit_vocab.PROJECT_CREATE,
                operation=audit_vocab.AuditOperation.CREATE,
            )
            folder_read = await _new_project(
                session=session,
                project=project,
                current_user=current_user,
                project_id=project_id,
                fail_on_name_conflict=True,
                owns_transaction=False,
            )
            status_code = 201

        return JSONResponse(status_code=status_code, content=jsonable_encoder(folder_read))

    except HTTPException:
        raise
    except Exception as e:
        await araise_if_deployment_guard_error_or_skip(
            e,
            log_message=f"op=upsert_project project_id={project_id}",
        )
        # The shared helper maps a unique violation on either backend (409, with a detail naming
        # the constraint that fired) and sanitizes anything else into a 500.
        raise _handle_unique_constraint_error(e, status_code=status.HTTP_409_CONFLICT) from e


@router.delete("/{project_id}", status_code=204)
@audited_route(
    audit_vocab.AuditResourceType.PROJECT,
    audit_vocab.PROJECT_DELETE,
    audit_vocab.AuditOperation.DELETE,
    resource_id_param="project_id",
)
async def delete_project(
    *,
    session: DbSession,
    project_id: UUID,
    current_user: CurrentActiveUser,
):
    async def _load_project() -> Folder | None:
        return await authorized_or_owner_scoped(
            session,
            Folder,
            id_column=Folder.id,
            resource_id=project_id,
            owner_column=Folder.user_id,
            owner_id=current_user.id,
        )

    try:
        project = await _load_project()
    except Exception as e:
        raise HTTPException(status_code=500, detail=sanitize_database_error(e, PROJECT_READ_FAILED)) from e

    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    try:
        await audited_permission(
            ensure_project_permission(
                current_user,
                ProjectAction.DELETE,
                project_id=project_id,
                project_user_id=project.user_id,
                workspace_id=project.workspace_id,
            ),
            resource_name=project.name,
        )
    except HTTPException as exc:
        raise await deny_to_404_unless_readable(
            exc,
            lambda: ensure_project_permission(
                current_user,
                ProjectAction.READ,
                project_id=project_id,
                project_user_id=project.user_id,
                workspace_id=project.workspace_id,
            ),
            denied_detail=PROJECT_DELETE_DENIED_DETAIL,
            not_found_detail="Project not found",
        ) from exc

    # Prevent deletion of projects managed by Langflow. The ownerless Starter
    # Project is also a stable authorization boundary for bundled examples.
    is_system_starter = project.name == STARTER_FOLDER_NAME and project.user_id is None
    if project.name == ASSISTANT_FOLDER_NAME or is_system_starter:
        msg = f"Cannot delete the '{project.name}' folder, which contains pre-built flows."
        await logger.adebug("Cannot delete the '%s' folder, which contains pre-built flows.", project.name)
        raise HTTPException(
            status_code=403,
            detail=msg,
        )

    project_owner_id = project.user_id

    from langflow.services.memory_base.flow_cleanup import FlowMemoryBaseCleanup, finalize_flow_memory_base_cleanup

    memory_base_cleanups: list[FlowMemoryBaseCleanup] = []

    def _make_delete_operation(target: Folder, context: DeletionContext):
        async def _delete_project_operation() -> None:
            memory_base_cleanups.clear()
            await _lock_project_for_delete(session, project_id)
            target_name = target.name
            flows = (await session.exec(select(Flow).where(Flow.folder_id == project_id))).all()
            # Folder deletion also cascades through flows owned by other contributors.
            if any(is_virtual_flow_id(flow.id) for flow in flows):
                raise HTTPException(
                    status_code=400, detail="UUID5 flow IDs are reserved for public execution histories."
                )
            removed_flows = {flow.id: flow.name for flow in flows}
            for flow in flows:
                await cascade_delete_flow(session, flow.id, memory_base_cleanups=memory_base_cleanups)

            await check_project_has_deployments(session, project_id=project_id)
            await delete_project_evaluations(session, project_id)
            await session.delete(target)
            # Flush eagerly so guard/constraint errors surface in-request rather than at teardown commit.
            await session.flush()
            # Dropped with the attempt if the transaction rolls back (a lock retry), run once when it commits.
            run_post_deletion_after_commit(session, context)
            for flow_id, flow_name in removed_flows.items():
                await stage_flow_succeeded(
                    session,
                    action=audit_vocab.FLOW_DELETE,
                    operation=audit_vocab.AuditOperation.DELETE,
                    flow_id=flow_id,
                    flow_name=flow_name,
                    project_before=project_id,
                )
            await stage_project_succeeded(
                session,
                action=audit_vocab.PROJECT_DELETE,
                operation=audit_vocab.AuditOperation.DELETE,
                project_id=project_id,
                project_name=target_name,
                flows_before=removed_flows,
                flows_after={},
            )

        return _delete_project_operation

    # LE-2020: a retry runs in a brand new transaction, and the rollback that
    # precedes it expires every instance loaded so far. The user and the row are
    # therefore re-read with awaits — a plain attribute read on expired state
    # would lazy-load outside the greenlet context and raise MissingGreenlet.
    async def _delete_attempt(attempt: int) -> str | None:
        # LE-2020 follow-up: a prior attempt may have populated memory_base_cleanups
        # before hitting a lock error. If this attempt short-circuits below (target
        # is None — the project was already deleted by a concurrent request), the
        # clear() inside _delete_project_operation never runs, and the stale handles
        # from the earlier attempt would flow into finalize_flow_memory_base_cleanup
        # for a flow that only moved, not deleted. Clear unconditionally, first.
        memory_base_cleanups.clear()
        if attempt == 0:
            target = project
        else:
            # An API-key caller is a detached snapshot, which the rollback does not expire.
            if isinstance(current_user, User) and current_user in session:
                await session.refresh(current_user)
            target = await _load_project()
        if target is None:
            return None
        context = DeletionContext(
            resource=RESOURCE_PROJECT,
            resource_id=project_id,
            owner_id=target.user_id,
            name=target.name,
            session=session,
        )
        await run_pre_deletion_hooks(context)
        await begin_flow_deletion_transaction(session)
        target_name = target.name
        uses_composer = target.auth_settings and target.auth_settings.get("auth_type") == "oauth"
        await retry_project_operation_on_deployment_guard(
            db=session,
            user_id=project_owner_id,
            project_id=project_id,
            operation=_make_delete_operation(target, context),
        )
        await delete_project_mcp_registration(target_name, project_id, current_user, session)
        # Commit before best-effort external teardown.
        await session.commit()
        return target_name if uses_composer else None

    try:
        composer_project_name = await run_with_lock_retry(
            _delete_attempt, session=session, description=f"delete_project {project_id}"
        )
        mark_committed()
        if composer_project_name is not None:
            await stop_deleted_project_composer(project_id, composer_project_name)
        await finalize_flow_memory_base_cleanup(memory_base_cleanups)
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except HTTPException:
        # Preserve intentional client errors (e.g. the reserved UUID5 flow
        # guard in cascade_delete_flow) instead of masking them as 500s.
        raise
    except Exception as e:
        await araise_if_deployment_guard_error_or_skip(
            e,
            log_message=f"op=delete_project project_id={project_id}",
            remap=remap_flow_guard_for_project_delete,
        )
        if is_database_lock_error(e):
            # Contention that outlived the retry budget is transient, not a
            # server fault: 503 + Retry-After lets a client retry correctly.
            await logger.awarning("op=delete_project project_id=%s exhausted lock retries", project_id)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=PROJECT_DELETE_BUSY,
                headers={"Retry-After": "1"},
            ) from e
        await logger.aexception("op=delete_project project_id=%s failed with %s", project_id, type(e).__name__)
        raise HTTPException(status_code=500, detail=sanitize_database_error(e, PROJECT_DELETE_FAILED)) from e


@router.get("/{project_id}/harness-artifact", status_code=200)
async def download_harness_artifact(project_id: UUID, session: DbSession, current_user: CurrentActiveUser):
    """Freeze the saved Harness into a candidate for an artifact-aware runtime."""
    from langflow.services.deployment_artifacts import LFPKG_MEDIA_TYPE, ProjectArtifactNotFoundError
    from langflow.services.deployment_artifacts.harness import build_harness_download

    try:
        candidate, content = await build_harness_download(session, current_user, project_id)
    except ProjectArtifactNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return Response(
        content=content,
        media_type=LFPKG_MEDIA_TYPE,
        headers={
            "Content-Disposition": f'attachment; filename="harness-{project_id}.lfpkg"',
            "ETag": f'"{candidate.digest}"',
            "Cache-Control": "private, no-store",
        },
    )


@router.get("/download/{project_id}", status_code=200)
async def download_file(
    *,
    session: DbSession,
    project_id: UUID,
    current_user: CurrentActiveUser,
):
    """Download all flows from project as a zip file."""
    # Fetch the project row first so the authorization call carries the
    # owner id (for the owner-override path) and the workspace id (for the
    # project-domain resolver). When share-aware fetch is supported, the
    # row is loaded by id and ``ensure_project_permission`` decides access;
    # otherwise the query stays owner-scoped.
    project = await authorized_or_owner_scoped(
        session,
        Folder,
        id_column=Folder.id,
        resource_id=project_id,
        owner_column=Folder.user_id,
        owner_id=current_user.id,
    )
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    await ensure_project_permission(
        current_user,
        ProjectAction.READ,
        project_id=project_id,
        project_user_id=project.user_id,
        workspace_id=project.workspace_id,
    )
    return await download_project_flows(
        session=session,
        project_id=project_id,
        current_user=current_user,
        project_owner_id=project.user_id,
    )


@router.post("/upload/", response_model=list[FlowRead], status_code=201)
@audited_route(
    audit_vocab.AuditResourceType.PROJECT,
    audit_vocab.PROJECT_CREATE,
    audit_vocab.AuditOperation.CREATE,
)
async def upload_file(
    *,
    session: DbSession,
    file: Annotated[UploadFile | None, File()] = None,
    current_user: CurrentActiveUser,
):
    """Upload flows from a file.

    Accepts either a JSON file with project metadata (folder_name, folder_description, flows)
    or a ZIP file containing individual flow JSON files (as produced by the download endpoint).
    """
    await audited_permission(ensure_project_permission(current_user, ProjectAction.CREATE))
    return await upload_project_flows(session=session, file=file, current_user=current_user)
