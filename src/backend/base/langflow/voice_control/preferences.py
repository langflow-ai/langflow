"""The person's model choices for the voice assistant, kept with their other model settings."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from lfx.base.models.unified_models.credentials import model_status_key
from lfx.base.models.voice_account import DEFAULT_ACTION_MODEL
from lfx.base.models.voice_constants import VOICE_MODEL_TYPE

from langflow.services.deps import get_variable_service
from langflow.services.variable.constants import GENERIC_TYPE
from langflow.services.variable.service import DatabaseVariableService
from langflow.voice_control.actions import ActionModel

if TYPE_CHECKING:
    from langflow.api.utils import CurrentActiveUser, DbSession

# The variables API leaves out names of this shape.
ACTION_MODEL_VAR = "__voice_action_model__"
_DEFAULT = ActionModel("OpenAI", DEFAULT_ACTION_MODEL)


async def read_action_model(session: DbSession, user: CurrentActiveUser) -> ActionModel:
    service = get_variable_service()
    if not isinstance(service, DatabaseVariableService):
        return _DEFAULT
    try:
        saved = await service.get_variable_object(user_id=user.id, name=ACTION_MODEL_VAR, session=session)
    except ValueError:
        return _DEFAULT
    try:
        choice = json.loads(saved.value or "")
        return ActionModel(choice["provider"], choice["name"])
    except (ValueError, KeyError, TypeError):
        return _DEFAULT


async def save_action_model(session: DbSession, user: CurrentActiveUser, model: ActionModel) -> None:
    from langflow.services.database.models.variable.model import VariableUpdate

    service = get_variable_service()
    if not isinstance(service, DatabaseVariableService):
        msg = "Model choices need the database variable service."
        raise TypeError(msg)
    value = json.dumps({"provider": model.provider, "name": model.name})
    try:
        saved_id = (await service.get_variable_object(user_id=user.id, name=ACTION_MODEL_VAR, session=session)).id
    except ValueError:
        saved_id = None
    if saved_id is None:
        await service.create_variable(
            user_id=user.id, name=ACTION_MODEL_VAR, value=value, type_=GENERIC_TYPE, session=session
        )
        return
    await service.update_variable_fields(
        user_id=user.id,
        variable_id=saved_id,
        variable=VariableUpdate(id=saved_id, name=ACTION_MODEL_VAR, value=value, type=GENERIC_TYPE),
        session=session,
    )


async def replace_voice_model(
    session: DbSession, user: CurrentActiveUser, enabled: set[str], provider: str, old: str, new: str
) -> None:
    """Move the switch to the model that took over, so Model Providers shows the one in use."""
    from langflow.api.v1.models import ENABLED_MODELS_VAR, _save_model_list_variable

    service = get_variable_service()
    if not isinstance(service, DatabaseVariableService):
        return
    kept = enabled - {model_status_key(provider, old, VOICE_MODEL_TYPE)}
    kept.add(model_status_key(provider, new, VOICE_MODEL_TYPE))
    await _save_model_list_variable(service, session, user, ENABLED_MODELS_VAR, kept)
