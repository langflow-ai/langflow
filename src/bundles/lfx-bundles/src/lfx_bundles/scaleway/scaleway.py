from typing import TypedDict, cast
from uuid import UUID

import httpx
from langchain_openai import ChatOpenAI
from lfx.base.models.model import LCModelComponent
from lfx.field_typing import LanguageModel
from lfx.field_typing.range_spec import RangeSpec
from lfx.inputs.inputs import DropdownInput, IntInput, SecretStrInput, SliderInput, StrInput
from lfx.utils.ssrf_httpx import (
    ssrf_protected_strict_openai_clients_for_url,
    ssrf_safe_httpx_get,
)
from pydantic.v1 import SecretStr

SCALEWAY_API_BASE = "https://api.scaleway.ai"
SCALEWAY_CATALOG_URL = "https://api.scaleway.com/product-catalog/v2alpha1/public-catalog/products"
MODELS_LOAD_FAILED = "Failed to load models"
CATALOG_FALLBACK_WARNING = "Product catalog unavailable. Some listed models may not support chat completions."
CATALOG_PAGE_SIZE = 100
CATALOG_MAX_PAGES = 100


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
            info="Optional Scaleway project ID.",
        ),
        DropdownInput(
            name="model_name",
            display_name="Model",
            options=[],
            value="",
            refresh_button=True,
            required=True,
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
            info="Maximum output tokens. Leave unset or set to 0 to use the API default.",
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

    def fetch_catalog_chat_models(self) -> set[str]:
        """Collect chat model IDs across all product catalog pages."""
        chat_models: set[str] = set()
        received = 0

        for page in range(1, CATALOG_MAX_PAGES + 1):
            catalog = ssrf_safe_httpx_get(
                SCALEWAY_CATALOG_URL,
                params={
                    "product_types": "generative_apis",
                    "page": page,
                    "page_size": CATALOG_PAGE_SIZE,
                },
                timeout=10.0,
            )
            catalog.raise_for_status()

            payload = catalog.json()
            products = payload["products"]
            total_count = payload["total_count"]

            if not isinstance(products, list) or not isinstance(total_count, int) or total_count < 0:
                msg = "Invalid product catalog response."
                raise ValueError(msg)

            for product in products:
                if product.get("product") and "/v1/chat/completions" in product.get("properties", {}).get(
                    "generative_apis", {}
                ).get("supported_apis", []):
                    chat_models.add(product["product"])

            received += len(products)

            if received >= total_count:
                return chat_models

            if not products:
                msg = "Incomplete product catalog response."
                raise ValueError(msg)

        msg = "Product catalog pagination limit exceeded."
        raise ValueError(msg)

    def fetch_models(self) -> list[str]:
        """Discover available models, filtering for chat when possible."""
        self._catalog_fallback = False
        if not self.api_key:
            return []

        try:
            response = ssrf_safe_httpx_get(
                f"{self.get_base_url()}/models",
                headers={"Authorization": (f"Bearer {SecretStr(self.api_key).get_secret_value()}")},
                timeout=10.0,
            )
            response.raise_for_status()

            models = response.json()["data"]
            if not isinstance(models, list):
                msg = "Invalid models response."
                raise TypeError(msg)

            available_models = {model["id"] for model in models if isinstance(model.get("id"), str) and model["id"]}

        except (httpx.HTTPError, ValueError, TypeError, AttributeError, KeyError):
            self.log(MODELS_LOAD_FAILED)
            return []

        if not available_models:
            return []

        try:
            chat_models = self.fetch_catalog_chat_models()
        except (httpx.HTTPError, ValueError, TypeError, AttributeError, KeyError):
            self._catalog_fallback = True
            self.log(CATALOG_FALLBACK_WARNING)
            return sorted(available_models)

        return sorted(available_models & chat_models)

    def update_build_config(
        self,
        build_config: dict,
        field_value: str,  # noqa: ARG002
        field_name: str | None = None,
    ) -> dict:
        """Refresh available chat models."""
        if field_name not in {"model_name", None}:
            return build_config

        models = self.fetch_models()

        if models:
            build_config["model_name"]["options"] = models
            build_config["model_name"]["info"] = CATALOG_FALLBACK_WARNING if self._catalog_fallback else ""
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
            temperature=self.temperature if self.temperature is not None else 0.7,
            max_tokens=self.max_tokens or None,
            **client_kwargs,
        )
