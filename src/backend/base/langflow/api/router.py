# Router for base api
from fastapi import APIRouter, Depends
from lfx.schema.workflow import WORKFLOW_EXECUTION_RESPONSES
from lfx.services.settings.feature_flags import FEATURE_FLAGS
from lfx.workflow.host import WorkflowHost
from lfx.workflow.router import check_developer_api_enabled, create_workflow_router

from langflow.api.v1 import (
    a2a_router,
    api_key_router,
    audits_router,
    authz_audit_router,
    authz_capabilities_router,
    authz_me_router,
    authz_role_assignments_router,
    authz_roles_router,
    authz_shares_router,
    authz_teams_router,
    catalog_policy_router,
    chat_router,
    connections_router,
    endpoints_router,
    extensions_router,
    files_public_router,
    files_router,
    flow_conflict_router,
    flow_events_router,
    flow_revisions_router,
    flow_version_router,
    flows_audits_router,
    flows_router,
    folders_router,
    integrations_router,
    knowledge_bases_router,
    login_router,
    mcp_projects_router,
    mcp_router,
    memories_router,
    migration_router,
    model_options_router,
    model_provider_policy_router,
    models_router,
    monitor_router,
    openai_responses_router,
    policy_bundle_router,
    projects_audits_router,
    projects_router,
    run_inspection_router,
    starter_projects_router,
    store_router,
    traces_router,
    trigger_ingress_router,
    triggers_router,
    users_router,
    validate_router,
    variables_router,
)
from langflow.api.v1.data_subjects import router as data_subjects_router
from langflow.api.v1.data_subjects_self import router as data_subjects_self_router
from langflow.api.v1.knowledge_base_storage import router as knowledge_base_storage_router
from langflow.api.v1.maintenance import router as maintenance_router
from langflow.api.v1.upgrade_repairs import router as upgrade_repairs_router
from langflow.api.v1.upgrade_reports import router as upgrade_reports_router
from langflow.api.v1.voice_mode import router as voice_mode_router
from langflow.api.v2 import files_router as files_router_v2
from langflow.api.v2 import mcp_router as mcp_router_v2
from langflow.api.v2 import policy_bundle_router as policy_bundle_router_v2
from langflow.api.v2 import registration_router as registration_router_v2
from langflow.api.v2 import workflow_background_router as workflow_background_router_v2
from langflow.api.v2 import workflow_public_router as workflow_public_router_v2
from langflow.api.v2.flows import bench_router as flow_ops_bench_router_v2
from langflow.api.v2.flows import router as flows_router_v2
from langflow.api.v2.workflow import reject_legacy_global_var_headers
from langflow.api.v2.workflow_host import LangflowWorkflowHost

router_v1 = APIRouter(
    prefix="/v1",
)
router_v1.include_router(knowledge_base_storage_router)
router_v1.include_router(maintenance_router)
router_v1.include_router(upgrade_repairs_router)
router_v1.include_router(upgrade_reports_router)

router_v2 = APIRouter(
    prefix="/v2",
)


def include_deployment_router(target_router: APIRouter) -> None:
    """Mount deployment routes only when the deployments feature is enabled."""
    if FEATURE_FLAGS.wxo_deployments:
        from langflow.api.v1.deployments import router as deployment_router

        target_router.include_router(deployment_router)


def include_migration_router(target_router: APIRouter) -> None:
    """Mount the instance migration routes only when the feature is enabled."""
    if FEATURE_FLAGS.instance_migration:
        target_router.include_router(migration_router)


def include_evals_routers(target_router: APIRouter) -> None:
    """Mount the Evals routes (datasets, evaluations, runs) only when the feature is enabled."""
    if FEATURE_FLAGS.evals:
        from langflow.api.v1.datasets import router as datasets_router
        from langflow.api.v1.evaluations import router as evaluations_router

        target_router.include_router(datasets_router)
        target_router.include_router(evaluations_router)


router_v1.include_router(flow_conflict_router)
router_v1.include_router(chat_router)
router_v1.include_router(connections_router)
router_v1.include_router(integrations_router)
router_v1.include_router(endpoints_router)
router_v1.include_router(validate_router)
router_v1.include_router(store_router)
router_v1.include_router(audits_router)
# Before flows_router, whose /{flow_id} would otherwise capture /audits and answer 422.
router_v1.include_router(flows_audits_router)
router_v1.include_router(flows_router)
router_v1.include_router(flow_events_router)
router_v1.include_router(flow_revisions_router)
router_v1.include_router(flow_version_router)
router_v1.include_router(data_subjects_self_router)
router_v1.include_router(users_router)
router_v1.include_router(data_subjects_router)
router_v1.include_router(api_key_router)
router_v1.include_router(login_router)
router_v1.include_router(variables_router)
router_v1.include_router(files_router)
router_v1.include_router(files_public_router)
router_v1.include_router(monitor_router)
router_v1.include_router(run_inspection_router)
router_v1.include_router(traces_router)
router_v1.include_router(folders_router)
# Before projects_router, whose /{project_id} would otherwise capture /audits and answer 422.
router_v1.include_router(projects_audits_router)
router_v1.include_router(projects_router)
router_v1.include_router(starter_projects_router)
router_v1.include_router(knowledge_bases_router)
router_v1.include_router(memories_router)
router_v1.include_router(mcp_router)
router_v1.include_router(voice_mode_router)
router_v1.include_router(mcp_projects_router)
# Always mounted; the per-request guard in langflow.api.v1.a2a returns 404 when
# LANGFLOW_A2A_ENABLED is off, so the route is indistinguishable from "not
# mounted" until the flag is set (mirrors the extensions router below).
router_v1.include_router(a2a_router)
router_v1.include_router(openai_responses_router)
router_v1.include_router(models_router)
router_v1.include_router(model_options_router)
router_v1.include_router(model_provider_policy_router)
router_v1.include_router(policy_bundle_router)
router_v1.include_router(authz_shares_router)
router_v1.include_router(authz_audit_router)
router_v1.include_router(authz_capabilities_router)
router_v1.include_router(authz_roles_router)
router_v1.include_router(authz_role_assignments_router)
router_v1.include_router(authz_teams_router)
router_v1.include_router(authz_me_router)
router_v1.include_router(catalog_policy_router)
router_v1.include_router(triggers_router)
# Unauthenticated by design: every route on it is provider-signed and answers
# 404 for anything it cannot verify. See api/v1/trigger_ingress.py.
router_v1.include_router(trigger_ingress_router)


# Mounted unconditionally: this module imports before load_dotenv(env_file), so the
# per-request guard in api.v1.extensions reads the live flag and 404s when it is off.
router_v1.include_router(extensions_router)
include_deployment_router(router_v1)
include_migration_router(router_v1)
include_evals_routers(router_v1)


# Agentic flow execution - lazy import to avoid circular dependency
def _include_agentic_router():
    from langflow.agentic.api.actions_router import router as agentic_actions_router
    from langflow.agentic.api.deps import require_agentic_experience
    from langflow.agentic.api.files_router import router as agentic_files_router
    from langflow.agentic.api.router import router as agentic_router
    from langflow.agentic.api.sessions_router import router as agentic_sessions_router
    from langflow.api.v1.agentic_mcp import router as agentic_mcp_router
    from langflow.api.v1.voice_control import router as voice_control_router

    # SECURITY (Issue 15): gate the sandbox-management routers on agentic_experience. The
    # code-exec endpoints inside agentic_router (/assist, /assist/stream, /execute) carry the same
    # gate per-route (see agentic/api/router.py) so the read-only /agentic/check-config probe stays
    # reachable for non-agentic deployments.
    agentic_gate = [Depends(require_agentic_experience)]
    router_v1.include_router(agentic_router)
    router_v1.include_router(agentic_files_router, dependencies=agentic_gate)
    router_v1.include_router(agentic_sessions_router, dependencies=agentic_gate)
    router_v1.include_router(agentic_actions_router, dependencies=agentic_gate)
    router_v1.include_router(agentic_mcp_router)
    router_v1.include_router(voice_control_router)


_include_agentic_router()

router_v2.include_router(files_router_v2)
router_v2.include_router(flows_router_v2)
router_v2.include_router(flow_ops_bench_router_v2)
router_v2.include_router(mcp_router_v2)
router_v2.include_router(policy_bundle_router_v2)
router_v2.include_router(registration_router_v2)

# POST /api/v2/workflows runs through the shared lfx router bound to the
# langflow host. ``supports_background=True`` lets the background-submit branch
# dispatch to the host; ``auto_register_job_routes=False`` suppresses the lfx
# generic GET-status/POST-stop routes so the langflow durable router below owns
# them (one handler per method+path). ``developer_api_guard=True`` wires the
# ``developer_api_enabled`` gate: the setting defaults to True so the GA API stays
# on for everyone (no behavior change on upgrade), and an operator who sets it
# False disables the v2 Workflow API (403) so new callers cannot reach it.
# One host serves every profile. Warming is selected at request/build time from
# ``settings.warm_registry_enabled`` while authentication and per-flow authorization
# remain identical whether the cache is enabled or not. This module is imported before
# ``load_dotenv`` runs, so keeping the decision out of this path preserves ``--env-file``.
_workflow_host: WorkflowHost = LangflowWorkflowHost()
assert isinstance(_workflow_host, WorkflowHost)  # noqa: S101
router_v2.include_router(
    create_workflow_router(
        _workflow_host,
        developer_api_guard=True,
        auto_register_job_routes=False,
        responses=WORKFLOW_EXECUTION_RESPONSES,
        extra_dependencies=[Depends(reject_legacy_global_var_headers)],
    )
)
# The langflow-owned durable routes: GET status, POST /stop, GET /{job_id}/events.
# Gated by the same ``developer_api_enabled`` setting as the execution router so
# disabling the v2 Workflow API closes its whole authenticated surface, not just
# the submit endpoint. The public playground router is a separate access model
# (public shared flows) and is intentionally left on its own gating.
router_v2.include_router(workflow_background_router_v2, dependencies=[Depends(check_developer_api_enabled)])
router_v2.include_router(workflow_public_router_v2)

router = APIRouter(
    prefix="/api",
)
router.include_router(router_v1)
router.include_router(router_v2)
