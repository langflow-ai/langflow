import httpx
from langchain_openai import ChatOpenAI
from lfx.base.models.model import LCModelComponent
from lfx.field_typing import LanguageModel
from lfx.field_typing.range_spec import RangeSpec
from lfx.inputs.inputs import DropdownInput, IntInput, SecretStrInput, SliderInput
from lfx.utils.secrets import secret_value_to_str

SIDEHOP_API_BASE = "https://api.sidehop.com/v1"
CHAT_ENDPOINT = "/v1/chat/completions"


class SidehopComponent(LCModelComponent):
    """Sidehop API component for language models."""

    display_name = "Sidehop"
    description = "Generates text with open models, including uncensored ones, through Sidehop's OpenAI-compatible API."
    documentation = "https://docs.langflow.org/bundles-sidehop"
    icon = "Sidehop"

    inputs = [
        *LCModelComponent.get_base_inputs(),
        SecretStrInput(
            name="api_key",
            display_name="Sidehop API Key",
            info="The Sidehop API key to use for Sidehop models.",
            value="SIDEHOP_API_KEY",
            required=True,
        ),
        DropdownInput(
            name="model_name",
            display_name="Model",
            info="Click refresh to load the current Sidehop model catalog.",
            options=[],
            value="",
            refresh_button=True,
            real_time_refresh=True,
            required=True,
        ),
        SliderInput(
            name="temperature",
            display_name="Temperature",
            value=0.7,
            range_spec=RangeSpec(min=0, max=2, step=0.01),
            advanced=True,
        ),
        IntInput(
            name="max_tokens",
            display_name="Max Tokens",
            info="The maximum number of tokens to generate. Leave empty to use the model's default.",
            advanced=True,
        ),
    ]

    def fetch_models(self) -> dict[str, int]:
        """Return the context length of each chat model in the public Sidehop catalog, keyed by model ID."""
        try:
            response = httpx.get(f"{SIDEHOP_API_BASE}/models", timeout=10.0)
            response.raise_for_status()
            return {
                model["id"]: model.get("context_length") or 0
                for model in response.json()["data"]
                # The catalog also lists models that are served from other endpoints.
                if model.get("endpoint", CHAT_ENDPOINT) == CHAT_ENDPOINT
            }
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as e:
            self.log(f"Error fetching Sidehop models: {e}")
            return {}

    def update_build_config(self, build_config: dict, field_value: str, field_name: str | None = None) -> dict:  # noqa: ARG002
        """Update the model options. When the catalog can't be read, the current options and value stay."""
        models = self.fetch_models()
        if models:
            build_config["model_name"]["options"] = sorted(models)
            build_config["model_name"]["tooltips"] = {
                model_id: f"{context:,} tokens of context" for model_id, context in models.items() if context
            }
        return build_config

    def build_model(self) -> LanguageModel:
        """Build the Sidehop chat model."""
        api_key = secret_value_to_str(self.api_key)
        if not api_key:
            msg = "A Sidehop API key is required."
            raise ValueError(msg)
        if not self.model_name:
            msg = "Select a Sidehop model."
            raise ValueError(msg)

        return ChatOpenAI(
            model=self.model_name,
            api_key=api_key,
            base_url=SIDEHOP_API_BASE,
            temperature=self.temperature,
            # ChatOpenAI renames max_tokens to max_completion_tokens, which Sidehop doesn't list as a parameter.
            extra_body={"max_tokens": self.max_tokens} if self.max_tokens else None,
            streaming=self.stream,
        )
