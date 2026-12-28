"""handle_model_input_update must honor the ModelInput string contract.

Bug (real user): the assistant built a flow whose Agent ``model`` was
configured as the bare string "gpt-5.4". On canvas mount the frontend
POSTs /custom_component/update for the model field; this function then
did ``field_value[0]["name"]`` on the string ("g"["name"]) and raised
``TypeError: string indices must be integers, not 'str'`` -> the
"Error while updating the Component" toast. ModelInput documents
"single string ... auto-converted to list", and
``normalize_model_names_to_dicts`` exists for exactly this — it was
just never called here.
"""

from __future__ import annotations

import pytest
from lfx.base.models.unified_models.build_config import drop_previous_provider_key, handle_model_input_update


class _Comp:
    user_id = None
    cache: dict = {}


def _no_options(user_id=None):  # noqa: ARG001
    return []


class TestHandleModelInputUpdateStringValue:
    def test_should_not_crash_and_should_normalize_when_model_value_is_a_bare_string(self):
        # Exactly the shape configure_component persisted from the LLM tool call.
        build_config = {"model": {"value": "gpt-5.4", "options": []}}

        result = handle_model_input_update(
            component=_Comp(),
            build_config=build_config,
            field_value="gpt-5.4",
            field_name="model",
            cache_key_prefix="language_model_options_tool_calling",
            get_options_func=_no_options,
        )

        value = result["model"]["value"]
        # Must be coerced to the list-of-dicts shape, never left a string.
        assert isinstance(value, list)
        assert value
        assert isinstance(value[0], dict)
        assert value[0]["name"] == "gpt-5.4"

    def test_should_leave_a_proper_list_of_dicts_value_working(self):
        proper = [{"name": "gpt-4o", "provider": "OpenAI"}]
        build_config = {"model": {"value": proper, "options": []}}

        result = handle_model_input_update(
            component=_Comp(),
            build_config=build_config,
            field_value=proper,
            field_name="model",
            cache_key_prefix="language_model_options_tool_calling",
            get_options_func=_no_options,
        )

        # The already-correct shape must not be mangled.
        assert isinstance(result["model"]["value"], list)
        assert result["model"]["value"][0]["name"] == "gpt-4o"

    def test_should_not_turn_an_empty_string_value_into_a_bogus_model(self):
        build_config = {"model": {"value": "", "options": []}}

        result = handle_model_input_update(
            component=_Comp(),
            build_config=build_config,
            field_value="",
            field_name="model",
            cache_key_prefix="language_model_options_tool_calling",
            get_options_func=_no_options,
        )

        # Empty stays empty (reset), NOT [{"name": ""}].
        assert result["model"]["value"] in ("", [])


OPENAI = {"name": "gpt-4o", "provider": "OpenAI", "metadata": {}}
ANTHROPIC = {"name": "claude-opus-5", "provider": "Anthropic", "metadata": {}}
WATSONX = {"name": "granite", "provider": "IBM WatsonX", "metadata": {}}
KEYS = [
    pytest.param({"value": "typed-key", "load_from_db": False}, id="typed-key"),
    pytest.param({"value": "OPENAI_API_KEY", "load_from_db": True}, id="global-variable"),
]


class TestKeyOfThePreviousProvider:
    """An API key belongs to the provider it was entered for (LE-3716)."""

    @staticmethod
    def _update(saved, selected, key, *, field_name="model"):
        build_config = {
            "model": {"value": saved, "options": []},
            "api_key": {"show": True, "_input_type": "SecretStrInput", **key},
            "project_id": {"show": True, "value": "my-project"},
        }
        component = _Comp()
        component.cache = {}
        return handle_model_input_update(
            component=component,
            build_config=build_config,
            field_value=selected,
            field_name=field_name,
            get_options_func=lambda user_id=None: [OPENAI, ANTHROPIC, WATSONX],  # noqa: ARG005
        )

    @pytest.mark.parametrize("key", KEYS)
    def test_is_dropped_when_another_provider_is_picked(self, key):
        result = self._update([OPENAI], [ANTHROPIC], key)

        assert result["api_key"]["show"] is True
        assert result["api_key"]["value"] == ""
        assert result["api_key"]["load_from_db"] is False
        assert result["project_id"]["value"] == "my-project"

    @pytest.mark.parametrize("key", KEYS)
    def test_is_kept_for_another_model_of_the_same_provider(self, key):
        result = self._update([{**OPENAI, "name": "gpt-4o-mini"}], [OPENAI], key)

        assert result["api_key"]["value"] == key["value"]
        assert result["api_key"]["load_from_db"] is key["load_from_db"]

    def test_is_kept_across_the_two_names_of_one_provider(self):
        saved = {**WATSONX, "provider": "IBM watsonx.ai"}
        result = self._update([saved], [WATSONX], {"value": "typed-key", "load_from_db": False})

        assert result["api_key"]["value"] == "typed-key"

    @pytest.mark.parametrize("previous", ["", [], None])
    def test_a_key_entered_before_the_first_model_is_kept(self, previous):
        build_config = {"api_key": {"value": "typed-key", "load_from_db": False}}
        drop_previous_provider_key(build_config, previous=previous, selected=[OPENAI])

        assert build_config["api_key"]["value"] == "typed-key"

    @pytest.mark.parametrize(
        ("selected", "expected"), [("gpt-4o-mini", "typed-key"), ("claude-opus-5", ""), ("not-in-the-catalog", "")]
    )
    def test_a_bare_model_name_is_resolved_to_its_provider(self, selected, expected):
        build_config = {"api_key": {"value": "typed-key", "load_from_db": False}}
        drop_previous_provider_key(build_config, previous="gpt-4o", selected=selected)

        assert build_config["api_key"]["value"] == expected

    def test_a_key_entered_after_the_switch_is_kept(self):
        build_key = {"value": "typed-key", "load_from_db": False}
        result = self._update([ANTHROPIC], "typed-key", build_key, field_name="api_key")

        assert result["api_key"]["value"] == "typed-key"
