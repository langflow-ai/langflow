import httpx
from langchain_openai import ChatOpenAI
from lfx.base.models.model import LCModelComponent
from lfx.field_typing import LanguageModel
from lfx.field_typing.range_spec import RangeSpec
from lfx.inputs.inputs import DictInput, DropdownInput, IntInput, SecretStrInput, SliderInput
from lfx.utils.secrets import secret_value_to_str

PROTOFACE_API_BASE = "https://llm.protoface.com/v1"
DEFAULT_MODELS = [
    "deepseek/deepseek-v4.1-flash-1214",
    "moonshotai/kimi-k3.1-pro",
    "z-ai/glm-5.3",
    "z-ai/glm-5.3-flash",
]
MODELS_LOAD_FAILED = "Could not refresh Protoface models. The current selection is unchanged."


class ProtofaceModelComponent(LCModelComponent):
    """Connect Protoface chat models to a Langflow flow."""

    display_name = "Protoface"
    description = "Generate text with Protoface's OpenAI-compatible chat API."
    icon = "Protoface"
    name = "ProtofaceModel"
    model_provider_id = "protoface"

    inputs = [
        *LCModelComponent.get_base_inputs(),
        SecretStrInput(
            name="api_key",
            display_name="Protoface API Key",
            required=True,
            real_time_refresh=True,
            info="Your Protoface API key. Get a key at https://protoface.com.",
        ),
        DropdownInput(
            name="model_name",
            display_name="Model",
            options=DEFAULT_MODELS,
            value=DEFAULT_MODELS[0],
            refresh_button=True,
            real_time_refresh=True,
            required=True,
        ),
        IntInput(
            name="max_tokens",
            display_name="Max Tokens",
            value=1024,
            advanced=True,
            range_spec=RangeSpec(min=1, max=1048576),
            info="Maximum generated tokens. The selected model's output limit also applies.",
        ),
        SliderInput(
            name="temperature",
            display_name="Temperature",
            value=0.7,
            range_spec=RangeSpec(min=0, max=2, step=0.01),
            advanced=True,
        ),
        DropdownInput(
            name="reasoning_effort",
            display_name="Reasoning Effort",
            options=["none", "low", "medium", "high"],
            value="none",
            advanced=True,
            info="Reasoning effort for models that support it.",
        ),
        DictInput(
            name="model_kwargs",
            display_name="Model Kwargs",
            advanced=True,
            info="Additional keyword arguments supported by the selected model.",
        ),
    ]

    def fetch_models(self, api_key: str | None = None) -> list[dict]:
        """Read model IDs and context limits from Protoface's model catalog."""
        token = secret_value_to_str(api_key if api_key is not None else self.api_key)
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            response = httpx.get(f"{PROTOFACE_API_BASE}/models", headers=headers, timeout=10.0)
            response.raise_for_status()
            data = response.json().get("data", [])
            if not isinstance(data, list):
                return []
            models = {}
            for model in data:
                if not isinstance(model, dict) or not isinstance(model.get("id"), str) or not model["id"]:
                    continue
                if model["id"] in models:
                    continue
                context = model.get("context_length")
                models[model["id"]] = {
                    "id": model["id"],
                    "context": context if isinstance(context, int) and context > 0 else 0,
                }
            return sorted(models.values(), key=lambda model: model["id"])
        except (httpx.HTTPError, ValueError, AttributeError):
            self.log(MODELS_LOAD_FAILED)
            return []

    def update_build_config(self, build_config: dict, field_value: str, field_name: str | None = None) -> dict:
        """Refresh the picker without discarding a saved model on an API failure."""
        if field_name not in {"api_key", "model_name"}:
            return build_config
        key_from_variable = build_config.get("api_key", {}).get("load_from_db", False)
        api_key = field_value if field_name == "api_key" and not key_from_variable else None
        models = self.fetch_models(api_key)
        model_config = build_config.get("model_name", {})
        if models:
            options = [model["id"] for model in models]
            selected = model_config.get("value")
            if selected and selected not in options:
                options.insert(0, selected)
            model_config["options"] = options
            model_config["tooltips"] = {
                model["id"]: f"{model['context']:,} context tokens" for model in models if model["context"]
            }
            model_config["info"] = ""
        else:
            model_config["info"] = MODELS_LOAD_FAILED
        build_config["model_name"] = model_config
        return build_config

    def build_model(self) -> LanguageModel:
        """Build the shared OpenAI-compatible client for the selected model."""
        token = secret_value_to_str(self.api_key)
        if not token:
            msg = "Protoface API key is required."
            raise ValueError(msg)
        if not self.model_name:
            msg = "Please select a Protoface model."
            raise ValueError(msg)
        return ChatOpenAI(
            model=self.model_name,
            api_key=token,
            base_url=PROTOFACE_API_BASE,
            temperature=self.temperature,
            max_tokens=self.max_tokens or None,
            model_kwargs=self.model_kwargs or {},
            reasoning_effort=self.reasoning_effort,
            streaming=bool(self.stream),
            stream_usage=True,
        )
