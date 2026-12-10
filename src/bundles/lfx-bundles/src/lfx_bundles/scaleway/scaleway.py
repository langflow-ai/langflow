from typing import TypedDict, cast
from uuid import UUID

import httpx
from langchain_openai import ChatOpenAI
from lfx.base.models.model import LCModelComponent
from lfx.field_typing import LanguageModel
from lfx.inputs.inputs import DropdownInput, SecretStrInput, StrInput
from lfx.utils.ssrf_httpx import (
    ssrf_protected_strict_openai_clients_for_url,
    ssrf_safe_httpx_get,
)
from pydantic.v1 import SecretStr

SCALEWAY_API_BASE = "https://api.scaleway.ai"
SCALEWAY_CATALOG_URL = "https://api.scaleway.com/product-catalog/v2alpha1/public-catalog/products"
MODELS_LOAD_FAILED = "Failed to load models"


class _OpenAIClientKwargs(TypedDict, total=False):
    http_client: httpx.Client
    http_async_client: httpx.AsyncClient


class ScalewayComponent(LCModelComponent):
    """Scaleway Generative APIs component for chat models."""

    display_name = "Scaleway"
    description = "Access Scaleway chat models through its OpenAI-compatible API."
    icon = "Scaleway"

    inputs = [
        *LCModelComponent.get_base_inputs(),
        SecretStrInput(
            name="api_key",
            display_name="API Key",
            required=True,
        ),
        StrInput(
            name="project_id",
            display_name="Project ID",
            value="",
            required=False,
            real_time_refresh=True,
            info="Optional Scaleway project ID.",
        ),
        DropdownInput(
            name="model_name",
            display_name="Model",
            options=[],
            value="",
            refresh_button=True,
            real_time_refresh=True,
            required=True,
        ),
    ]

    def get_base_url(self) -> str:
        """Return the default or project-scoped API base URL."""
        project_id = (self.project_id or "").strip()
        if not project_id:
            return f"{SCALEWAY_API_BASE}/v1"

        try:
            project_id = str(UUID(project_id))
        except ValueError:
            msg = "Project ID must be a valid UUID."
            raise ValueError(msg) from None

        return f"{SCALEWAY_API_BASE}/{project_id}/v1"

    def fetch_models(self) -> list[str]:
        """Discover available models supporting chat completions."""
        if not self.api_key:
            return []

        try:
            response = ssrf_safe_httpx_get(
                f"{self.get_base_url()}/models",
                headers={"Authorization": (f"Bearer {SecretStr(self.api_key).get_secret_value()}")},
                timeout=10.0,
            )
            response.raise_for_status()

            catalog = ssrf_safe_httpx_get(
                SCALEWAY_CATALOG_URL,
                params={"product_types": "generative_apis"},
                timeout=10.0,
            )
            catalog.raise_for_status()

            chat_models = {
                product["product"]
                for product in catalog.json().get("products", [])
                if product.get("product")
                and "/v1/chat/completions"
                in product.get("properties", {}).get("generative_apis", {}).get("supported_apis", [])
            }

            return sorted({model["id"] for model in response.json().get("data", []) if model.get("id") in chat_models})

        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            self.log(MODELS_LOAD_FAILED)
            return []

    def update_build_config(
        self,
        build_config: dict,
        field_value: str,  # noqa: ARG002
        field_name: str | None = None,
    ) -> dict:
        """Refresh available chat models."""
        if field_name not in {"api_key", "project_id", "model_name", None}:
            return build_config

        models = self.fetch_models()

        if models:
            build_config["model_name"]["options"] = models
            build_config["model_name"]["info"] = ""
        elif self.api_key:
            build_config["model_name"]["info"] = f"{MODELS_LOAD_FAILED}. Check your configuration and refresh."

        return build_config

    def build_model(self) -> LanguageModel:
        """Build the OpenAI-compatible Scaleway chat model."""
        if not self.api_key:
            msg = "API key is required."
            raise ValueError(msg)

        if not self.model_name or self.model_name in {"Loading...", MODELS_LOAD_FAILED}:
            msg = "Please select a model."
            raise ValueError(msg)

        base_url = self.get_base_url()
        client_kwargs = cast(
            "_OpenAIClientKwargs",
            ssrf_protected_strict_openai_clients_for_url(base_url),
        )

        return ChatOpenAI(
            model=self.model_name,
            openai_api_key=SecretStr(self.api_key).get_secret_value(),
            openai_api_base=base_url,
            **client_kwargs,
        )
