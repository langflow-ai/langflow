import httpx
from langchain_openai import ChatOpenAI
from lfx.base.models.model import LCModelComponent
from lfx.field_typing import LanguageModel
from lfx.field_typing.range_spec import RangeSpec
from lfx.inputs.inputs import DropdownInput, IntInput, SecretStrInput, SliderInput
from pydantic.v1 import SecretStr

WOWROUTER_API_BASE = "https://api.wowrouter.org/v1"
MODELS_LOAD_FAILED = "Failed to load models"


class WowRouterComponent(LCModelComponent):
    """WowRouter API component for language models."""

    display_name = "WowRouter"
    description = (
        "WowRouter provides unified access to multiple AI models from different providers, "
        "including free models, through a single OpenAI-compatible API key."
    )
    icon = "WowRouter"

    inputs = [
        *LCModelComponent.get_base_inputs(),
        SecretStrInput(name="api_key", display_name="API Key", required=True),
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
        """Fetch available chat models from WowRouter's public catalog."""
        try:
            response = httpx.get(f"{WOWROUTER_API_BASE}/models", timeout=10.0)
            response.raise_for_status()
            payload = response.json()
        except (httpx.RequestError, httpx.HTTPStatusError, ValueError) as e:
            # ValueError covers a non-JSON body (json.JSONDecodeError).
            self.log(f"Error fetching models: {e}")
            return []
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            self.log("Error fetching models: unexpected catalog structure")
            return []
        models = []
        for entry in payload["data"]:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or not entry["id"]:
                continue
            context = entry.get("context_length")
            # Null/missing/invalid context means unavailable; the model stays selectable.
            if not isinstance(context, int) or isinstance(context, bool) or context <= 0:
                context = None
            models.append({"id": entry["id"], "context": context})
        return sorted(models, key=lambda x: x["id"])

    def update_build_config(self, build_config: dict, field_value: str, field_name: str | None = None) -> dict:  # noqa: ARG002
        """Update model options."""
        models = self.fetch_models()
        if models:
            build_config["model_name"]["options"] = [m["id"] for m in models]
            build_config["model_name"]["tooltips"] = {
                m["id"]: f"{m['context']:,} tokens" if m["context"] else "Context unavailable" for m in models
            }
            build_config["model_name"]["info"] = ""
        else:
            # Keep the selected model and existing options; report the failure on the field instead.
            build_config["model_name"]["info"] = f"{MODELS_LOAD_FAILED}. Refresh to try again."
        return build_config

    def build_model(self) -> LanguageModel:
        """Build the WowRouter model."""
        if not self.api_key:
            msg = "API key is required"
            raise ValueError(msg)
        if not self.model_name or self.model_name in {"Loading...", MODELS_LOAD_FAILED}:
            msg = "Please select a model"
            raise ValueError(msg)

        return ChatOpenAI(
            model=self.model_name,
            openai_api_key=SecretStr(self.api_key).get_secret_value(),
            openai_api_base=WOWROUTER_API_BASE,
            temperature=self.temperature if self.temperature is not None else 0.7,
            max_tokens=int(self.max_tokens) if self.max_tokens else None,
        )
