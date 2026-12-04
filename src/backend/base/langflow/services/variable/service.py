from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import TYPE_CHECKING
from uuid import UUID

from lfx.log.logger import logger
from lfx.services.authorization.base import ExecutionPrincipal, ResourceVisibilityScope
from lfx.services.settings.constants import AGENTIC_VARIABLES
from lfx.services.variable import VariableNotFoundError
from lfx.services.variable.exceptions import RuntimeVariableError
from sqlalchemy.exc import IntegrityError
from sqlmodel import col, false, func, select, update

from langflow.services.auth import utils as auth_utils
from langflow.services.base import Service
from langflow.services.database.models.variable.model import Variable, VariableCreate, VariableRead, VariableUpdate
from langflow.services.deletion_hooks import (
    RESOURCE_VARIABLE,
    DeletionContext,
    run_post_deletion_after_commit,
    run_pre_deletion_hooks,
)
from langflow.services.variable.base import VariableService
from langflow.services.variable.constants import (
    CREDENTIAL_TYPE,
    GENERIC_TYPE,
    OAUTH_REGISTRATION_VARIABLE_PREFIX,
    is_oauth_registration_variable,
)
from langflow.services.variable.runtime_policy import (
    RuntimeVariable,
    env_import_allowed,
    guard_variable_mutation,
    resolve_runtime_variable,
    resolve_runtime_variables,
    runtime_variables_policy_enabled,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from lfx.services.settings.service import SettingsService
    from pydantic import SecretStr
    from sqlmodel.ext.asyncio.session import AsyncSession


def has_variable_value(variable: Variable) -> bool:
    """Return whether a variable has a usable value without exposing credentials."""
    if not variable.value:
        return False
    if variable.type != CREDENTIAL_TYPE:
        return bool(variable.value.strip())
    try:
        decrypted_value = auth_utils.decrypt_api_key(variable.value)
    except Exception:  # noqa: BLE001
        return False
    return bool(decrypted_value and decrypted_value.strip())


def _ensure_user_variable(name: str | None) -> None:
    """Reject instance OAuth storage names before ordinary variable mutations."""
    if is_oauth_registration_variable(name):
        msg = "OAuth registrations must be managed from Connections settings."
        raise ValueError(msg)


class _SweepConflictError(Exception):
    """A concurrent import created a row after the sweep's lookup; retry the sweep once."""


class DatabaseVariableService(VariableService, Service):
    def __init__(self, settings_service: SettingsService):
        self.settings_service = settings_service

    async def initialize_all_user_variables(self) -> None:
        """Import environment defaults for existing users independently of their login method.

        Page through user IDs and commit each user's imports separately to bound
        memory usage and transaction duration during startup.
        """
        settings = self.settings_service.settings
        if not settings.store_environment_variables or not any(
            os.environ.get(name, "").strip() for name in settings.variables_to_get_from_environment
        ):
            return

        from lfx.base.models.unified_models import get_model_provider_metadata

        from langflow.services.database.models.user.model import User
        from langflow.services.deps import session_scope

        secret_names = {
            variable["variable_key"]
            for provider in get_model_provider_metadata().values()
            for variable in provider.get("variables", [])
            if variable.get("is_secret") and variable.get("variable_key")
        }
        if not any(
            (value := os.environ.get(name, "").strip()) and not (name in secret_names and value.lower() == "dummy")
            for name in settings.variables_to_get_from_environment
        ):
            return

        last_user_id: UUID | None = None
        failed_users = 0
        while True:
            async with session_scope() as session:
                query = select(User.id).order_by(User.id).limit(100)
                if last_user_id is not None:
                    query = query.where(User.id > last_user_id)
                user_ids = (await session.exec(query)).all()
            if not user_ids:
                break
            for user_id in user_ids:
                try:
                    async with session_scope() as session:
                        await self.initialize_user_variables(user_id, session)
                except Exception:  # noqa: BLE001
                    failed_users += 1
                    await logger.aexception("Environment variable import failed for user %s; continuing", user_id)
            last_user_id = user_ids[-1]
        if failed_users:
            # Let the startup gate remain incomplete so workers can retry a
            # partial master sweep, after all other users have been processed.
            msg = f"Environment variable import failed for {failed_users} users"
            raise RuntimeError(msg)

    async def get_default_field_bindings(
        self,
        user_id: UUID | str,
        session: AsyncSession,
    ) -> list[tuple[str, list[str] | None]]:
        """Read only names and default fields; never materialize variable values."""
        stmt = (
            select(Variable.name, Variable.default_fields)
            .where(
                Variable.user_id == user_id,
                func.substr(Variable.name, 1, len(OAUTH_REGISTRATION_VARIABLE_PREFIX))
                != OAUTH_REGISTRATION_VARIABLE_PREFIX,
            )
            .order_by(col(Variable.name), col(Variable.id))
        )
        return [(name, default_fields) for name, default_fields in (await session.exec(stmt)).all() if name]

    async def _load_existing_variables(self, user_id: UUID | str, session: AsyncSession) -> dict[str, Variable]:
        """Fetch every candidate variable row in a single SELECT for the import sweep.

        One row per name: when a pre-migration database still holds duplicate
        rows for a name, the first row wins, matching the old per-name
        ``.first()`` lookup.
        """
        candidate_names = [
            name
            for name in self.settings_service.settings.variables_to_get_from_environment
            if not is_oauth_registration_variable(name)
        ]
        if not candidate_names:
            return {}
        # Callers may pass a plain string id (e.g. login flows); the UUID
        # column needs a UUID instance, otherwise the bind fails with
        # "'str' object has no attribute 'hex'".
        user_id = UUID(str(user_id))
        query = (
            select(Variable)
            .where(Variable.user_id == user_id, col(Variable.name).in_(candidate_names))
            .execution_options(populate_existing=True)
        )
        existing: dict[str, Variable] = {}
        for row in (await session.exec(query)).all():
            if row.name and row.name not in existing:
                existing[row.name] = row
        return existing

    async def initialize_user_variables(self, user_id: UUID | str, session: AsyncSession) -> None:
        """Import allowed environment defaults without replacing user edits or exposing OAuth storage."""
        if not self.settings_service.settings.store_environment_variables:
            await logger.adebug("Skipping environment variable storage.")
            return
        if not await env_import_allowed(user_id):
            await logger.adebug("Skipping environment variable import for account %s.", user_id)
            return
        await guard_variable_mutation(session=session, user_id=user_id)

        # Import provider metadata to identify placeholder API-key values and
        # enforce provider-governance policy for environment imports.
        try:
            from lfx.base.models.unified_models import get_model_provider_metadata
            from lfx.services.model_provider_policy import ModelProviderPolicyPurpose, resolve_model_provider_policy

            from langflow.services.database.models.user.model import User

            var_to_provider = {}
            provider_variables = {}
            metadata = get_model_provider_metadata()
            # FOR NO KEY UPDATE serializes same-user imports and account
            # writes, while allowing the foreign-key lock of a concurrent
            # login's refresh-session insert. FOR UPDATE can deadlock with
            # that insert and the login's subsequent last-login update.
            principal = await session.get(User, UUID(str(user_id)), with_for_update={"key_share": True})
            for provider, meta in metadata.items():
                for var in meta.get("variables", []):
                    var_key = var.get("variable_key")
                    if var_key:
                        var_to_provider[var_key] = provider
                        provider_variables[var_key] = var
            provider_policy = resolve_model_provider_policy(
                user_id=user_id,
                providers=metadata,
                purpose=ModelProviderPolicyPurpose.CONFIGURE,
                attributes={"is_superuser": bool(principal and principal.is_superuser)},
            )
        except Exception:  # noqa: BLE001
            await logger.aexception("Could not resolve model-provider metadata; skipping environment variable import")
            return

        # One batched lookup per sweep attempt instead of one SELECT per
        # variable name; the loop below only reads from this map. A
        # concurrent import can fail the sweep with a unique-key conflict:
        # the failed flush poisons the session, so the whole sweep is
        # retried once with a fresh lookup (the concurrent row is visible
        # then, so the conflict does not recur) instead of dropping the
        # rows imported earlier in this sweep. A savepoint per insert
        # cannot do this on SQLite: SQLAlchemy never sends a real BEGIN
        # there, so the savepoint is the outermost one and RELEASE
        # commits the sweep early, breaking per-user atomicity.
        for _sweep_attempt in range(2):
            existing_variables = await self._load_existing_variables(user_id, session)
            try:
                for var_name in self.settings_service.settings.variables_to_get_from_environment:
                    if is_oauth_registration_variable(var_name):
                        continue
                    # Check if session is still usable before processing each variable
                    if not session.is_active:
                        await logger.awarning(
                            "Session is no longer active during variable initialization. "
                            "Some environment variables may not have been processed."
                        )
                        break

                    provider_name = var_to_provider.get(var_name)
                    if provider_name is not None and not provider_policy.allows(provider_name):
                        continue

                    if var_name in os.environ and os.environ[var_name].strip():
                        value = os.environ[var_name].strip()

                        # Skip placeholder/test values like "dummy" for API key variables only
                        # This prevents test environments from overwriting user-configured model provider keys
                        var_info = provider_variables.get(var_name, {})
                        is_provider_variable = bool(var_info)
                        is_secret_variable = var_info.get("is_secret", False)

                        if is_provider_variable and is_secret_variable and value.lower() == "dummy":
                            await logger.adebug(
                                f"Skipping API key variable {var_name} with placeholder value 'dummy' "
                                "to preserve user configuration"
                            )
                            continue

                        existing = existing_variables.get(var_name)

                        try:
                            if existing:
                                if existing.type != CREDENTIAL_TYPE or existing.is_environment_managed is False:
                                    continue
                                if existing.is_environment_managed is None:
                                    await self._adopt_environment_variable(existing, value, session)
                                elif existing.created_at is not None and existing.updated_at == existing.created_at:
                                    await self._update_environment_variable(existing, value, session)
                                else:
                                    # Older workers cannot write the origin flag. A
                                    # changed timestamp still protects their user edits.
                                    await logger.adebug("Preserving variable %s modified by an older worker", var_name)
                            else:
                                try:
                                    variable = await self.create_variable(
                                        user_id=user_id,
                                        name=var_name,
                                        value=value,
                                        # Model Providers resolve these at runtime; Apply To Fields is user-owned.
                                        default_fields=[],
                                        type_=CREDENTIAL_TYPE,
                                        session=session,
                                    )
                                    variable.is_environment_managed = True
                                    # Keep the timestamp marker to detect edits by older
                                    # workers during a rolling upgrade.
                                    variable.updated_at = variable.created_at
                                    session.add(variable)
                                    await session.flush()
                                except IntegrityError:
                                    # A concurrent startup/login import created the row
                                    # after the batched lookup; the unique key is the
                                    # backstop. The failed flush leaves the session
                                    # unusable, so the sweep is retried once below
                                    # with a fresh lookup instead of dropping the
                                    # rows imported earlier in this sweep.
                                    raise _SweepConflictError(var_name) from None
                            await logger.adebug(f"Processed {var_name} variable from environment.")
                        except _SweepConflictError:
                            raise
                        except Exception as e:  # noqa: BLE001
                            await logger.aexception(f"Error processing {var_name} variable: {e!s}")
                            # If session got rolled back due to error, stop processing
                            if not session.is_active:
                                await logger.awarning(
                                    f"Session rolled back after error processing {var_name}. "
                                    "Stopping variable initialization."
                                )
                                break
            except _SweepConflictError as exc:
                # The failed flush left the session unusable; roll back
                # and retry once with a fresh lookup.
                await session.rollback()
                if _sweep_attempt == 1:
                    await logger.awarning(
                        f"Skipping environment variable import for user {user_id}: "
                        f"concurrent import conflicted twice for {exc}."
                    )
                    break
                await logger.adebug(f"Retrying environment variable import after concurrent conflict for {exc}.")
                continue
            break

    async def _adopt_environment_variable(self, variable: Variable, value: str, session: AsyncSession) -> None:
        """Adopt an unknown legacy credential only while it matches the environment."""
        if auth_utils.decrypt_api_key(variable.value) != value:
            return
        created_at = variable.created_at or datetime.now(timezone.utc)
        statement = (
            update(Variable)
            .where(
                Variable.id == variable.id,
                Variable.user_id == variable.user_id,
                Variable.name == variable.name,
                Variable.type == CREDENTIAL_TYPE,
                col(Variable.is_environment_managed).is_(None),
                Variable.updated_at == variable.updated_at,
                Variable.value == variable.value,
            )
            .values(is_environment_managed=True, created_at=created_at, updated_at=created_at)
            .execution_options(synchronize_session=False)
        )
        await session.exec(statement)
        await session.refresh(variable)

    async def _update_environment_variable(self, variable: Variable, value: str, session: AsyncSession) -> None:
        """Rotate a managed credential only if no concurrent edit changed the row."""
        if auth_utils.decrypt_api_key(variable.value) == value:
            return
        statement = (
            update(Variable)
            .where(
                Variable.id == variable.id,
                Variable.user_id == variable.user_id,
                Variable.name == variable.name,
                Variable.type == CREDENTIAL_TYPE,
                col(Variable.is_environment_managed).is_(True),
                Variable.created_at == variable.created_at,
                Variable.updated_at == variable.updated_at,
                Variable.value == variable.value,
            )
            .values(value=auth_utils.encrypt_api_key(value, settings_service=self.settings_service))
            .execution_options(synchronize_session=False)
        )
        await session.exec(statement)
        await session.refresh(variable)

    async def get_variable_object(
        self,
        user_id: UUID | str,
        name: str,
        session: AsyncSession,
    ) -> Variable:
        """Load a nonempty owned variable without exposing reserved registration storage."""
        if is_oauth_registration_variable(name):
            msg = f"{name} variable not found."
            raise VariableNotFoundError(msg)
        # we get the credential from the database
        stmt = select(Variable).where(Variable.user_id == user_id, Variable.name == name)
        variable = (await session.exec(stmt)).first()

        if not variable or not variable.value:
            msg = f"{name} variable not found."
            raise VariableNotFoundError(msg)

        return variable

    async def get_account_bound_variable(
        self,
        user_id: UUID | str,
        name: str,
        field: str,
        session: AsyncSession,
    ) -> RuntimeVariable | None:
        """Resolve deployment accounts before any shared or request override."""
        if is_oauth_registration_variable(name):
            msg = "OAuth registrations are unavailable to flow variables."
            raise RuntimeVariableError(msg, reason="reserved_variable")
        return await resolve_runtime_variable(
            user_id=UUID(str(user_id)), name=name, field=field, session=session, settings=self.settings_service
        )

    async def get_variable(
        self,
        user_id: UUID | str,
        name: str,
        field: str,
        session: AsyncSession,
    ) -> str | SecretStr:
        bound = await self.get_account_bound_variable(user_id, name, field, session)
        if bound is not None:
            return bound.value
        # we get the credential from the database
        # credential = session.query(Variable).filter(Variable.user_id == user_id, Variable.name == name).first()
        try:
            variable = await self.get_variable_object(user_id, name, session)
        except VariableNotFoundError as owned_lookup_error:
            # Runtime resolution may use an explicitly shared variable, but it
            # must never broaden administrative get/update/delete lookups. An
            # owned variable wins on name collisions; otherwise require one
            # unambiguous READ-visible row from the authorization plugin.
            from langflow.services.deps import get_authorization_service

            authz = get_authorization_service()
            if not await authz.is_enabled() or not await authz.supports_cross_user_fetch():
                raise
            dependency_context = {"execution_principal": ExecutionPrincipal(kind="actor", user_id=str(user_id))}
            get_visibility = getattr(authz, "get_resource_visibility", None)
            if get_visibility is None:
                # Compatibility for duck-typed authorization services that
                # predate ResourceVisibilityScope.
                visible_ids = await authz.list_visible_resource_ids(
                    user_id=UUID(str(user_id)),
                    resource_type="variable",
                    domain="*",
                    act="read",
                    context=dependency_context,
                )
                visibility = None if visible_ids is None else ResourceVisibilityScope(resource_ids=tuple(visible_ids))
            else:
                visibility = await get_visibility(
                    user_id=UUID(str(user_id)),
                    resource_type="variable",
                    domain="*",
                    act="read",
                    context=dependency_context,
                )
            if visibility is None:
                raise

            from langflow.services.authorization.listing import restrict_to_owned_or_visible_scope

            shared_stmt = restrict_to_owned_or_visible_scope(
                select(Variable).where(Variable.name == name, Variable.user_id != user_id),
                id_column=Variable.id,
                owner_clause=false(),
                visibility=visibility,
            )
            shared_variables = list((await session.exec(shared_stmt)).all())
            if not shared_variables:
                raise
            if len(shared_variables) > 1:
                msg = f"Multiple shared variables named '{name}' are visible; use an owned variable with that name."
                raise ValueError(msg) from owned_lookup_error
            variable = shared_variables[0]

        if variable.type == CREDENTIAL_TYPE and field == "session_id":
            msg = (
                f"variable {name} of type 'Credential' cannot be used in a Session ID field "
                "because its purpose is to prevent the exposure of values."
            )
            raise TypeError(msg)

        # Only decrypt CREDENTIAL type variables; GENERIC variables are stored as plain text.
        # CREDENTIAL values are wrapped in pydantic.SecretStr so that any consumer that echoes
        # the value through a stringification path (Message.text, status, traces, logs) gets
        # "**********" instead of the raw secret. Consumers that genuinely need the raw value
        # call .get_secret_value() at the boundary (e.g. provider client construction).
        if variable.type == CREDENTIAL_TYPE:
            from pydantic import SecretStr

            decrypted = auth_utils.decrypt_api_key(variable.value)
            if not decrypted:
                msg = (
                    f"Could not decrypt credential variable '{name}'. The stored value cannot be "
                    "decrypted with the current LANGFLOW_SECRET_KEY — it may have been encrypted "
                    "with a different key."
                )
                raise ValueError(msg)
            return SecretStr(decrypted)
        # GENERIC type - return as-is
        return variable.value

    async def get_all(
        self,
        user_id: UUID | str,
        session: AsyncSession,
        *,
        visibility: ResourceVisibilityScope | None = None,
        include_empty_names: set[str] | None = None,
    ) -> list[VariableRead]:
        """Return visible user-variable metadata without credentials or reserved registration rows."""
        stmt = (
            select(Variable)
            .where(
                func.substr(Variable.name, 1, len(OAUTH_REGISTRATION_VARIABLE_PREFIX))
                != OAUTH_REGISTRATION_VARIABLE_PREFIX
            )
            .order_by(col(Variable.name), col(Variable.id))
        )
        if visibility is None:
            stmt = stmt.where(Variable.user_id == user_id)
        else:
            from langflow.services.authorization.listing import restrict_to_owned_or_visible_scope

            # Variable has no canonical workspace/project columns, so
            # domain-only grants intentionally remain owner-scoped.
            stmt = restrict_to_owned_or_visible_scope(
                stmt,
                id_column=Variable.id,
                owner_clause=Variable.user_id == user_id,
                visibility=visibility,
            )
        variables = list((await session.exec(stmt)).all())
        include_empty_names = include_empty_names or set()
        variables_read = []
        for variable in variables:
            is_owner = str(variable.user_id) == str(user_id)
            value = None
            if variable.type == GENERIC_TYPE and is_owner:
                if not variable.value and variable.name not in include_empty_names:
                    if variable.name in AGENTIC_VARIABLES:
                        await logger.adebug(
                            "Agentic placeholder variable '%s' has no stored value — skipping.", variable.name
                        )
                    else:
                        await logger.awarning("Variable '%s' has no stored value — skipping.", variable.name)
                    continue
                if variable.value:
                    # Security defense-in-depth: a GENERIC variable is stored as plain text, so its
                    # value must never be a Fernet token. If it is (e.g. a CREDENTIAL row that was
                    # relabeled GENERIC), do NOT decrypt-and-return it — that would leak the secret.
                    if isinstance(variable.value, str) and variable.value.startswith("gAAAAA"):
                        await logger.awarning(
                            "Skipping variable '%s': a GENERIC variable holds ciphertext "
                            "(likely a CREDENTIAL row relabeled GENERIC); not decrypting or returning it.",
                            variable.name,
                        )
                        continue
                    value = auth_utils.decrypt_api_key(variable.value)
                    if not value:
                        await logger.awarning(
                            "Variable '%s' could not be decrypted — likely encrypted with a different "
                            "LANGFLOW_SECRET_KEY. Skipping.",
                            variable.name,
                        )
                        continue
                else:
                    # Optional settings use an empty value as a meaningful reset
                    # while retaining the row UUID.
                    value = ""

            # Model validate will set value to None if credential type
            variable_read = VariableRead.model_validate(variable, from_attributes=True)
            variable_read.has_value = has_variable_value(variable)
            variable_read.is_owner = is_owner
            # Deliberately conservative: resource owners can manage shares.
            # Enterprise may authorize additional administrators server-side,
            # but the list UI must not show a re-share control to recipients.
            variable_read.can_manage_shares = is_owner
            # Shared values are usable only inside runtime variable resolution;
            # API list responses expose metadata but never plaintext values.
            if variable.type == GENERIC_TYPE and is_owner:
                variable_read.value = value
            elif not is_owner:
                variable_read.value = None

            variables_read.append(variable_read)
        return variables_read

    @staticmethod
    def account_bound_variables_enabled() -> bool:
        return runtime_variables_policy_enabled()

    async def get_account_bound_variables(
        self,
        user_id: UUID | str,
        session: AsyncSession,
    ) -> dict[str, str] | None:
        """Return an authoritative account map, or None for an unmanaged account."""
        variables = await resolve_runtime_variables(user_id=user_id, session=session, settings=self.settings_service)
        if variables is None:
            return None
        return {name: value for name, value in variables.items() if not is_oauth_registration_variable(name)}

    async def get_all_decrypted_variables(
        self,
        user_id: UUID | str,
        session: AsyncSession,
    ) -> dict[str, str]:
        """Get all variables for a user with decrypted values.

        Args:
            user_id: The user ID to get variables for
            session: Database session

        Returns:
            Dictionary mapping variable names to decrypted values
        """
        bound = await self.get_account_bound_variables(user_id=user_id, session=session)
        if bound is not None:
            return bound
        # Convert string to UUID if needed for SQLAlchemy query
        user_id_uuid = UUID(user_id) if isinstance(user_id, str) else user_id
        stmt = select(Variable).where(
            Variable.user_id == user_id_uuid,
            func.substr(Variable.name, 1, len(OAUTH_REGISTRATION_VARIABLE_PREFIX))
            != OAUTH_REGISTRATION_VARIABLE_PREFIX,
        )
        variables = (await session.exec(stmt)).all()

        result = {}
        for var in variables:
            if var.name and var.value:
                try:
                    decrypted_value = auth_utils.decrypt_api_key(var.value)
                except Exception as e:  # noqa: BLE001
                    await logger.awarning(f"Decryption failed for variable '{var.name}': {e}. Skipping")
                    continue

                if not decrypted_value:
                    await logger.awarning(f"Decryption returned empty for variable '{var.name}'. Skipping")
                    continue

                result[var.name] = decrypted_value

        return result

    async def get_variable_by_id(
        self,
        user_id: UUID | str,
        variable_id: UUID | str,
        session: AsyncSession,
    ) -> Variable:
        """Resolve only owned user variables and hide reserved registration identifiers."""
        query = select(Variable).where(Variable.id == variable_id, Variable.user_id == user_id)
        variable = (await session.exec(query)).first()
        if not variable or is_oauth_registration_variable(variable.name):
            msg = f"{variable_id} variable not found."
            raise ValueError(msg)
        return variable

    async def list_variables(self, user_id: UUID | str, session: AsyncSession) -> list[str | None]:
        """List variable names, including empty assistant defaults for startup checks."""
        variables = await self.get_all(user_id=user_id, session=session, include_empty_names=set(AGENTIC_VARIABLES))
        return [variable.name for variable in variables if variable]

    async def get_available_variable_names(
        self,
        user_id: UUID | str,
        names: set[str],
        session: AsyncSession,
    ) -> set[str]:
        """Return requested variable names that have a usable owned value.

        Args:
            user_id: The user whose variables should be checked.
            names: Variable names to check.
            session: Database session.

        Returns:
            Names whose stored values are non-empty and, for credentials, decryptable.
        """
        if not names:
            return set()

        stmt = select(Variable).where(
            Variable.user_id == user_id,
            col(Variable.name).in_(names),
            func.substr(Variable.name, 1, len(OAUTH_REGISTRATION_VARIABLE_PREFIX))
            != OAUTH_REGISTRATION_VARIABLE_PREFIX,
        )
        variables = (await session.exec(stmt)).all()
        return {variable.name for variable in variables if has_variable_value(variable)}

    async def update_variable(
        self,
        user_id: UUID | str,
        name: str,
        value: str,
        session: AsyncSession,
    ):
        """Replace an owned user value and encrypt it when its type is Credential."""
        _ensure_user_variable(name)
        await guard_variable_mutation(session=session, user_id=user_id)
        stmt = (
            select(Variable)
            .where(Variable.user_id == user_id, Variable.name == name)
            .execution_options(populate_existing=True)
        )
        variable = (await session.exec(stmt)).first()
        if not variable:
            msg = f"{name} variable not found."
            raise ValueError(msg)

        # Validate that GENERIC variables don't start with Fernet signature
        if variable.type == GENERIC_TYPE and value.startswith("gAAAAA"):
            msg = (
                f"Generic variable '{name}' cannot start with 'gAAAAA' as this is reserved "
                "for encrypted values. Please use a different value."
            )
            raise ValueError(msg)

        # Only encrypt CREDENTIAL_TYPE variables
        if variable.type == CREDENTIAL_TYPE:
            variable.value = auth_utils.encrypt_api_key(value, settings_service=self.settings_service)
        else:
            variable.value = value
        variable.updated_at = datetime.now(timezone.utc)
        variable.is_environment_managed = False
        session.add(variable)
        await session.flush()
        await session.refresh(variable)
        return variable

    async def update_variable_fields(
        self,
        user_id: UUID | str,
        variable_id: UUID | str,
        variable: VariableUpdate,
        session: AsyncSession,
    ):
        """Apply user-variable edits without reserved renames or unsafe credential type changes."""
        _ensure_user_variable(variable.name)
        await guard_variable_mutation(session=session, user_id=user_id, new_name=variable.name, variable_id=variable_id)
        query = (
            select(Variable)
            .where(Variable.id == variable_id, Variable.user_id == user_id)
            .execution_options(populate_existing=True)
        )
        db_variable = (await session.exec(query)).one()
        _ensure_user_variable(db_variable.name)

        # Security: prevent a CREDENTIAL -> GENERIC type-confusion that would expose the
        # decrypted secret. Credential values are stored as Fernet ciphertext ("gAAAAA...").
        # Relabeling the row GENERIC *without* supplying a fresh value would leave that
        # ciphertext in place; get_all() then decrypts GENERIC values and returns the
        # plaintext (e.g. the server's shared provider keys). Reject that transition.
        resulting_type = variable.type if variable.type is not None else db_variable.type
        if (
            resulting_type == GENERIC_TYPE
            and variable.value is None
            and isinstance(db_variable.value, str)
            and db_variable.value.startswith("gAAAAA")
        ):
            msg = "Cannot change a credential variable to a generic variable without providing a new value."
            raise ValueError(msg)

        # Handle value encryption based on variable type (consistent with update_variable and create_variable)
        if variable.value is not None:
            variable_type = variable.type if variable.type is not None else db_variable.type

            # Validate that GENERIC variables don't start with Fernet signature
            if variable_type == GENERIC_TYPE and variable.value.startswith("gAAAAA"):
                msg = (
                    f"Generic variable '{db_variable.name}' cannot start with 'gAAAAA' as this is reserved "
                    "for encrypted values. Please use a different value."
                )
                raise ValueError(msg)

            # Only encrypt CREDENTIAL_TYPE variables (consistent with update_variable and create_variable)
            if variable_type == CREDENTIAL_TYPE:
                variable.value = auth_utils.encrypt_api_key(variable.value, settings_service=self.settings_service)
            # GENERIC_TYPE variables are stored as plain text

        claims_value = (
            variable.value is not None
            or (variable.name is not None and variable.name != db_variable.name)
            or (variable.type is not None and variable.type != db_variable.type)
        )
        if claims_value:
            db_variable.is_environment_managed = False
        # Apply-to-fields edits must retain the marker on managed credentials.
        if claims_value or db_variable.is_environment_managed is not True:
            db_variable.updated_at = datetime.now(timezone.utc)
        variable_data = variable.model_dump(exclude_unset=True)
        for key, value in variable_data.items():
            setattr(db_variable, key, value)

        session.add(db_variable)
        await session.flush()
        await session.refresh(db_variable)
        return db_variable

    async def delete_variable(
        self,
        user_id: UUID | str,
        name: str,
        session: AsyncSession,
    ) -> None:
        """Remove a named owned user variable while leaving instance OAuth storage protected."""
        _ensure_user_variable(name)
        await guard_variable_mutation(session=session, user_id=user_id)
        stmt = (
            select(Variable)
            .where(Variable.user_id == user_id, Variable.name == name)
            .execution_options(populate_existing=True)
        )
        variable = (await session.exec(stmt)).first()
        if not variable:
            msg = f"{name} variable not found."
            raise ValueError(msg)
        await self._delete_row(session, variable)

    async def delete_variable_by_id(self, user_id: UUID | str, variable_id: UUID, session: AsyncSession) -> None:
        """Delete an owned user-variable row only after checking its reserved storage name."""
        await guard_variable_mutation(session=session, user_id=user_id)
        stmt = (
            select(Variable)
            .where(Variable.user_id == user_id, Variable.id == variable_id)
            .execution_options(populate_existing=True)
        )
        variable = (await session.exec(stmt)).first()
        if not variable:
            msg = f"{variable_id} variable not found."
            raise ValueError(msg)
        _ensure_user_variable(variable.name)
        await self._delete_row(session, variable)

    @staticmethod
    async def _delete_row(session: AsyncSession, variable: Variable) -> None:
        """The one place a variable row is deleted: deletion hooks see it before, and after the session commits."""
        context = DeletionContext(
            resource=RESOURCE_VARIABLE,
            resource_id=variable.id,
            owner_id=variable.user_id,
            name=variable.name,
            session=session,
        )
        await run_pre_deletion_hooks(context)
        await session.delete(variable)
        run_post_deletion_after_commit(session, context)

    async def create_variable(
        self,
        user_id: UUID | str,
        name: str,
        value: str,
        *,
        default_fields: Sequence[str] = (),
        type_: str = CREDENTIAL_TYPE,
        session: AsyncSession,
    ):
        """Store a user-owned value with type-appropriate encryption and reject OAuth storage names."""
        _ensure_user_variable(name)
        await guard_variable_mutation(session=session, user_id=user_id, new_name=name)
        # Validate that GENERIC variables don't start with Fernet signature
        if type_ == GENERIC_TYPE and value.startswith("gAAAAA"):
            msg = (
                f"Generic variable '{name}' cannot start with 'gAAAAA' as this is reserved "
                "for encrypted values. Please use a different value."
            )
            raise ValueError(msg)

        # Only encrypt CREDENTIAL_TYPE variables
        encrypted_value = auth_utils.encrypt_api_key(value) if type_ == CREDENTIAL_TYPE else value
        variable_base = VariableCreate(
            name=name,
            type=type_,
            value=encrypted_value,
            default_fields=list(default_fields),
        )
        variable = Variable.model_validate(
            variable_base, from_attributes=True, update={"user_id": user_id, "is_environment_managed": False}
        )
        session.add(variable)
        await session.flush()
        await session.refresh(variable)
        return variable
