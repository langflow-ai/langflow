from typing import Any

import httpx
from lfx.base.models.model import LCModelComponent
from lfx.field_typing import LanguageModel
from lfx.field_typing.range_spec import RangeSpec
from lfx.inputs.inputs import DropdownInput, IntInput, SecretStrInput, SliderInput
from pydantic import SecretStr

NODECODE_API_BASE = "https://api.nodecode.ai/v1"
DEFAULT_MODELS = ["nodecode-cyber-v1", "nodecode-decide-v1"]
MODELS_LOAD_FAILED = "Failed to load models"


class NodecodeComponent(LCModelComponent):
    """Nodecode API component for OpenAI-compatible chat models."""

    display_name = "Nodecode"
    description = (
        "Generate text using Nodecode's OpenAI-compatible API with zero data retention (Cyber v1 and Decide v1)."
    )
    icon = "Nodecode"

    inputs = [
        *LCModelComponent.get_base_inputs(),
        SecretStrInput(
            name="api_key",
            display_name="Nodecode API Key",
            info="The Nodecode API key to use for authentication.",
            required=True,
        ),
        DropdownInput(
            name="model_name",
            display_name="Model",
            options=list(DEFAULT_MODELS),
            value=DEFAULT_MODELS[0],
            refresh_button=True,
            real_time_refresh=True,
            required=True,
            info="The Nodecode chat model to use. Click refresh to load available chat models from Nodecode.",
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
            advanced=True,
            info="Maximum number of tokens to generate. Leave empty or set to 0 for the model default.",
            range_spec=RangeSpec(min=0, max=131072),
        ),
    ]

    def fetch_models(self) -> list[dict[str, Any]]:
        """Fetch available chat models from the public Nodecode model catalog."""
        try:
            response = httpx.get(f"{NODECODE_API_BASE}/models", timeout=10.0)
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                return []
            models = payload.get("data", [])
            if not isinstance(models, list):
                return []
            chat_models: list[dict[str, Any]] = []
            for model in models:
                if not isinstance(model, dict):
                    continue
                model_id = model.get("id")
                if not isinstance(model_id, str) or not model_id.strip():
                    continue
                kind = model.get("kind")
                if kind is not None and kind != "chat":
                    continue
                raw_name = model.get("name")
                name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else model_id
                raw_context = model.get("context_length")
                context = (
                    raw_context
                    if isinstance(raw_context, int) and not isinstance(raw_context, bool) and raw_context > 0
                    else None
                )
                chat_models.append({"id": model_id, "name": name, "context": context})
            return sorted(chat_models, key=lambda item: item["id"])
        except (httpx.RequestError, httpx.HTTPStatusError, ValueError) as e:
            self.log(f"Error fetching Nodecode models: {e}")
            return []

    def update_build_config(
        self,
        build_config: dict[str, Any],
        field_value: Any,  # noqa: ARG002
        field_name: str | None = None,  # noqa: ARG002
    ) -> dict[str, Any]:
        """Refresh the list of available Nodecode chat models."""
        models = self.fetch_models()
        if models:
            build_config["model_name"]["options"] = [model["id"] for model in models]
            build_config["model_name"]["tooltips"] = {
                model["id"]: (
                    f"{model['name']} ({model['context']:,} tokens)" if model["context"] is not None else model["name"]
                )
                for model in models
            }
            if not build_config["model_name"].get("value"):
                build_config["model_name"]["value"] = models[0]["id"]
            build_config["model_name"]["info"] = ""
        else:
            # Keep the selected model and existing options; report the failure on the field instead.
            build_config["model_name"]["info"] = f"{MODELS_LOAD_FAILED}. Check your connection and refresh."
        return build_config

    def build_model(self) -> LanguageModel:
        """Build the Nodecode ChatOpenAI model."""
        try:
            from langchain_openai import ChatOpenAI
        except ImportError as e:
            msg = 'langchain-openai is required for Nodecode. Install with `uv pip install "lfx-bundles[nodecode]"`.'
            raise ImportError(msg) from e

        raw_key = SecretStr(self.api_key).get_secret_value().strip() if self.api_key else ""
        if not raw_key:
            msg = "API key is required"
            raise ValueError(msg)

        if not self.model_name or self.model_name in {"Loading...", MODELS_LOAD_FAILED}:
            msg = "Please select a model"
            raise ValueError(msg)

        temperature = self.temperature if self.temperature is not None else 0.7
        max_tokens: int | None = None
        if self.max_tokens is not None:
            parsed_max_tokens = int(self.max_tokens)
            if parsed_max_tokens > 0:
                max_tokens = parsed_max_tokens

        return ChatOpenAI(
            model=self.model_name,
            api_key=SecretStr(raw_key),
            base_url=NODECODE_API_BASE,
            temperature=temperature,
            max_tokens=max_tokens,
            streaming=bool(getattr(self, "stream", False)),
        )
