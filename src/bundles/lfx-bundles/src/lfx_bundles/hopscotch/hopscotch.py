from typing import Any

import httpx
from langchain_openai import ChatOpenAI
from lfx.base.models.model import LCModelComponent
from lfx.field_typing import LanguageModel
from lfx.field_typing.range_spec import RangeSpec
from lfx.inputs.inputs import DropdownInput, IntInput, SecretStrInput, SliderInput
from pydantic.v1 import SecretStr

HOPSCOTCH_API_BASE = "https://api.hopscotchlabs.ai/v1"
DEFAULT_MODEL = "z-ai/glm-5.3"
MODELS_LOAD_FAILED = "Failed to load models"
MODEL_INFO = "Model ids name the serving provider, for example z-ai/glm-5.3."


def _serves_chat(model: dict) -> bool:
    """Keep models that serve chat completions; the catalog also lists embedding, image and audio models.

    Entries without the `uniblock` block are kept, since nothing says they are not chat models.
    """
    vendor = model.get("uniblock")
    if vendor is None:
        return True
    families = vendor.get("endpoint_families") if isinstance(vendor, dict) else None
    return isinstance(families, list) and "chat_completions" in families


class HopscotchComponent(LCModelComponent):
    """Hopscotch API component for language models."""

    display_name = "Hopscotch"
    description = "OpenAI-compatible LLM router with 500+ models at provider rate-card prices."
    icon = "Hopscotch"

    inputs = [
        *LCModelComponent.get_base_inputs(),
        SecretStrInput(name="api_key", display_name="API Key", required=True),
        DropdownInput(
            name="model_name",
            display_name="Model",
            info=MODEL_INFO,
            options=[DEFAULT_MODEL],
            value=DEFAULT_MODEL,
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
        IntInput(name="max_tokens", display_name="Max Tokens", value=2048, advanced=True),
    ]

    def fetch_models(self) -> list[dict]:
        """Fetch available chat models from Hopscotch."""
        if not self.api_key:
            return []
        try:
            response = httpx.get(
                f"{HOPSCOTCH_API_BASE}/models",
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
        return sorted(
            [
                {"id": m["id"]}
                for m in models
                if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"] and _serves_chat(m)
            ],
            key=lambda x: x["id"],
        )

    def update_build_config(self, build_config: dict, field_value: str, field_name: str | None = None) -> dict:  # noqa: ARG002
        """Update model options."""
        models = self.fetch_models()
        if models:
            model_ids = [m["id"] for m in models if m["id"] != DEFAULT_MODEL]
            build_config["model_name"]["options"] = [DEFAULT_MODEL, *model_ids]
            build_config["model_name"]["info"] = MODEL_INFO
        elif self.api_key:
            # Keep the selected model and existing options; report the failure on the field instead.
            build_config["model_name"]["info"] = f"{MODELS_LOAD_FAILED}. Check your API key and refresh."
        return build_config

    def build_model(self) -> LanguageModel:
        """Build the Hopscotch model."""
        if not self.api_key:
            msg = "API key is required"
            raise ValueError(msg)
        if not self.model_name or self.model_name in {"Loading...", MODELS_LOAD_FAILED}:
            msg = "Please select a model"
            raise ValueError(msg)

        kwargs: dict[str, Any] = {
            "model": self.model_name,
            "openai_api_key": SecretStr(self.api_key).get_secret_value(),
            "openai_api_base": HOPSCOTCH_API_BASE,
            "temperature": self.temperature if self.temperature is not None else 0.7,
        }

        if self.max_tokens:
            kwargs["max_tokens"] = int(self.max_tokens)

        return ChatOpenAI(**kwargs)
