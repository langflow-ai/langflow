"""BetterToken OpenAI-compatible language model component."""

from __future__ import annotations

from typing import TYPE_CHECKING

import requests
from langchain_openai import ChatOpenAI
from lfx.base.models.model import LCModelComponent
from lfx.field_typing.range_spec import RangeSpec
from lfx.inputs.inputs import (
    BoolInput,
    DictInput,
    DropdownInput,
    HandleInput,
    IntInput,
    SecretStrInput,
    SliderInput,
)
from pydantic.v1 import SecretStr
from typing_extensions import override

if TYPE_CHECKING:
    from lfx.field_typing import LanguageModel

BETTERTOKEN_BASE_URL = "https://bettertoken.ai/v1"

DEFAULT_MODELS = [
    "gpt-4o-mini",
    "claude-sonnet-4-5",
]


class BetterTokenModelComponent(LCModelComponent):
    display_name = "BetterToken"
    description = "Generates text using BetterToken's OpenAI-compatible multi-model API gateway."
    icon = "Plug"
    name = "BetterTokenModel"

    inputs = [
        *LCModelComponent.get_base_inputs(),
        IntInput(
            name="max_tokens",
            display_name="Max Tokens",
            advanced=True,
            info="The maximum number of tokens to generate. Set to 0 for unlimited tokens.",
            range_spec=RangeSpec(min=0, max=128000),
        ),
        DictInput(
            name="model_kwargs",
            display_name="Model Kwargs",
            advanced=True,
            info="Additional keyword arguments to pass to the model.",
        ),
        BoolInput(
            name="json_mode",
            display_name="JSON Mode",
            advanced=True,
            info="If True, output JSON regardless of passing a schema.",
        ),
        DropdownInput(
            name="model_name",
            display_name="Model Name",
            advanced=False,
            options=DEFAULT_MODELS,
            value=DEFAULT_MODELS[0],
            refresh_button=True,
            info="Model ID from BetterToken's live /v1/models catalog.",
        ),
        SecretStrInput(
            name="api_key",
            display_name="BetterToken API Key",
            info="Your BetterToken API key (paid prepaid/monthly gateway; see https://bettertoken.ai/en/).",
            advanced=False,
            value="BETTERTOKEN_API_KEY",
            real_time_refresh=True,
        ),
        SliderInput(
            name="temperature",
            display_name="Temperature",
            value=0.1,
            range_spec=RangeSpec(min=0, max=2),
        ),
        IntInput(
            name="seed",
            display_name="Seed",
            info="Controls reproducibility when supported by the selected model.",
            advanced=True,
            value=1,
        ),
        HandleInput(
            name="output_parser",
            display_name="Output Parser",
            info="The parser to use to parse the output of the model.",
            advanced=True,
            input_types=["OutputParser"],
        ),
    ]

    def get_models(self) -> list[str]:
        url = f"{BETTERTOKEN_BASE_URL}/models"
        headers = {"Content-Type": "application/json"}
        api_key = getattr(self, "api_key", None)
        if api_key:
            token = SecretStr(api_key).get_secret_value() if isinstance(api_key, str) else api_key
            headers["Authorization"] = f"Bearer {token}"

        try:
            response = requests.get(url, headers=headers, timeout=10)
            response.raise_for_status()
            payload = response.json()
            data = payload.get("data", []) if isinstance(payload, dict) else []
            models = [item["id"] for item in data if isinstance(item, dict) and item.get("id")]
        except (requests.RequestException, ValueError) as e:
            self.status = f"Error fetching models: {e}"
            return DEFAULT_MODELS
        else:
            return models or DEFAULT_MODELS

    @override
    def update_build_config(self, build_config: dict, field_value: str, field_name: str | None = None):
        if field_name in {"api_key", "model_name"}:
            build_config["model_name"]["options"] = self.get_models()
        return build_config

    def build_model(self) -> LanguageModel:  # type: ignore[type-var]
        api_key = self.api_key
        raw_api_key = SecretStr(api_key).get_secret_value().strip() if isinstance(api_key, str) else ""
        if not raw_api_key:
            msg = "BetterToken API key is required."
            raise ValueError(msg)

        temperature = self.temperature
        model_name: str = self.model_name
        max_tokens = self.max_tokens
        model_kwargs = self.model_kwargs or {}
        json_mode = self.json_mode
        seed = self.seed

        try:
            output = ChatOpenAI(
                model=model_name,
                api_key=raw_api_key,
                max_tokens=max_tokens or None,
                temperature=temperature,
                model_kwargs=model_kwargs,
                streaming=self.stream,
                seed=seed,
                base_url=BETTERTOKEN_BASE_URL,
            )
        except Exception as e:
            msg = "Could not connect to BetterToken API."
            raise ValueError(msg) from e

        if json_mode:
            output = output.bind(response_format={"type": "json_object"})

        return output
