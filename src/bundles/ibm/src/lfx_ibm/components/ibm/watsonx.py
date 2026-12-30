import json
from typing import Any

from lfx.base.models.model import LCModelComponent
from lfx.base.models.model_utils import get_watsonx_llm_models
from lfx.base.models.provider_ssrf import ensure_credential_endpoint_allowed, validate_provider_base_url
from lfx.field_typing import LanguageModel
from lfx.field_typing.range_spec import RangeSpec
from lfx.inputs.inputs import BoolInput, DropdownInput, IntInput, SecretStrInput, SliderInput, StrInput
from lfx.io import Output
from lfx.log.logger import logger
from lfx.schema.dotdict import dotdict
from lfx.utils.secrets import secret_value_to_str


def _load_chat_watsonx():
    try:
        from langchain_ibm import ChatWatsonx
    except ModuleNotFoundError as exc:
        if exc.name == "langchain_ibm":
            msg = (
                "IBM watsonx.ai requires 'langchain-ibm', which is not installed. "
                "langchain-ibm does not support Python 3.15 yet; use Python 3.11-3.14."
            )
            raise ModuleNotFoundError(msg, name="langchain_ibm") from exc
        raise
    return ChatWatsonx


class WatsonxAIComponent(LCModelComponent):
    """LFX component for IBM watsonx.ai text/chat generation."""

    model_provider_id = "ibm-watsonx"
    display_name = "IBM watsonx.ai"
    description = "Generate text using IBM watsonx.ai foundation models."
    icon = "WatsonxAI"
    name = "IBMwatsonxModel"
    beta = False

    _default_models = ["ibm/granite-3-2b-instruct", "ibm/granite-3-8b-instruct", "ibm/granite-13b-instruct-v2"]
    _urls = [
        "https://us-south.ml.cloud.ibm.com",
        "https://eu-de.ml.cloud.ibm.com",
        "https://eu-gb.ml.cloud.ibm.com",
        "https://au-syd.ml.cloud.ibm.com",
        "https://jp-tok.ml.cloud.ibm.com",
        "https://ca-tor.ml.cloud.ibm.com",
        "https://ap-south-1.aws.wxai.ibm.com",
    ]
    inputs = [
        *LCModelComponent.get_base_inputs(),
        DropdownInput(
            name="base_url",
            display_name="watsonx API Endpoint",
            info="The base URL of the API.",
            value=[],
            options=_urls,
            real_time_refresh=True,
            required=True,
        ),
        StrInput(
            name="project_id",
            display_name="watsonx Project_ID",
            required=False,
            info="The project ID associated with the foundation model.",
        ),
        StrInput(
            name="space_id",
            display_name="watsonx Space_ID",
            required=False,
            info="The deployment space ID associated with the foundation model.",
        ),
        SecretStrInput(
            name="api_key",
            display_name="Watsonx API Key",
            info="The API Key to use for the model.",
            required=True,
        ),
        DropdownInput(
            name="model_name",
            display_name="Model Name",
            options=[],
            value=None,
            real_time_refresh=True,
            required=True,
            refresh_button=True,
        ),
        IntInput(
            name="max_tokens",
            display_name="Max Tokens",
            advanced=True,
            info="The maximum number of tokens to generate.",
            range_spec=RangeSpec(min=1, max=4096),
            value=1000,
        ),
        StrInput(
            name="stop_sequence",
            display_name="Stop Sequence",
            advanced=True,
            info="Sequence where generation should stop.",
            field_type="str",
        ),
        SliderInput(
            name="temperature",
            display_name="Temperature",
            info="Controls randomness, higher values increase diversity.",
            value=0.1,
            range_spec=RangeSpec(min=0, max=2, step=0.01),
            advanced=True,
        ),
        SliderInput(
            name="top_p",
            display_name="Top P",
            info="The cumulative probability cutoff for token selection. "
            "Lower values mean sampling from a smaller, more top-weighted nucleus.",
            value=0.9,
            range_spec=RangeSpec(min=0, max=1, step=0.01),
            advanced=True,
        ),
        SliderInput(
            name="frequency_penalty",
            display_name="Frequency Penalty",
            info="Penalty for frequency of token usage.",
            value=0.5,
            range_spec=RangeSpec(min=-2.0, max=2.0, step=0.01),
            advanced=True,
        ),
        SliderInput(
            name="presence_penalty",
            display_name="Presence Penalty",
            info="Penalty for token presence in prior text.",
            value=0.3,
            range_spec=RangeSpec(min=-2.0, max=2.0, step=0.01),
            advanced=True,
        ),
        IntInput(
            name="seed",
            display_name="Random Seed",
            advanced=True,
            info="The random seed for the model.",
            value=8,
        ),
        BoolInput(
            name="logprobs",
            display_name="Log Probabilities",
            advanced=True,
            info="Whether to return log probabilities of the output tokens.",
            value=True,
        ),
        IntInput(
            name="top_logprobs",
            display_name="Top Log Probabilities",
            advanced=True,
            info="Number of most likely tokens to return at each position.",
            value=3,
            range_spec=RangeSpec(min=1, max=20),
        ),
        StrInput(
            name="logit_bias",
            display_name="Logit Bias",
            advanced=True,
            info='JSON string of token IDs to bias or suppress (e.g., {"1003": -100, "1004": 100}).',
            field_type="str",
        ),
    ]

    # Explicit re-declaration mirrors LCModelComponent.outputs so the
    # bundle's static AST validator (``lfx extension validate``) detects
    # the entry-point methods without having to resolve the MRO.
    outputs = [
        Output(display_name="Model Response", name="text_output", method="text_response"),
        Output(display_name="Language Model", name="model_output", method="build_model"),
    ]

    @staticmethod
    def fetch_models(base_url: str) -> list[str]:
        """Fetch available models from the watsonx.ai API.

        Uses centralized model fetching from model_utils.
        """
        return get_watsonx_llm_models(base_url, default_models=WatsonxAIComponent._default_models)

    def update_build_config(self, build_config: dotdict, field_value: Any, field_name: str | None = None):
        """Update model options when URL or API key changes."""
        if field_name == "base_url" and field_value:
            try:
                models = self.fetch_models(base_url=field_value)
                build_config["model_name"]["options"] = models
                if build_config["model_name"].get("value") not in models:
                    build_config["model_name"]["value"] = models[0] if models else None
                info_message = f"Updated model options: {len(models)} models found in {field_value}"
                logger.info(info_message)
            except Exception:  # noqa: BLE001
                logger.exception("Error updating model options.")

        return build_config

    def build_model(self) -> LanguageModel:
        # Parse logit_bias from JSON string if provided
        logit_bias = None
        if hasattr(self, "logit_bias") and self.logit_bias:
            try:
                logit_bias = json.loads(self.logit_bias)
            except json.JSONDecodeError:
                logger.warning("Invalid logit_bias JSON format. Using default instead.")
                logit_bias = {"1003": -100, "1004": -100}

        chat_params = {
            "max_tokens": getattr(self, "max_tokens", None),
            "temperature": getattr(self, "temperature", None),
            "top_p": getattr(self, "top_p", None),
            "frequency_penalty": getattr(self, "frequency_penalty", None),
            "presence_penalty": getattr(self, "presence_penalty", None),
            "seed": getattr(self, "seed", None),
            "stop": [self.stop_sequence] if self.stop_sequence else [],
            "n": 1,
            "logprobs": getattr(self, "logprobs", True),
            "top_logprobs": getattr(self, "top_logprobs", None),
            "time_limit": 600000,
            "logit_bias": logit_bias,
        }

        # Pass API key as plain string to avoid SecretStr serialization issues
        # when model is configured with with_config() or used in batch operations.
        api_key_value = secret_value_to_str(self.api_key)

        if bool(self.space_id) == bool(self.project_id):
            msg = "Exactly one of Project_ID or Space_ID must be selected"
            raise ValueError(msg)

        # base_url is tenant-editable and the SDK sends the operator's API key to whatever
        # host it names. The dropdown's canonical watsonx region endpoints are server-chosen;
        # block internal/cloud-metadata destinations for anything else before connecting.
        if self.base_url not in WatsonxAIComponent._urls:
            ensure_credential_endpoint_allowed(
                api_key_value, self.base_url, sdk_env_fallback=("WATSONX_API_KEY", "WATSONX_APIKEY")
            )
            # The SDK also loads tokens/passwords independently of the supplied API key.
            ensure_credential_endpoint_allowed(
                None,
                self.base_url,
                sdk_env_fallback=(
                    "WATSONX_TOKEN",
                    "WATSONX_PASSWORD",
                    "USER_ACCESS_TOKEN",
                    "RUNTIME_ENV_ACCESS_TOKEN_FILE",
                ),
            )
            validate_provider_base_url(self.base_url)

        chat_watsonx_cls = _load_chat_watsonx()
        return chat_watsonx_cls(
            apikey=api_key_value,
            url=self.base_url,
            project_id=self.project_id,
            space_id=self.space_id,
            model_id=self.model_name,
            params=chat_params,
            streaming=self.stream,
        )
