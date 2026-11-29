from lfx.schema.dotdict import dotdict
from lfx.utils.component_utils import set_current_fields, set_field_advanced


def _build_config() -> dotdict:
    return dotdict(
        {
            "message": {"show": False, "advanced": True},
            "session_id": {"show": False, "advanced": True},
            "n_messages": {"show": True, "advanced": False},
        }
    )


ACTION_FIELDS = {"Store": ["message", "session_id"], "Retrieve": ["n_messages", "session_id"]}


def test_shared_field_stays_visible_for_selected_action():
    result = set_current_fields(_build_config(), ACTION_FIELDS, selected_action="Store", default_fields=None)

    assert result["message"]["show"] is True
    assert result["session_id"]["show"] is True
    assert result["n_messages"]["show"] is False


def test_shared_field_stays_visible_when_other_action_selected():
    result = set_current_fields(_build_config(), ACTION_FIELDS, selected_action="Retrieve", default_fields=None)

    assert result["n_messages"]["show"] is True
    assert result["session_id"]["show"] is True
    assert result["message"]["show"] is False


def test_shared_field_with_set_field_advanced():
    result = set_current_fields(
        _build_config(),
        ACTION_FIELDS,
        selected_action="Store",
        default_fields=None,
        func=set_field_advanced,
        default_value=True,
    )

    assert result["message"]["advanced"] is False
    assert result["session_id"]["advanced"] is False
    assert result["n_messages"]["advanced"] is True
