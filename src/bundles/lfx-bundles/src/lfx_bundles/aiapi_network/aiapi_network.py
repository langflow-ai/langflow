import httpx
from langchain_openai import ChatOpenAI
from lfx.base.models.model import LCModelComponent
from lfx.field_typing import LanguageModel
from lfx.field_typing.range_spec import RangeSpec
from lfx.inputs.inputs import DropdownInput, IntInput, SecretStrInput, SliderInput
from pydantic import SecretStr

AIAPI_NETWORK_API_BASE = "https://api.aiapi.network/v1"
MODELS_LOAD_FAILED = "Failed to load models"


class AIAPINetworkComponent(LCModelComponent):
    """AI API (aiapi.network) component for language models."""

    display_name = "AI API (aiapi.network)"
    description = "AI API (aiapi.network) serves models from several labs through an OpenAI-compatible endpoint."
    icon = "AIAPINetwork"
    name = "AIAPINetworkComponent"

    inputs = [
        *LCModelComponent.get_base_inputs(),
        SecretStrInput(name="api_key", display_name="AI API (aiapi.network) API Key", required=True),
        DropdownInput(
            name="model_name",
            display_name="Model",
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
        IntInput(name="max_tokens", display_name="Max Tokens", advanced=True),
    ]

    def fetch_models(self) -> list[dict]:
        """Fetch the text models that the API key can use."""
        if not self.api_key:
            return []
        try:
            response = httpx.get(
                f"{AIAPI_NETWORK_API_BASE}/models",
                headers={"Authorization": f"Bearer {self.api_key}"},
                timeout=10.0,
            )
            response.raise_for_status()
            models = response.json()["data"]
            return sorted(
                (
                    {"id": m["id"], "context": m.get("context_length")}
                    for m in models
                    if m.get("id") and m.get("type") == "text"
                ),
                key=lambda m: m["id"],
            )
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as e:
            self.log(f"Error fetching models: {e}")
            return []

    def update_build_config(self, build_config: dict, field_value: str, field_name: str | None = None) -> dict:  # noqa: ARG002
        """Update model options."""
        models = self.fetch_models()
        if models:
            build_config["model_name"]["options"] = [m["id"] for m in models]
            build_config["model_name"]["tooltips"] = {
                m["id"]: f"{m['context']:,} tokens" for m in models if m["context"] and isinstance(m["context"], int)
            }
            build_config["model_name"]["info"] = ""
        elif self.api_key:
            # Keep the selected model and existing options; report the failure on the field instead.
            build_config["model_name"]["info"] = f"{MODELS_LOAD_FAILED}. Check your API key and refresh."
        return build_config

    def build_model(self) -> LanguageModel:
        """Build the chat model."""
        if not self.api_key:
            msg = "API key is required"
            raise ValueError(msg)
        if not self.model_name:
            msg = "Please select a model"
            raise ValueError(msg)

        model = ChatOpenAI(
            model=self.model_name,
            api_key=SecretStr(self.api_key),
            base_url=AIAPI_NETWORK_API_BASE,
            temperature=self.temperature if self.temperature is not None else 0.7,
            max_tokens=int(self.max_tokens) if self.max_tokens else None,
        )
        # The OpenAI SDK adds OPENAI_CUSTOM_HEADERS, OPENAI_ORG_ID and OPENAI_PROJECT_ID to every client, and LangChain
        # adds OPENAI_ORGANIZATION. They belong to another service and can even replace the API key.
        for client in (model.root_client, model.root_async_client):
            client._custom_headers = {}  # noqa: SLF001
            client.organization = None
            client.project = None
        return model
