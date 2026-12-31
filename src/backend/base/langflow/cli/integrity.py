"""Report where an instance disagrees with itself.

Langflow keeps state in the database and in places that are not the database:
encrypted columns that only the configured secret key opens, file bytes in the
storage backend, vectors in each knowledge base's store, and a compiled Casbin
policy. Nothing checks that those agree, and when they don't, nothing raises until
someone opens the flow, file or memory that depends on it.

Each check reads and reports. None of them writes, repairs or deletes, so this is
safe to run against production: after a restore, an upgrade, a migration, or when a
customer reports flows failing for no visible reason. Start the instance with
``open_instance`` for that, not the application's own startup, which writes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Literal

import sqlalchemy as sa
from cryptography.exceptions import InvalidTag
from cryptography.fernet import InvalidToken
from sqlmodel import col, func, select

from langflow.services.database.revision import classify_revisions, script_directory

if TYPE_CHECKING:
    from collections.abc import Callable
    from uuid import UUID

    from sqlmodel.ext.asyncio.session import AsyncSession

    from langflow.services.secrets.rotation import AuditReport, Finding
    from langflow.services.settings.service import SettingsService

Status = Literal["ok", "warn", "fail"]

# A failing check names this many examples, enough to find the pattern.
_EXAMPLES = 5


@dataclass
class CheckResult:
    name: str
    status: Status
    summary: str
    problems: list[str] = field(default_factory=list)


@dataclass
class IntegrityReport:
    checks: list[CheckResult]

    @property
    def ok(self) -> bool:
        return all(check.status != "fail" for check in self.checks)


def open_instance() -> None:
    """Start what a read-only check reads through, and nothing else.

    The application's own startup, ``initialize_services``, also migrates the
    database, sets up the superuser, reassigns orphaned flows and prunes old history,
    each in a transaction of its own that commits. A check run after it would report
    on a database it had already changed. Registering the service factories is
    enough: each service is built on first use, and building one opens connections
    without writing. Settings are the exception: building them saves the secret key
    to CONFIG_DIR, over whatever the instance kept there, so they are built here
    with that write turned off.
    """
    from lfx.services.settings.utils import keys_not_persisted

    from langflow.services.deps import get_settings_service
    from langflow.services.utils import register_all_service_factories

    register_all_service_factories()
    with keys_not_persisted():
        get_settings_service()


async def check_instance(on_check: Callable[[CheckResult], None] | None = None) -> IntegrityReport:
    """Run every check against the running instance's configuration.

    ``on_check`` is called with each result as its check finishes, so a caller can
    show progress on an instance where the checks take minutes.
    """
    from langflow.services.deps import session_scope

    report = IntegrityReport([])

    def add(check: CheckResult) -> None:
        report.checks.append(check)
        if on_check:
            on_check(check)

    # One session, and it never commits: everything here is a read.
    async with session_scope() as session:
        schema = await check_schema(session)
        add(schema)
        if schema.status != "ok":
            # The other checks read through this Langflow's models, which on another
            # schema would misread rows or fail on a missing column.
            await session.rollback()
            return report
        add(await check_credentials(session))
        add(await check_files(session))
        kb_checks, vector_counts = await _check_knowledge_bases(session)
        for check in kb_checks:
            add(check)
        add(await check_memory_bases(session, vector_counts))
        add(await check_authorization(session))
        await session.rollback()
    return report


async def check_schema(session: AsyncSession) -> CheckResult:
    """Is the database at the schema this Langflow reads?

    Nothing here migrates it: a check that upgraded the schema first would report
    on a database that is no longer the one it was pointed at.
    """
    heads = set(script_directory().get_heads())
    try:
        await session.connection()
    except sa.exc.SQLAlchemyError as exc:
        await session.rollback()
        # The driver's first line names the host it tried, and never the URL or its password.
        reason = _database_error_reason(exc)
        return CheckResult(
            "schema", "fail", f"the database could not be reached: {reason}. Check LANGFLOW_DATABASE_URL"
        )
    try:
        revisions = await recorded_revisions(session)
    except sa.exc.SQLAlchemyError as exc:
        await session.rollback()
        return CheckResult(
            "schema",
            "fail",
            f"the database schema could not be read: {_database_error_reason(exc)}. "
            "Check permissions and structure of alembic_version",
        )
    if revisions == heads:
        return CheckResult("schema", "ok", f"database at revision {', '.join(sorted(revisions))}")
    state = classify_revisions(revisions, script_directory())
    if state.kind == "unknown":
        return CheckResult("schema", "fail", state.message)
    if state.kind == "legacy":
        return CheckResult(
            "schema",
            "fail",
            f"{state.message}. Back up the database, start this Langflow once to migrate it, then run the check again",
        )
    found = ", ".join(sorted(revisions)) or "no recorded revision"
    return CheckResult(
        "schema",
        "fail",
        f"database is at {found} and this Langflow reads {', '.join(sorted(heads))}; run the check with "
        "the Langflow version that last ran against this database",
    )


def _database_error_reason(exc: sa.exc.SQLAlchemyError) -> str:
    """Report only the driver's first line, without SQLAlchemy's query parameters."""
    return str(exc.orig).strip().partition("\n")[0] if isinstance(exc, sa.exc.DBAPIError) else type(exc).__name__


async def recorded_revisions(session: AsyncSession) -> set[str]:
    """The revisions the database records, which is none when it has no alembic_version table.

    Inspection and reading can still fail on a malformed schema or missing permissions.
    Alembic's own MigrationContext answers the same question and logs two INFO lines
    each time, which would land in the command's output.
    """
    connection = await session.connection()
    if not await connection.run_sync(lambda sync: sa.inspect(sync).has_table("alembic_version")):
        return set()
    return {row[0] for row in await session.exec(sa.text("SELECT version_num FROM alembic_version"))}


def _result(name: str, problems: list[str], ok_summary: str, fail_summary: str) -> CheckResult:
    if not problems:
        return CheckResult(name, "ok", ok_summary)
    shown = problems[:_EXAMPLES]
    if len(problems) > _EXAMPLES:
        shown.append(f"... and {len(problems) - _EXAMPLES} more")
    return CheckResult(name, "fail", fail_summary, shown)


# ---- credentials ---------------------------------------------------------------


async def check_credentials(session: AsyncSession, settings_service: SettingsService | None = None) -> CheckResult:
    """Can the configured secret key, or one of its fallbacks, open every encrypted value?

    Count unreadable values without exposing their contents. Pass ``settings_service`` to
    ask the same question of another key, such as the one a migration target holds.
    A value that only a fallback key opens is readable, and the problems say how many. The summary
    doesn't: a migration compares it with the copy's, which is made after they are re-encrypted.
    """
    from langflow.services.auth.keyring import KeyringError, check_secret_fallbacks, secret_keys
    from langflow.services.auth.utils import get_fernet_for_decryption
    from langflow.services.deps import get_settings_service

    settings_service = settings_service or get_settings_service()
    keys = secret_keys(settings_service)
    try:
        check_secret_fallbacks(keys[0], keys[1:])
    except KeyringError as exc:
        # The message names the fallback by position and never holds a key.
        return CheckResult("credentials", "fail", f"the configured secret key fallbacks are not usable: {exc}")
    try:
        get_fernet_for_decryption(settings_service)
    except ValueError as exc:
        # The app raises the same on every encrypt and decrypt, so nothing opens with this key.
        return CheckResult("credentials", "fail", f"the configured secret key is not usable: {str(exc).rstrip('.')}")
    try:
        report = await _credential_audit(session, keys)
    except Exception:  # noqa: BLE001 - database and plugin errors can contain secrets
        return CheckResult("credentials", "fail", "cannot audit stored secrets. Check the schema and installed plugins")

    if report.failures:
        examples = [await _credential_problem(session, failure, keys) for failure in report.failures[:_EXAMPLES]]
        failed = len(report.failures)
        if failed > _EXAMPLES:
            examples.append(f"... and {failed - _EXAMPLES} more")
        # The audit reports one failure per row, even for a row with multiple encrypted fields.
        verb = "has" if failed == 1 else "have"
        return CheckResult(
            "credentials",
            "fail",
            f"{failed} of the checked rows {verb} values that do not open with the configured secret key",
            examples,
        )

    result = CheckResult(
        "credentials", "ok", f"{report.encrypted} encrypted values, all open with the configured secret key"
    )
    if under_fallback := report.under_fallback:
        opens, needs = ("opens", "needs") if under_fallback == 1 else ("open", "need")
        result.problems.append(
            f"{under_fallback} of them {opens} only with a fallback key and {needs} re-encrypting "
            "before that key is removed"
        )
    return result


async def _credential_audit(session: AsyncSession, keys: tuple[str, ...]) -> AuditReport:
    """Use the same inventory for source integrity, target key checks and the migration page."""
    from langflow.services.secrets.rotation import audit, load_participants

    participants = load_participants()
    return await (await session.connection()).run_sync(audit, keys[0], fallbacks=keys[1:], participants=participants)


async def count_values_under_fallback(session: AsyncSession, settings_service: SettingsService | None = None) -> int:
    """How many stored values only a fallback key opens, read by the rotation audit over every secret location."""
    from langflow.services.auth.keyring import secret_keys
    from langflow.services.deps import get_settings_service

    report = await _credential_audit(session, secret_keys(settings_service or get_settings_service()))
    # A fallback may already have been removed. A zero count alone cannot prove the copy is readable.
    if report.failures:
        msg = "Some stored secrets could not be read with the configured keys."
        raise ValueError(msg)
    return report.under_fallback


async def _credential_problem(session: AsyncSession, failure: Finding, keys: tuple[str, ...]) -> str:
    """Add the name and owner to the few example rows shown to the operator, never the secret."""
    from uuid import UUID

    from langflow.services.database.models.api_key.model import ApiKey
    from langflow.services.database.models.auth.sso import SSOConfig
    from langflow.services.database.models.connection.model import Connection
    from langflow.services.database.models.deployment_provider_account.model import DeploymentProviderAccount
    from langflow.services.database.models.folder.model import Folder
    from langflow.services.database.models.mcp_server.model import MCPServer
    from langflow.services.database.models.trigger.model import Trigger
    from langflow.services.database.models.user.model import User
    from langflow.services.database.models.variable.model import Variable

    column = f"{failure.table}.{failure.column}"
    # Plugin rows can have arbitrary primary keys and no Langflow owner.
    try:
        row_id = UUID(failure.row_id)
    except ValueError:
        return f"{column} row {failure.row_id}"

    owned: dict[str, Any] = {
        "variable": Variable,
        "apikey": ApiKey,
        "deployment_provider_account": DeploymentProviderAccount,
        "trigger": Trigger,
        "folder": Folder,
        "mcp_server": MCPServer,
    }
    if model := owned.get(failure.table):
        query = (
            select(model.name, User.username)
            .join(User, col(User.id) == model.user_id, isouter=True)
            .where(model.id == row_id)
        )
    elif failure.table in {"connection_secret", "connection_oauth"}:
        query = (
            select(Connection.name, User.username)
            .join(User, col(User.id) == Connection.owner_id, isouter=True)
            .where(Connection.id == row_id)
        )
    elif failure.table == "user":
        query = select(User.username, sa.null()).where(User.id == row_id)
    elif failure.table == "sso_config":
        query = select(SSOConfig.display_name, sa.null()).where(SSOConfig.id == row_id)
    else:
        return f"{column} row {row_id}"

    if failure.table == "mcp_server":
        config = (await session.exec(select(MCPServer.config).where(MCPServer.id == row_id))).first()
        column += _unreadable_mcp_field(config, keys)

    name, owner = (await session.exec(query)).first() or (None, None)
    known = ", ".join(filter(None, (name, owner and f"owner {owner}")))
    return f"{column} row {row_id}" + (f" ({known})" if known else "")


def _unreadable_mcp_field(config: Any, keys: tuple[str, ...]) -> str:
    """Identify the affected MCP map without exposing any of its user-supplied keys."""
    from langflow.services.auth.mcp_encryption import MCP_SECRET_CONFIG_MAPS, _argv_secret_positions
    from langflow.services.secrets.crypto import decrypt_with_keys
    from langflow.services.secrets.formats import ciphertext_prefix

    if not isinstance(config, dict):
        return ""
    for section in (*MCP_SECRET_CONFIG_MAPS, "args"):
        values = config.get(section)
        if section == "args":
            candidates = [values[i] for i in _argv_secret_positions(values)]
        elif isinstance(values, dict):
            candidates = values.values()
        else:
            continue
        for value in candidates:
            if isinstance(value, str) and ciphertext_prefix(value) is not None:
                try:
                    decrypt_with_keys(value, keys)
                except (InvalidToken, InvalidTag, ValueError, TypeError):
                    return f".{section}"
    return ""


# ---- files ---------------------------------------------------------------------


async def check_files(session: AsyncSession) -> CheckResult:
    """Does every file row resolve to bytes in the configured storage?

    Readers resolve a file from its owner and the basename of ``path``, so this
    asks the storage backend the same question they do.
    """
    from lfx.utils.file_path_security import user_storage_scope_for_path

    from langflow.services.database.models.file.model import File
    from langflow.services.deps import get_storage_service

    storage = get_storage_service()
    rows = (await session.exec(select(File.id, File.user_id, File.path))).all()
    problems = []
    # ponytail: one storage call per row, sequentially; batch per owner if a large instance makes this slow.
    for file_id, user_id, path in rows:
        name = PurePosixPath(path).name
        try:
            await storage.get_file_size(flow_id=user_storage_scope_for_path(path, user_id), file_name=name)
        except FileNotFoundError:
            problems.append(f"file {file_id} ({name}): no bytes in storage")
        except Exception as exc:  # noqa: BLE001 - reported per file
            problems.append(f"file {file_id} ({name}): {type(exc).__name__}")
    return _result(
        "files",
        problems,
        f"{len(rows)} file rows, all resolve in storage",
        f"{len(problems)} of {len(rows)} file rows point at bytes storage does not hold",
    )


# ---- knowledge bases and vector counts -----------------------------------------


async def _check_knowledge_bases(
    session: AsyncSession,
) -> tuple[list[CheckResult], dict[tuple[UUID, str], int | None]]:
    """Three checks from one pass: is each store upgraded, can it be reached, and does its count match.

    Returns the vector count per (owner, knowledge base) for the memory base check,
    with None where the store could not be read.
    """
    from lfx.base.knowledge_bases.backends import create_backend
    from lfx.base.knowledge_bases.backends.sqlite import SQLiteStorageContext

    from langflow.services.database.models.knowledge_base import KnowledgeBaseRecord
    from langflow.services.database.models.knowledge_base_storage_migration import KnowledgeBaseStorageMigration
    from langflow.services.database.models.user.model import User
    from langflow.services.knowledge_base_storage.runtime import storage_root

    rows = (
        await session.exec(
            select(KnowledgeBaseRecord, User.username, KnowledgeBaseStorageMigration.error_code)
            .join(User, User.id == KnowledgeBaseRecord.user_id)
            .join(
                KnowledgeBaseStorageMigration,
                KnowledgeBaseStorageMigration.id == KnowledgeBaseRecord.active_migration_id,
                isouter=True,
            )
        )
    ).all()
    upgrading: list[str] = []
    pending_cleanup: list[str] = []
    detached = 0
    unreachable: list[str] = []
    mismatched: list[str] = []
    counts: dict[tuple[UUID, str], int | None] = {}

    for record, owner, error_code in rows:
        label = f"{owner}/{record.name} ({record.backend_type})"
        counts[(record.user_id, record.name)] = None
        if record.storage_state == "detached":
            # Explicit retirement leaves a routing row and its recovery evidence.
            detached += 1
            continue
        if record.storage_state in ("deleting", "deleted"):
            pending_cleanup.append(f"{label}: storage state {record.storage_state}")
            continue
        if record.backend_type == "chroma" or record.storage_state != "ready":
            # The app serves none of these until its storage upgrade finishes, so there is
            # no store to reach or count yet. Listed here only, not again as unreachable.
            error = f", upgrade error {error_code}" if error_code else ""
            upgrading.append(f"{label}: storage state {record.storage_state}{error}")
            continue
        try:
            context = (
                SQLiteStorageContext(storage_root(), record.user_id, record.id, record.storage_generation)
                if record.backend_type == "sqlite"
                else None
            )
            backend = create_backend(
                record.backend_type,
                kb_name=record.name,
                backend_config=record.backend_config,
                user_id=record.user_id,
                storage_context=context,
            )
            try:
                if context is None:
                    # Local inspection bypasses runtime initialization and storage leases,
                    # which can create files. Remote probes only read.
                    connection = await backend.test_connection()
                    if not connection.ok:
                        unreachable.append(f"{label}: {connection.message}")
                        continue
                # None means a store never written to, which reads as empty.
                count = await backend.read_only_count() or 0
            finally:
                await backend.teardown()
        except Exception as exc:  # noqa: BLE001 - reported per knowledge base
            unreachable.append(f"{label}: {type(exc).__name__}: {exc}")
            continue

        counts[(record.user_id, record.name)] = count
        if count != record.chunks:
            mismatched.append(f"{label}: store holds {count}, row records {record.chunks}")

    active = len(rows) - detached
    checked = active - len(upgrading) - len(pending_cleanup)
    reachable = checked - len(unreachable)
    storage_summary = []
    if upgrading:
        storage_summary.append(
            f"{len(upgrading)} of {active} knowledge bases have not finished the storage upgrade this Langflow "
            "reads them through; start this Langflow version once with a single worker and wait for "
            "/healthz?require_storage_ready=true, or retry them from /api/v1/knowledge-base-storage/status. "
            "Chroma Cloud stores have no upgrade path: migrate them to a pgvector or OpenSearch store"
        )
    if pending_cleanup:
        storage_summary.append(
            f"{len(pending_cleanup)} of {active} knowledge bases have pending deletion cleanup. "
            "List them at /api/v1/knowledge-base-storage/pending-cleanup and retry cleanup with their KB UUID "
            "and expected storage generation. If a Memory Base still references the store, retry that "
            "Memory Base's deletion instead"
        )
    storage_ok = f"{active} knowledge bases, none waiting on a storage upgrade or deletion cleanup"
    if detached:
        storage_ok += f". {detached} detached stores intentionally excluded"
    return [
        _result(
            "knowledge base storage",
            [*upgrading, *pending_cleanup],
            storage_ok,
            ". ".join(storage_summary),
        ),
        _result(
            "knowledge bases",
            unreachable,
            f"{checked} knowledge bases, every backend reachable",
            f"{len(unreachable)} of {checked} knowledge bases have a backend that cannot be built or reached",
        ),
        _result(
            "vector counts",
            mismatched,
            f"{reachable} reachable knowledge bases, each store count matches its row",
            f"{len(mismatched)} of {reachable} reachable knowledge bases hold a different count than their row",
        ),
    ], counts


# ---- memory bases --------------------------------------------------------------


async def check_memory_bases(session: AsyncSession, vector_counts: dict[tuple[UUID, str], int | None]) -> CheckResult:
    """Do memory bases that record ingested messages have vectors to show for them?

    A cursor advances only after a confirmed write, so a message marked ingested is
    never processed again. If the knowledge base behind it is gone or empty, the
    agent believes it has memories it cannot retrieve. This checks that much; it
    does not match individual messages to individual vectors.
    """
    from langflow.services.database.models.memory_base.model import MemoryBase, MessageIngestionRecord

    rows = (
        await session.exec(
            select(MemoryBase.id, MemoryBase.user_id, MemoryBase.name, MemoryBase.kb_name, func.count())
            .join(MessageIngestionRecord, MessageIngestionRecord.memory_base_id == MemoryBase.id)
            .group_by(MemoryBase.id, MemoryBase.user_id, MemoryBase.name, MemoryBase.kb_name)
        )
    ).all()
    problems = []
    for _memory_id, user_id, name, kb_name, ingested in rows:
        key = (user_id, kb_name)
        if key not in vector_counts:
            problems.append(f"memory base '{name}': {ingested} messages recorded, knowledge base '{kb_name}' missing")
        elif vector_counts[key] == 0:
            problems.append(f"memory base '{name}': {ingested} messages recorded, knowledge base '{kb_name}' is empty")
        # None means the store could not be read, which the knowledge base check already reports.
    return _result(
        "memory bases",
        problems,
        f"{len(rows)} memory bases with ingested messages, each backed by a non-empty knowledge base",
        f"{len(problems)} of {len(rows)} memory bases record ingested messages their knowledge base does not hold",
    )


# ---- authorization -------------------------------------------------------------


async def check_authorization(session: AsyncSession) -> CheckResult:
    """Does every role assignment resolve, and did each one compile into a policy rule?

    An authorization plugin compiles assignments into Casbin ``g`` rules and skips
    any whose role it cannot find, with only a log warning. The user keeps an
    assignment that looks right and grants nothing.
    """
    from langflow.services.database.models.auth.authz import AuthzRole, AuthzRoleAssignment, CasbinRule

    role_ids = set((await session.exec(select(AuthzRole.id))).all())
    assignments = (
        await session.exec(select(AuthzRoleAssignment.id, AuthzRoleAssignment.role_id, AuthzRoleAssignment.user_id))
    ).all()
    problems = [
        f"assignment {assignment_id}: role {role_id} does not exist"
        for assignment_id, role_id, _ in assignments
        if role_id not in role_ids
    ]

    compiled = (await session.exec(select(func.count()).select_from(CasbinRule))).one()
    if compiled == 0:
        # OSS ships no plugin, so nothing compiles a policy and there is nothing to compare.
        note = "no compiled policy in casbin_rule, so assignments were not compared with it"
    else:
        # A plugin may compile one assignment into several rules (one per domain, say),
        # so compare who holds a role, not how many rules there are.
        with_role = set(
            (
                await session.exec(
                    select(CasbinRule.v0).where(CasbinRule.ptype == "g", CasbinRule.v1.like("role:%")).distinct()
                )
            ).all()
        )
        assigned = {f"user:{user_id}" for _, _, user_id in assignments}
        missing = sorted(assigned - with_role)
        note = f"{len(assigned) - len(missing)} of {len(assigned)} assigned users have a compiled role rule"
        problems.extend(
            f"{subject} has a role assignment but no compiled role rule: the policy sync skipped it or is stale"
            for subject in missing
        )
    return _result(
        "authorization",
        problems,
        f"{len(assignments)} role assignments, all resolve; {note}",
        f"{len(problems)} authorization problems",
    )
