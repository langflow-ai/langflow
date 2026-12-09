from copy import deepcopy
from unittest.mock import patch

import httpx
import pytest
from lfx.base.models.openai_constants import OPENAI_MODELS_DETAILED, OPENAI_REASONING_MODEL_NAMES
from lfx_openai.components.openai.openai_chat_model import OpenAIModelComponent
from openai import NotFoundError

RETIRING_MODELS = ("gpt-5", "gpt-5-mini", "gpt-5-nano")


def template():
    return {
        "code": {"value": "component code"},
        **{field.name: field.to_dict() for field in OpenAIModelComponent.inputs},
    }


@pytest.mark.parametrize("model_name", RETIRING_MODELS)
def test_retiring_models_are_known_but_not_offered(model_name):
    model_input = template()["model_name"]
    assert model_name not in model_input["options"]
    assert model_input["value"] in model_input["options"]
    metadata = next(model for model in OPENAI_MODELS_DETAILED if model["name"] == model_name)
    assert metadata["deprecated"] is True
    assert model_name in OPENAI_REASONING_MODEL_NAMES


@pytest.mark.parametrize("model_name", RETIRING_MODELS)
async def test_saved_model_survives_refresh_with_migration_warning(model_name):
    component = OpenAIModelComponent()
    current = {"template": template(), "display_name": "OpenAI"}
    current["template"]["model_name"]["value"] = model_name
    current["template"]["model_name"].pop("helper_text", None)
    original = deepcopy(current)

    updated = await component.update_frontend_node({"template": template()}, current)

    assert current == original
    fields = updated["template"]
    assert fields["model_name"]["value"] == model_name
    assert model_name not in fields["model_name"]["options"]
    assert fields["temperature"]["show"] is False
    assert fields["seed"]["show"] is False
    warning = fields["model_name"]["helper_text"]
    assert model_name in warning
    assert "2026-12-11" in warning
    assert "https://developers.openai.com/api/docs/deprecations" in warning

    fields["model_name"]["value"] = "gpt-4.1"
    updated = component.update_build_config(fields, "gpt-4.1", "model_name")
    assert updated["model_name"]["helper_text"] == ""
    assert updated["model_name"]["value"] == "gpt-4.1"
    assert updated["temperature"]["show"] is True


@pytest.mark.parametrize("model_name", RETIRING_MODELS)
def test_build_warns_without_substituting_saved_model(model_name):
    component = OpenAIModelComponent(model_name=model_name, api_key="test-api-key")
    with (
        patch("lfx_openai.components.openai.openai_chat_model.ChatOpenAI") as client,
        patch("lfx_openai.components.openai.openai_chat_model.logger") as logger,
    ):
        component.build_model()
    parameters = client.call_args.kwargs
    assert parameters["model_name"] == model_name
    assert "temperature" not in parameters
    assert "seed" not in parameters
    assert component.model_name == model_name
    logger.warning.assert_called_once()
    assert "2026-12-11" in logger.warning.call_args.args[0]


@pytest.mark.parametrize("model_name", RETIRING_MODELS + tuple(f"{name}-2025-08-07" for name in RETIRING_MODELS))
def test_model_not_found_explains_retirement(model_name):
    component = OpenAIModelComponent(model_name=model_name)
    error = NotFoundError(
        "Model not found",
        response=httpx.Response(404, request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions")),
        body={"code": "model_not_found"},
    )
    message = component._get_exception_message(error)
    assert "2026-12-11" in message
    assert "Select" in message
    assert model_name in message


def test_new_and_custom_models_do_not_show_a_migration_warning():
    component = OpenAIModelComponent()
    fields = template()
    assert not fields["model_name"].get("helper_text")
    for model_name in ("gpt-5.1", "my-custom-model"):
        fields["model_name"]["value"] = model_name
        component.update_build_config(fields, model_name, "model_name")
        assert fields["model_name"]["value"] == model_name
        assert not fields["model_name"].get("helper_text")
