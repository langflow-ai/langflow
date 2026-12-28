"""Configuration regressions using the component templates shipped to the Assistant."""

from copy import deepcopy

import pytest
from lfx.graph.flow_builder import add_component, configure_component, empty_flow
from lfx.graph.flow_builder.builder import load_local_registry
from lfx.graph.flow_builder.component import leaves_provider_without_key
from lfx.mcp.registry import describe_component


def component_flow(component_type):
    flow = empty_flow()
    component_id = add_component(flow, component_type, load_local_registry())["id"]
    return flow, component_id, flow["data"]["nodes"][0]["data"]["node"]["template"]


@pytest.mark.parametrize("component_type", ["Agent", "LanguageModelComponent"])
@pytest.mark.parametrize("saved_minimum", [None, 1])
def test_token_limit_can_be_reset_to_zero(component_type, saved_minimum):
    flow, component_id, template = component_flow(component_type)
    if saved_minimum is not None:
        template["max_tokens"]["range_spec"]["min"] = saved_minimum
    configure_component(flow, component_id, {"max_tokens": 100})
    configure_component(flow, component_id, {"max_tokens": 0})
    assert template["max_tokens"]["value"] == 0

    before = deepcopy(flow)
    with pytest.raises(ValueError, match="max_tokens"):
        configure_component(flow, component_id, {"max_tokens": -1})
    assert flow == before


@pytest.mark.parametrize("previous", [None, 2])
def test_duration_can_be_reconfigured_after_clearing_or_using_days(previous):
    flow, component_id, template = component_flow("HumanInput")
    configure_component(flow, component_id, {"timeout": previous})
    configure_component(flow, component_id, {"timeout": {"unit": "Hours", "value": 2}})
    assert template["timeout"]["value"] == {"unit": "Hours", "value": 2}


@pytest.mark.parametrize("method", ["Rules only", "Rules + AI"])
@pytest.mark.parametrize("separate_calls", [False, True])
def test_guardrail_choices_follow_the_selected_method(method, separate_calls):
    flow, component_id, template = component_flow("GuardrailValidatorV2")
    if separate_calls:
        configure_component(flow, component_id, {"checking_method": method})
        params = {"enabled_guardrails": ["Scope"]}
    else:
        # The dependency occurs after its selection in the request.
        params = {"enabled_guardrails": ["Scope"], "checking_method": method}
    configure_component(flow, component_id, params)
    assert template["enabled_guardrails"]["value"] == ["Scope"]
    assert "Scope" in template["enabled_guardrails"]["options"]


@pytest.mark.parametrize("selection", [["Scope"], ["not a guardrail"]])
def test_invalid_guardrail_configuration_is_atomic(selection):
    flow, component_id, _ = component_flow("GuardrailValidatorV2")
    before = deepcopy(flow)
    params = {"input_text": "changed", "enabled_guardrails": selection}
    before_params = deepcopy(params)
    with pytest.raises(ValueError, match="enabled_guardrails"):
        configure_component(flow, component_id, params)
    assert flow == before
    assert params == before_params


def test_repeating_a_selection_does_not_bypass_its_new_mode_constraints():
    flow, component_id, template = component_flow("GuardrailValidatorV2")
    configure_component(flow, component_id, {"checking_method": "Rules only", "enabled_guardrails": ["Scope"]})
    before = deepcopy(flow)
    with pytest.raises(ValueError, match="enabled_guardrails"):
        configure_component(flow, component_id, {"checking_method": "AI checks", "enabled_guardrails": ["Scope"]})
    assert flow == before
    configure_component(flow, component_id, {"checking_method": "AI checks", "enabled_guardrails": ["PII"]})
    assert "Scope" not in template["enabled_guardrails"]["options"]


def test_discovery_exposes_conditional_choices():
    described = describe_component(load_local_registry(), "GuardrailValidatorV2")
    field = next(field for field in described["fields"] if field["name"] == "enabled_guardrails")
    assert field["conditional_options"]
    assert any("Scope" in rule["options"] for rule in field["conditional_options"])


@pytest.mark.parametrize("method", ["AI checks", "Rules only", "Rules + AI"])
@pytest.mark.parametrize("direction", ["input", "output"])
def test_configured_guardrail_options_match_runtime_template_refresh(method, direction):
    from lfx.components.llm_operations.guardrails_v2 import GuardrailsV2Component

    flow, component_id, template = component_flow("GuardrailValidatorV2")
    configure_component(flow, component_id, {"checking_method": method, "direction": direction})
    runtime_template = GuardrailsV2Component._configure_fields(deepcopy(template))
    assert template["enabled_guardrails"]["options"] == runtime_template["enabled_guardrails"]["options"]


def test_conditional_choices_do_not_allow_scalars_or_unknown_options():
    flow, component_id, _ = component_flow("GuardrailValidatorV2")
    configure_component(flow, component_id, {"checking_method": "Rules only"})
    before = deepcopy(flow)
    for selection in ("Scope", ["not a guardrail"]):
        with pytest.raises(ValueError, match="enabled_guardrails"):
            configure_component(flow, component_id, {"enabled_guardrails": selection})
        assert flow == before


def test_conditional_choices_can_require_an_empty_selection():
    flow = empty_flow()
    template = {
        "mode": {"type": "str", "options": ["on", "off"], "value": "on"},
        "choices": {
            "type": "str",
            "list": True,
            "options": ["a"],
            "value": ["a"],
            "conditional_options": [
                {"when": {"mode": "off"}, "options": []},
                {"when": {}, "options": ["a"]},
            ],
        },
    }
    component_id = add_component(flow, "Example", {"Example": {"template": template}})["id"]
    before = deepcopy(flow)
    with pytest.raises(ValueError, match="choices"):
        configure_component(flow, component_id, {"mode": "off", "choices": ["a"]})
    assert flow == before
    configure_component(flow, component_id, {"mode": "off", "choices": []})
    fields = flow["data"]["nodes"][0]["data"]["node"]["template"]
    assert fields["choices"]["options"] == []
    assert fields["choices"]["value"] == []
    configure_component(flow, component_id, {"mode": "on", "choices": ["a"]})
    assert fields["choices"]["value"] == ["a"]


OPENAI = [{"provider": "OpenAI", "name": "gpt-4o"}]
ANTHROPIC = [{"provider": "Anthropic", "name": "claude-opus-5"}]


@pytest.mark.parametrize("component_type", ["Agent", "LanguageModelComponent", "EmbeddingModel"])
@pytest.mark.parametrize("load_from_db", [True, False])
def test_the_previous_providers_key_is_dropped_with_its_model(component_type, load_from_db):
    flow, component_id, template = component_flow(component_type)
    configure_component(flow, component_id, {"model": OPENAI})
    template["api_key"].update(value="OPENAI_API_KEY", load_from_db=load_from_db)

    configure_component(flow, component_id, {"model": [{"provider": "OpenAI", "name": "gpt-4o-mini"}]})
    assert template["api_key"]["value"] == "OPENAI_API_KEY"
    assert template["api_key"]["load_from_db"] is load_from_db

    configure_component(flow, component_id, {"model": ANTHROPIC})
    assert template["api_key"]["value"] == ""
    assert template["api_key"]["load_from_db"] is False


@pytest.mark.parametrize("order", [("model", "api_key"), ("api_key", "model")])
def test_a_key_set_together_with_the_new_model_is_kept(order):
    flow, component_id, template = component_flow("Agent")
    configure_component(flow, component_id, {"model": OPENAI, "api_key": "openai-key"})

    params = {"model": ANTHROPIC, "api_key": "anthropic-key"}  # pragma: allowlist secret
    configure_component(flow, component_id, {key: params[key] for key in order})
    assert template["api_key"]["value"] == "anthropic-key"


def test_a_decision_model_change_leaves_the_language_models_key_alone():
    flow, component_id, template = component_flow("GuardrailValidatorV2")
    template["decision_model"]["value"] = [{"provider": "TypeSafe", "name": "jev-latest"}]
    template["api_key"].update(value="OPENAI_API_KEY", load_from_db=True)

    configure_component(flow, component_id, {"decision_model": [{"provider": "Perplexity", "name": "other"}]})
    assert template["api_key"]["value"] == "OPENAI_API_KEY"


@pytest.mark.parametrize(
    ("previous", "selected", "expected"),
    [
        ([], OPENAI, False),
        ("gpt-4o", "gpt-4o-mini", False),
        (["gpt-4o"], ["gpt-4o-mini"], False),
        ("gpt-4o", "claude-opus-5", True),
        ("gpt-4o", "not-in-the-catalog", True),
        ("gpt-4o", '{"provider": "Anthropic", "name": "claude-opus-5"}', True),
        ([{"provider": "IBM watsonx.ai", "name": "a"}], [{"provider": "IBM WatsonX", "name": "b"}], False),
    ],
)
def test_a_model_value_names_its_provider_in_any_accepted_form(previous, selected, expected):
    template = {"model": {"type": "model", "value": previous}, "api_key": {"value": "typed-key"}}
    assert leaves_provider_without_key(template, {"model": selected}) is expected
    assert template["api_key"]["value"] == "typed-key"


def test_a_rejected_change_keeps_the_key_and_the_callers_params():
    flow, component_id, template = component_flow("Agent")
    configure_component(flow, component_id, {"model": OPENAI, "api_key": "openai-key"})

    with pytest.raises(ValueError, match="nope"):
        configure_component(flow, component_id, {"model": ANTHROPIC, "nope": 1})
    assert template["api_key"]["value"] == "openai-key"

    params = {"model": ANTHROPIC}
    configure_component(flow, component_id, params)
    assert list(params) == ["model"]
