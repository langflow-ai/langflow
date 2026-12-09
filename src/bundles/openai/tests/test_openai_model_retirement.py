from copy import deepcopy

import httpx
import pytest
from lfx.custom.utils import build_custom_component_template, update_rebuilt_node
from lfx_openai.components.openai.openai_chat_model import OpenAIModelComponent
from openai import NotFoundError

RETIRING_MODELS = ("gpt-5", "gpt-5-mini", "gpt-5-nano")
RETIRING_SNAPSHOTS = tuple(f"{name}-2025-08-07" for name in RETIRING_MODELS)


def frontend_node():
    node, _ = build_custom_component_template(OpenAIModelComponent())
    return node


@pytest.mark.parametrize("model_name", RETIRING_MODELS)
def test_retiring_models_are_not_offered(model_name):
    model_input = frontend_node()["template"]["model_name"]
    assert model_name not in model_input["options"]
    assert model_input["value"] in model_input["options"]


@pytest.mark.parametrize("model_name", RETIRING_MODELS)
async def test_update_keeps_saved_model_and_shows_migration_warning(model_name):
    component = OpenAIModelComponent()
    saved = frontend_node()
    saved["template"]["model_name"]["value"] = model_name
    saved["template"]["model_name"].pop("helper_text", None)
    original = deepcopy(saved)

    updated = await update_rebuilt_node(component, frontend_node(), saved)

    assert saved == original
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
def test_build_keeps_saved_model_and_reasoning_parameters(model_name):
    component = OpenAIModelComponent(model_name=model_name, api_key="test-api-key")

    model = component.build_model()

    assert model.model_name == model_name
    assert model.temperature is None
    assert model.seed is None
    assert component.model_name == model_name


@pytest.mark.parametrize("model_name", RETIRING_MODELS + RETIRING_SNAPSHOTS)
def test_model_not_found_explains_retirement(model_name):
    component = OpenAIModelComponent(model_name=model_name)
    error = NotFoundError(
        "Model not found",
        response=httpx.Response(404, request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions")),
        body={"code": "model_not_found"},
    )
    message = component._get_exception_message(error)
    assert model_name in message
    assert "2026-12-11" in message


def test_new_and_custom_models_do_not_show_a_migration_warning():
    component = OpenAIModelComponent()
    fields = frontend_node()["template"]
    assert not fields["model_name"].get("helper_text")
    for model_name in ("gpt-5.1", "my-custom-model"):
        fields["model_name"]["value"] = model_name
        component.update_build_config(fields, model_name, "model_name")
        assert fields["model_name"]["value"] == model_name
        assert not fields["model_name"].get("helper_text")
