from types import SimpleNamespace

import pytest
from langflow.services.evaluations.row_runner import flow_usage
from lfx.schema.properties import Usage

LANGUAGE = {
    "name": "gpt-4o",
    "provider": "OpenAI",
    "metadata": {"cost_per_million_in": 2.0, "cost_per_million_out": 8.0},
}
DECISION = {"name": "jev-latest", "provider": "TypeSafe", "metadata": {}}
PRICED_DECISION = {**DECISION, "metadata": {"cost_per_million_in": 1.0, "cost_per_million_out": 1.0}}


def _router(*, decision_mode: bool, decision_model: dict) -> dict:
    """A Smart Router's two pickers as its mode leaves them: the other mode's model is kept, hidden."""
    return {
        "routing_mode": {"type": "str", "value": "Decision Model" if decision_mode else "Language Model"},
        "model": {"type": "model", "show": not decision_mode, "required": not decision_mode, "value": [LANGUAGE]},
        "decision_model": {
            "type": "model",
            "show": decision_mode,
            "required": decision_mode,
            "value": [decision_model],
        },
    }


def _graph(*templates: dict, input_tokens: int = 1_000_000, output_tokens: int = 1_000_000) -> SimpleNamespace:
    usage = Usage(input_tokens=input_tokens, output_tokens=output_tokens)
    vertices = [
        SimpleNamespace(
            is_output=False,
            custom_component=SimpleNamespace(_token_usage=usage),
            data={"node": {"template": template}},
        )
        for template in templates
    ]
    return SimpleNamespace(vertices=vertices)


class TestFlowUsagePricing:
    def test_should_price_a_language_model_router_by_its_language_model(self):
        tokens, cost = flow_usage(_graph(_router(decision_mode=False, decision_model=PRICED_DECISION)))

        assert tokens == 2_000_000
        assert cost == pytest.approx(10.0)

    def test_should_price_a_decision_mode_router_by_its_decision_model(self):
        tokens, cost = flow_usage(_graph(_router(decision_mode=True, decision_model=PRICED_DECISION)))

        assert tokens == 2_000_000
        assert cost == pytest.approx(2.0)

    def test_should_report_unknown_cost_for_an_unpriced_decision_model(self):
        tokens, cost = flow_usage(_graph(_router(decision_mode=True, decision_model=DECISION)))

        assert tokens == 2_000_000
        assert cost is None

    def test_should_keep_pricing_a_single_picker_component_by_its_model(self):
        agent = {"model": {"type": "model", "show": True, "required": True, "value": [LANGUAGE]}}

        _, cost = flow_usage(_graph(agent))

        assert cost == pytest.approx(10.0)
