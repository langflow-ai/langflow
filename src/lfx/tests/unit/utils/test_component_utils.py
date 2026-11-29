from lfx.schema.dotdict import dotdict
from lfx.utils.component_utils import set_current_fields


def _build_config(*names: str) -> dotdict:
    return dotdict({name: {"show": False} for name in names})


def test_set_current_fields_keeps_fields_shared_with_other_actions_visible():
    build_config = _build_config("message", "session_id", "n_messages")
    action_fields = {"Store": ["message", "session_id"], "Retrieve": ["n_messages", "session_id"]}

    result = set_current_fields(build_config, action_fields, selected_action="Store", default_fields=[])

    assert result["message"]["show"] is True
    assert result["session_id"]["show"] is True
    assert result["n_messages"]["show"] is False


def test_set_current_fields_shared_field_visible_for_either_action():
    action_fields = {"Store": ["message", "session_id"], "Retrieve": ["n_messages", "session_id"]}

    result = set_current_fields(
        _build_config("message", "session_id", "n_messages"),
        action_fields,
        selected_action="Retrieve",
        default_fields=[],
    )

    assert result["n_messages"]["show"] is True
    assert result["session_id"]["show"] is True
    assert result["message"]["show"] is False
