from typing import Any

import httpx
from langchain_openai import ChatOpenAI
from lfx.base.models.model import LCModelComponent
from lfx.field_typing import LanguageModel
from lfx.field_typing.range_spec import RangeSpec
from lfx.inputs.inputs import DropdownInput, IntInput, SecretStrInput, SliderInput
from pydantic.v1 import SecretStr

GMI_CLOUD_API_BASE = "https://api.gmi-serving.com/v1"
GMI_CLOUD_MODELS = [
    "deepseek-ai/DeepSeek-V4-Flash",
    "deepseek-ai/DeepSeek-V4-Pro",
    "Qwen/Qwen3.8-Flash",
    "zai-org/GLM-5.2-FP8",
    "MiniMaxAI/MiniMax-M3",
]
MODEL_INFO = "Enter your API key and refresh to list every model your GMI Cloud account can use."
MODELS_LOAD_FAILED = "Failed to load models"


class GMICloudModelComponent(LCModelComponent):
    """GMI Cloud API component for language models."""

    display_name = "GMI Cloud"
    description = "Generates text using models served by GMI Cloud's OpenAI-compatible inference API."
    documentation = "https://docs.gmicloud.ai/inference-engine/api-reference/llm-api-reference"
    icon = "GMICloud"
    name = "GMICloudModel"

    inputs = [
        *LCModelComponent.get_base_inputs(),
        SecretStrInput(
            name="api_key",
            display_name="GMI Cloud API Key",
            info="Your GMI Cloud API key, created in the GMI Cloud console.",
            required=True,
            real_time_refresh=True,
        ),
        DropdownInput(
            name="model_name",
            display_name="Model",
            info=MODEL_INFO,
            options=GMI_CLOUD_MODELS,
            value=GMI_CLOUD_MODELS[0],
            refresh_button=True,
            real_time_refresh=True,
            combobox=True,
            required=True,
        ),
        SliderInput(
            name="temperature",
            display_name="Temperature",
            value=0.7,
            range_spec=RangeSpec(min=0, max=2, step=0.01),
            advanced=True,
        ),
        IntInput(name="max_tokens", display_name="Max Tokens", advanced=True),
    ]

    def fetch_models(self) -> list[str]:
        """Fetch the model ids available to this GMI Cloud API key."""
        if not self.api_key:
            return []
        try:
            response = httpx.get(
                f"{GMI_CLOUD_API_BASE}/models",
                headers={"Authorization": f"Bearer {SecretStr(self.api_key).get_secret_value()}"},
                timeout=10.0,
            )
            response.raise_for_status()
            payload = response.json()
        except (httpx.RequestError, httpx.HTTPStatusError, ValueError) as e:
            self.log(f"Error fetching models: {e}")
            return []
        models = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(models, list):
            self.log("Error fetching models: unexpected response shape")
            return []
        return sorted({m["id"] for m in models if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"]})

    def update_build_config(self, build_config: dict, field_value: str, field_name: str | None = None) -> dict:  # noqa: ARG002
        """Refresh the model list when the API key or model field changes."""
        if field_name not in {"api_key", "model_name"}:
            return build_config
        models = self.fetch_models()
        if models:
            build_config["model_name"]["options"] = models
            build_config["model_name"]["info"] = MODEL_INFO
        elif self.api_key:
            build_config["model_name"]["info"] = f"{MODELS_LOAD_FAILED}. Check your API key and refresh."
        return build_config

    def build_model(self) -> LanguageModel:
        """Build a ChatOpenAI client pointed at GMI Cloud."""
        if not self.api_key:
            msg = "A GMI Cloud API key is required."
            raise ValueError(msg)
        if not self.model_name:
            msg = "Select a GMI Cloud model."
            raise ValueError(msg)

        kwargs: dict[str, Any] = {
            "model": self.model_name,
            "api_key": SecretStr(self.api_key).get_secret_value(),
            "base_url": GMI_CLOUD_API_BASE,
            "temperature": self.temperature if self.temperature is not None else 0.7,
            "streaming": self.stream,
        }
        if self.max_tokens:
            kwargs["max_tokens"] = int(self.max_tokens)

        return ChatOpenAI(**kwargs)
