from langchain_openai import ChatOpenAI
from lfx.base.models.model import LCModelComponent
from lfx.field_typing import LanguageModel
from lfx.field_typing.range_spec import RangeSpec
from lfx.io import DropdownInput, FloatInput, IntInput, SecretStrInput
from pydantic.v1 import SecretStr

PERPLEXITY_ORCHESTRATOR_BASE_URL = "https://api.perplexity.ai/orchestrator/v1"
DEFAULT_PERPLEXITY_MODEL = "perplexity/glm-5.3"
PERPLEXITY_MODELS = [
    "perplexity/glm-5.3",
    "perplexity/deepseek-v4.1-flash",
    "perplexity/kimi-k3",
    "anthropic/claude-sonnet-5-5",
    "openai/gpt-5.5",
    "google/gemini-3.5-flash",
    "xai/grok-4.7",
]
# Model IDs from earlier versions of this component. The API no longer serves them, so a saved
# flow that names one runs on the default model instead.
RETIRED_PERPLEXITY_MODELS = frozenset(
    {
        "llama-3.1-sonar-small-128k-online",
        "llama-3.1-sonar-large-128k-online",
        "llama-3.1-sonar-huge-128k-online",
        "llama-3.1-sonar-small-128k-chat",
        "llama-3.1-sonar-large-128k-chat",
        "llama-3.1-8b-instruct",
        "llama-3.1-70b-instruct",
    }
)


def _unset_if_blank(value: float | str | None) -> float | str | None:
    # set() keeps a raw blank string, so treat it as not set and let the model use its default.
    if isinstance(value, str) and not value.strip():
        return None
    return value


class PerplexityComponent(LCModelComponent):
    display_name = "Perplexity"
    description = "Generate text using Perplexity LLMs."
    documentation = "https://docs.perplexity.ai/docs/orchestrator/quickstart"
    icon = "Perplexity"
    name = "PerplexityModel"

    inputs = [
        *LCModelComponent.get_base_inputs(),
        DropdownInput(
            name="model_name",
            display_name="Model Name",
            advanced=False,
            options=PERPLEXITY_MODELS,
            value=DEFAULT_PERPLEXITY_MODEL,
            combobox=True,
        ),
        IntInput(name="max_tokens", display_name="Max Output Tokens", info="The maximum number of tokens to generate."),
        SecretStrInput(
            name="api_key",
            display_name="Perplexity API Key",
            info="The Perplexity API Key to use for the Perplexity model.",
            advanced=False,
            required=True,
        ),
        FloatInput(
            name="temperature",
            display_name="Temperature",
            info="Controls randomness in the output. Leave empty to use the model's default.",
            range_spec=RangeSpec(min=0, max=2, step=0.05),
            preserve_empty=True,
            advanced=True,
        ),
        FloatInput(
            name="top_p",
            display_name="Top P",
            info="The maximum cumulative probability of tokens to consider when sampling.",
            preserve_empty=True,
            advanced=True,
        ),
        IntInput(
            name="n",
            display_name="N",
            info="Number of chat completions to generate for each prompt. "
            "Note that the API may not return the full n completions if duplicates are generated.",
            advanced=True,
        ),
    ]

    def build_model(self) -> LanguageModel:  # type: ignore[type-var]
        api_key = SecretStr(self.api_key).get_secret_value()
        model = self.model_name or DEFAULT_PERPLEXITY_MODEL
        if model in RETIRED_PERPLEXITY_MODELS:
            self.log(f"The model {model} is retired. Using {DEFAULT_PERPLEXITY_MODEL}.")
            model = DEFAULT_PERPLEXITY_MODEL

        return ChatOpenAI(
            model=model,
            base_url=PERPLEXITY_ORCHESTRATOR_BASE_URL,
            api_key=api_key,
            temperature=_unset_if_blank(self.temperature),
            top_p=_unset_if_blank(self.top_p),
            n=self.n or None,
            max_tokens=self.max_tokens or None,
        )
