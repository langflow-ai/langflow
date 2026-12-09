import httpx
from langchain_openai import ChatOpenAI
from lfx.base.models.model import LCModelComponent
from lfx.field_typing import LanguageModel
from lfx.field_typing.range_spec import RangeSpec
from lfx.inputs.inputs import DropdownInput, IntInput, SecretStrInput, SliderInput
from pydantic.v1 import SecretStr

PHASE_ROUTER_API_BASE = "https://router.phase.xyz/v1"
DEFAULT_MODEL = "auto"
MODELS_LOAD_FAILED = "Failed to load models"


class PhaseRouterComponent(LCModelComponent):
    """Phase Router API component for language models."""

    display_name = "Phase Router"
    description = (
        "Phase Router serves open and closed chat models through one OpenAI-compatible API; "
        "the model 'auto' picks the cheapest model that can do the task."
    )
    icon = "PhaseRouter"

    inputs = [
        *LCModelComponent.get_base_inputs(),
        SecretStrInput(name="api_key", display_name="API Key", required=True),
        DropdownInput(
            name="model_name",
            display_name="Model",
            options=[DEFAULT_MODEL],
            value=DEFAULT_MODEL,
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
        """Fetch available chat models from Phase Router.

        The model list is public, so discovery sends no key. Media, embedding and rerank models are filtered out by
        the `phase.kind` field. Any failure, including a malformed catalog, returns an empty list so the refresh keeps
        the current selection.
        """
        try:
            response = httpx.get(f"{PHASE_ROUTER_API_BASE}/models", timeout=10.0)
            response.raise_for_status()
            payload = response.json()
        except (httpx.RequestError, httpx.HTTPStatusError, ValueError) as e:
            self.log(f"Error fetching models: {e}")
            return []
        models = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(models, list):
            self.log("Error fetching models: unexpected response shape")
            return []
        results = []
        for m in models:
            if not isinstance(m, dict):
                continue
            model_id = m.get("id")
            meta = m.get("phase") if isinstance(m.get("phase"), dict) else {}
            if not isinstance(model_id, str) or not model_id or meta.get("kind") != "chat":
                continue
            name = meta.get("display_name")
            context = meta.get("context_window")
            results.append(
                {
                    "id": model_id,
                    "name": name if isinstance(name, str) and name else model_id,
                    "context": context if isinstance(context, int) else 0,
                }
            )
        # `auto` first, then the rest by id.
        return sorted(results, key=lambda x: (x["id"] != DEFAULT_MODEL, x["id"]))

    def update_build_config(self, build_config: dict, field_value: str, field_name: str | None = None) -> dict:  # noqa: ARG002
        """Update model options."""
        models = self.fetch_models()
        if models:
            build_config["model_name"]["options"] = [m["id"] for m in models]
            build_config["model_name"]["tooltips"] = {m["id"]: f"{m['name']} ({m['context']:,} tokens)" for m in models}
            build_config["model_name"]["info"] = ""
        else:
            # Keep the selected model and existing options; report the failure on the field instead.
            build_config["model_name"]["info"] = f"{MODELS_LOAD_FAILED}. Check your connection and refresh."
        return build_config

    def build_model(self) -> LanguageModel:
        """Build the Phase Router model."""
        if not self.api_key:
            msg = "API key is required"
            raise ValueError(msg)
        if not self.model_name or self.model_name in {"Loading...", MODELS_LOAD_FAILED}:
            msg = "Please select a model"
            raise ValueError(msg)

        kwargs = {
            "model": self.model_name,
            "openai_api_key": SecretStr(self.api_key).get_secret_value(),
            "openai_api_base": PHASE_ROUTER_API_BASE,
            "temperature": self.temperature if self.temperature is not None else 0.7,
        }

        if self.max_tokens:
            kwargs["max_tokens"] = int(self.max_tokens)

        return ChatOpenAI(**kwargs)
