from typing import Any

from langchain_openai import ChatOpenAI
from lfx.base.models.model import LCModelComponent
from lfx.base.models.openai_constants import (
    OPENAI_CHAT_MODEL_NAMES,
    OPENAI_MODELS_DETAILED,
    OPENAI_REASONING_MODEL_NAMES,
)
from lfx.base.models.provider_ssrf import ensure_credential_endpoint_allowed, openai_compatible_client_kwargs
from lfx.field_typing import LanguageModel
from lfx.field_typing.range_spec import RangeSpec
from lfx.inputs.inputs import BoolInput, DictInput, DropdownInput, IntInput, SecretStrInput, SliderInput, StrInput
from lfx.log.logger import logger
from lfx.utils.secrets import secret_value_to_str

DEFAULT_OPENAI_API_BASE = "https://api.openai.com/v1"

# Listed here rather than read from lfx metadata: this bundle also installs on lfx 1.14.0,
# which does not flag these models as deprecated.
RETIRING_MODELS = frozenset(
    {
        "gpt-5",
        "gpt-5-mini",
        "gpt-5-nano",
        "gpt-5-2025-08-07",
        "gpt-5-mini-2025-08-07",
        "gpt-5-nano-2025-08-07",
    }
)
HIDDEN_MODELS = RETIRING_MODELS | {model["name"] for model in OPENAI_MODELS_DETAILED if model.get("deprecated")}
MODEL_OPTIONS = [name for name in OPENAI_CHAT_MODEL_NAMES + OPENAI_REASONING_MODEL_NAMES if name not in HIDDEN_MODELS]


class OpenAIModelComponent(LCModelComponent):
    display_name = "OpenAI"
    description = "Generates text using OpenAI LLMs."
    icon = "OpenAI"
    name = "OpenAIModel"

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
            info="If True, it will output JSON regardless of passing a schema.",
        ),
        DropdownInput(
            name="model_name",
            display_name="Model Name",
            advanced=False,
            options=MODEL_OPTIONS,
            value=MODEL_OPTIONS[0],
            combobox=True,
            real_time_refresh=True,
        ),
        StrInput(
            name="openai_api_base",
            display_name="OpenAI API Base",
            advanced=True,
            info="The base URL of the OpenAI API. "
            "Defaults to https://api.openai.com/v1. "
            "You can change this to use other APIs like JinaChat, LocalAI and Prem.",
        ),
        SecretStrInput(
            name="api_key",
            display_name="OpenAI API Key",
            info="The OpenAI API Key to use for the OpenAI model.",
            advanced=False,
            value="OPENAI_API_KEY",
            required=True,
        ),
        SliderInput(
            name="temperature",
            display_name="Temperature",
            value=0.1,
            range_spec=RangeSpec(min=0, max=1, step=0.01),
            show=True,
        ),
        IntInput(
            name="seed",
            display_name="Seed",
            info="The seed controls the reproducibility of the job.",
            advanced=True,
            value=1,
        ),
        IntInput(
            name="max_retries",
            display_name="Max Retries",
            info="The maximum number of retries to make when generating.",
            advanced=True,
            value=5,
        ),
        IntInput(
            name="timeout",
            display_name="Timeout",
            info="The timeout for requests to OpenAI completion API.",
            advanced=True,
            value=700,
        ),
    ]

    def build_model(self) -> LanguageModel:  # type: ignore[type-var]
        if warning := self._get_model_migration_warning(self.model_name):
            logger.warning(warning)
        logger.debug(f"Executing request with model: {self.model_name}")
        logger.debug(f"API key type: {type(self.api_key)}, value: {'***' if self.api_key else None}")
        api_key_value = secret_value_to_str(self.api_key) if self.api_key else None
        logger.debug(f"Final api_key_value type: {type(api_key_value)}, value: {'***' if api_key_value else None}")

        # Handle model_kwargs and ensure api_key doesn't conflict
        model_kwargs = self.model_kwargs or {}
        # Remove api_key from model_kwargs if it exists to prevent conflicts
        if "api_key" in model_kwargs:
            logger.warning("api_key found in model_kwargs, removing to prevent conflicts")
            model_kwargs = dict(model_kwargs)  # Make a copy
            del model_kwargs["api_key"]

        parameters = {
            "api_key": api_key_value,
            "model_name": self.model_name,
            "max_tokens": self.max_tokens or None,
            "model_kwargs": model_kwargs,
            "base_url": self.openai_api_base or DEFAULT_OPENAI_API_BASE,
            "max_retries": self.max_retries,
            "timeout": self.timeout,
        }

        # A key that resolves to a value held in the server process environment is the
        # operator's credential: it may only leave the deployment to an endpoint the
        # operator sanctioned (the default OpenAI endpoint or an allowlisted host).
        # api_key_value is the exact expression handed to ChatOpenAI below: when it is None the
        # SDK resolves OPENAI_API_KEY from the server environment itself, so the guard has to
        # know that variable to see the credential that would actually be sent.
        ensure_credential_endpoint_allowed(
            api_key_value,
            self.openai_api_base,
            default_url=DEFAULT_OPENAI_API_BASE,
            sdk_env_fallback="OPENAI_API_KEY",
        )

        # openai_api_base is tenant-editable and the SDK sends the operator's stored API key to
        # whatever host it names. Apply the connector SSRF policy and route a custom endpoint
        # through DNS-pinned, redirect-free clients. No-op for the default OpenAI endpoint.
        parameters.update(openai_compatible_client_kwargs(self.openai_api_base, default_url=DEFAULT_OPENAI_API_BASE))

        # TODO: Revisit if/once parameters are supported for reasoning models
        unsupported_params_for_reasoning_models = ["temperature", "seed"]

        if self.model_name not in OPENAI_REASONING_MODEL_NAMES:
            parameters["temperature"] = self.temperature if self.temperature is not None else 0.1
            parameters["seed"] = self.seed
        else:
            params_str = ", ".join(unsupported_params_for_reasoning_models)
            logger.debug(f"{self.model_name} is a reasoning model, {params_str} are not configurable. Ignoring.")

        parameters["stream_usage"] = True
        output = ChatOpenAI(**parameters)
        if self.json_mode:
            output = output.bind(response_format={"type": "json_object"})

        return output

    def _get_exception_message(self, e: Exception):
        """Get a message from an OpenAI exception.

        Args:
            e (Exception): The exception to get the message from.

        Returns:
            str: The message from the exception.
        """
        try:
            from openai import BadRequestError, NotFoundError
        except ImportError:
            return None
        if isinstance(e, NotFoundError):
            body = getattr(e, "body", None) or {}
            if isinstance(body, dict) and body.get("code") == "model_not_found":
                if warning := self._get_model_migration_warning(self.model_name):
                    return warning
                return (
                    f"Model '{self.model_name}' is not available for this OpenAI account. "
                    "Your API tier may not have access yet — check "
                    "https://platform.openai.com/settings/organization/limits "
                    "or select a different model."
                )
        if isinstance(e, BadRequestError):
            message = e.body.get("message")
            if message:
                return message
        return None

    def _get_model_migration_warning(self, model_name: str) -> str:
        if model_name not in RETIRING_MODELS:
            return ""
        return (
            f"Migration required: OpenAI lists {model_name} for API shutdown on 2026-12-11. "
            "Select and test a supported replacement. The saved model has not been changed. "
            "See https://developers.openai.com/api/docs/deprecations#upcoming-deprecations."
        )

    async def update_frontend_node(self, new_frontend_node: dict, current_frontend_node: dict) -> dict:
        new_frontend_node = await super().update_frontend_node(new_frontend_node, current_frontend_node)
        template = new_frontend_node["template"]
        self.update_build_config(template, template["model_name"]["value"], "model_name")
        return new_frontend_node

    def update_build_config(self, build_config: dict, field_value: Any, field_name: str | None = None) -> dict:
        if field_name == "model_name" and "model_name" in build_config:
            build_config["model_name"]["helper_text"] = self._get_model_migration_warning(field_value)
        if field_name in {"base_url", "model_name", "api_key"} and field_value in OPENAI_REASONING_MODEL_NAMES:
            build_config["temperature"]["show"] = False
            build_config["seed"]["show"] = False
            # Hide system_message for o1 models - currently unsupported
            if field_value.startswith("o1") and "system_message" in build_config:
                build_config["system_message"]["show"] = False
        if field_name in {"base_url", "model_name", "api_key"} and field_value in OPENAI_CHAT_MODEL_NAMES:
            build_config["temperature"]["show"] = True
            build_config["seed"]["show"] = True
            if "system_message" in build_config:
                build_config["system_message"]["show"] = True
        return build_config
