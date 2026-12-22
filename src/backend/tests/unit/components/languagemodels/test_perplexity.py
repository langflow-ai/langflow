import sys
from unittest.mock import MagicMock

import pytest

pytest.importorskip("lfx_bundles")

from lfx.components.perplexity.perplexity import (
    DEFAULT_PERPLEXITY_MODEL,
    PERPLEXITY_MODELS,
    PerplexityComponent,
)
from lfx.custom.custom_component.component import Component
from lfx.custom.utils import build_custom_component_template
from lfx.inputs.inputs import DropdownInput, FloatInput, IntInput, SecretStrInput

from tests.base import ComponentTestBaseWithoutClient

# The component moved into lfx-bundles, so ``perplexity.py`` is reachable under several
# module identities (the ``lfx.components.perplexity.perplexity`` shim, the canonical
# ``lfx_bundles.perplexity.perplexity``, and the runtime ``_lfx_ext.*`` ext-loader copy).
# Patch on the module the imported class actually lives in: a fixed string target like
# "lfx.components.perplexity.perplexity.ChatOpenAI" misses (mock "called 0 times")
# when an earlier test in the suite causes the class to resolve to a different identity.
_PERPLEXITY_MODULE = sys.modules[PerplexityComponent.__module__]


class TestPerplexityComponent(ComponentTestBaseWithoutClient):
    @pytest.fixture
    def component_class(self):
        return PerplexityComponent

    @pytest.fixture
    def default_kwargs(self):
        return {
            "api_key": "dummy-key",  # pragma: allowlist secret
            "model_name": "perplexity/glm-5.3",
            "max_tokens": 50,
        }

    @pytest.fixture
    def file_names_mapping(self):
        # No historical version snapshots to validate this component against.
        return []

    @pytest.fixture
    def skipped_outputs(self):
        return {
            "text_output": "sends the prompt to a live LLM",
        }

    def test_initialization(self, component_class):
        component = component_class()
        assert component.display_name == "Perplexity"
        assert component.description == "Generate text using Perplexity LLMs."
        assert component.icon == "Perplexity"
        # The class name / identifier must remain stable: it keys saved flows.
        assert component.name == "PerplexityModel"

    def test_inputs(self):
        inputs = {inp.name: inp for inp in PerplexityComponent().inputs}
        assert isinstance(inputs["model_name"], DropdownInput)
        assert isinstance(inputs["api_key"], SecretStrInput)
        assert isinstance(inputs["temperature"], FloatInput)
        assert isinstance(inputs["max_tokens"], IntInput)
        assert isinstance(inputs["top_p"], FloatInput)
        assert isinstance(inputs["n"], IntInput)
        assert inputs["api_key"].required is True
        assert inputs["model_name"].value == "perplexity/glm-5.3"
        assert inputs["model_name"].options == PERPLEXITY_MODELS
        assert inputs["model_name"].combobox is True
        # No sampling default goes on the wire: each model uses its own default.
        assert inputs["temperature"].value is None
        assert inputs["top_p"].value is None

    def test_template(self, default_kwargs):
        component = PerplexityComponent(**default_kwargs)
        frontend_node, _ = build_custom_component_template(Component(_code=component._code))
        assert isinstance(frontend_node, dict)
        assert "template" in frontend_node
        input_names = [inp["name"] for inp in frontend_node["template"].values() if isinstance(inp, dict)]
        for expected in ["model_name", "api_key", "temperature", "max_tokens", "top_p", "n"]:
            assert expected in input_names

    def test_build_model(self, component_class, default_kwargs, mocker):
        # build_model must construct ChatOpenAI against the Orchestrator API with the
        # inputs mapped onto its kwargs.
        mock_chat = mocker.patch.object(_PERPLEXITY_MODULE, "ChatOpenAI", return_value=MagicMock())
        component = component_class(**default_kwargs)
        component.temperature = 0.5
        component.top_p = 0.9
        component.n = 2

        model = component.build_model()

        mock_chat.assert_called_once_with(
            model="perplexity/glm-5.3",
            base_url="https://api.perplexity.ai/orchestrator/v1",
            api_key="dummy-key",
            temperature=0.5,
            top_p=0.9,
            n=2,
            max_tokens=50,
        )
        assert model is mock_chat.return_value

    def test_build_model_applies_defaults(self, component_class, mocker):
        # Unset temperature, top_p, n and max_tokens are not sent.
        mock_chat = mocker.patch.object(_PERPLEXITY_MODULE, "ChatOpenAI", return_value=MagicMock())
        component = component_class(api_key="dummy-key", model_name="openai/gpt-5.5", max_tokens=0)

        component.build_model()

        _, kwargs = mock_chat.call_args
        assert kwargs["model"] == "openai/gpt-5.5"
        assert kwargs["temperature"] is None
        assert kwargs["top_p"] is None
        assert kwargs["n"] is None
        assert kwargs["max_tokens"] is None

    def test_build_model_sends_zero_temperature(self, component_class, mocker):
        # A temperature set to 0 is a value, not an unset field.
        mock_chat = mocker.patch.object(_PERPLEXITY_MODULE, "ChatOpenAI", return_value=MagicMock())
        component = component_class(api_key="dummy-key", model_name="perplexity/glm-5.3", temperature=0)

        component.build_model()

        _, kwargs = mock_chat.call_args
        assert kwargs["temperature"] == 0

    @pytest.mark.parametrize("field", ["temperature", "top_p"])
    @pytest.mark.parametrize("blank", ["", "   "])
    def test_build_model_treats_blank_sampling_value_as_unset(self, component_class, mocker, field, blank):
        # set() stores a blank string as is, and a blank value must not be sent.
        mock_chat = mocker.patch.object(_PERPLEXITY_MODULE, "ChatOpenAI", return_value=MagicMock())
        component = component_class(api_key="dummy-key", model_name="perplexity/glm-5.3")
        component.set(**{field: blank})

        component.build_model()

        _, kwargs = mock_chat.call_args
        assert kwargs["temperature"] is None
        assert kwargs["top_p"] is None

    @pytest.mark.parametrize("field", ["temperature", "top_p"])
    @pytest.mark.parametrize("value", [0, 0.0, 0.7])
    def test_build_model_keeps_numeric_sampling_value(self, component_class, mocker, field, value):
        # Numbers, including 0, are values and pass through unchanged.
        mock_chat = mocker.patch.object(_PERPLEXITY_MODULE, "ChatOpenAI", return_value=MagicMock())
        component = component_class(api_key="dummy-key", model_name="perplexity/glm-5.3")
        component.set(**{field: value})

        component.build_model()

        _, kwargs = mock_chat.call_args
        assert kwargs[field] == value
        assert type(kwargs[field]) is type(value)

    def test_build_model_replaces_retired_model(self, component_class, mocker):
        # A flow saved with a retired model ID runs on the default model and logs the swap.
        mock_chat = mocker.patch.object(_PERPLEXITY_MODULE, "ChatOpenAI", return_value=MagicMock())
        component = component_class(api_key="dummy-key", model_name="llama-3.1-70b-instruct")

        component.build_model()

        _, kwargs = mock_chat.call_args
        assert kwargs["model"] == DEFAULT_PERPLEXITY_MODEL
        messages = [log.message for log in component.get_logs()]
        assert messages == ["The model llama-3.1-70b-instruct is retired. Using perplexity/glm-5.3."]
