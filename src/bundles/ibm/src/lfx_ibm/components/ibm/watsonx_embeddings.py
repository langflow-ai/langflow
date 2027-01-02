from typing import Any

from lfx.base.embeddings.model import LCEmbeddingsModel
from lfx.base.models.model_utils import get_watsonx_embedding_models
from lfx.base.models.provider_ssrf import ensure_credential_endpoint_allowed, validate_provider_base_url
from lfx.field_typing import Embeddings
from lfx.io import BoolInput, DropdownInput, IntInput, Output, SecretStrInput, StrInput
from lfx.log.logger import logger
from lfx.schema.dotdict import dotdict
from lfx.utils.secrets import secret_value_to_str


def _load_watsonx_embeddings():
    try:
        from ibm_watsonx_ai.metanames import EmbedTextParamsMetaNames
        from langchain_ibm import WatsonxEmbeddings
    except ModuleNotFoundError as exc:
        if exc.name in {"ibm_watsonx_ai", "langchain_ibm"}:
            msg = (
                "IBM watsonx.ai Embeddings requires 'ibm-watsonx-ai' and 'langchain-ibm', which are not installed. "
                "They do not support Python 3.15 yet; use Python 3.11-3.14."
            )
            raise ModuleNotFoundError(msg, name=exc.name) from exc
        raise
    return WatsonxEmbeddings, EmbedTextParamsMetaNames


class WatsonxEmbeddingsComponent(LCEmbeddingsModel):
    """LFX component for IBM watsonx.ai embeddings."""

    model_provider_id = "ibm-watsonx"
    display_name = "IBM watsonx.ai Embeddings"
    description = "Generate embeddings using IBM watsonx.ai models."
    icon = "WatsonxAI"
    name = "WatsonxEmbeddingsComponent"

    # models present in all the regions
    _default_models = [
        "sentence-transformers/all-minilm-l12-v2",
        "ibm/slate-125m-english-rtrvr-v2",
        "ibm/slate-30m-english-rtrvr-v2",
        "intfloat/multilingual-e5-large",
    ]
    _urls = [
        "https://us-south.ml.cloud.ibm.com",
        "https://eu-de.ml.cloud.ibm.com",
        "https://eu-gb.ml.cloud.ibm.com",
        "https://au-syd.ml.cloud.ibm.com",
        "https://jp-tok.ml.cloud.ibm.com",
        "https://ca-tor.ml.cloud.ibm.com",
        "https://ap-south-1.aws.wxai.ibm.com",
    ]

    inputs = [
        DropdownInput(
            name="url",
            display_name="watsonx API Endpoint",
            info="The base URL of the API.",
            value=None,
            options=_urls,
            real_time_refresh=True,
        ),
        StrInput(
            name="project_id",
            display_name="watsonx Project_ID",
            required=False,
            info="The project ID associated with the embedding model.",
        ),
        StrInput(
            name="space_id",
            display_name="watsonx Space_ID",
            required=False,
            info="The deployment space ID associated with the embedding model.",
        ),
        SecretStrInput(
            name="api_key",
            display_name="Watsonx API Key",
            info="The API Key to use for the model.",
            required=True,
        ),
        DropdownInput(
            name="model_name",
            display_name="Model Name",
            options=[],
            value=None,
            dynamic=True,
            required=True,
        ),
        IntInput(
            name="truncate_input_tokens",
            display_name="Truncate Input Tokens",
            advanced=True,
            value=200,
        ),
        BoolInput(
            name="input_text",
            display_name="Include the original text in the output",
            value=True,
            advanced=True,
        ),
    ]

    # Explicit re-declaration mirrors LCEmbeddingsModel.outputs so the
    # bundle's static AST validator (``lfx extension validate``) detects
    # the entry-point method without having to resolve the MRO.
    outputs = [
        Output(display_name="Embedding Model", name="embeddings", method="build_embeddings"),
    ]

    @staticmethod
    def fetch_models(base_url: str) -> list[str]:
        """Fetch available models from the watsonx.ai API.

        Uses centralized model fetching from model_utils.
        """
        return get_watsonx_embedding_models(base_url, default_models=WatsonxEmbeddingsComponent._default_models)

    def update_build_config(self, build_config: dotdict, field_value: Any, field_name: str | None = None):
        """Update model options when URL or API key changes."""
        logger.debug(
            "Updating build config. Field name: %s, Field value: %s",
            field_name,
            field_value,
        )

        if field_name == "url" and field_value:
            try:
                models = self.fetch_models(base_url=build_config.url.value)
                build_config.model_name.options = models
                if build_config.model_name.value:
                    build_config.model_name.value = models[0]
                info_message = f"Updated model options: {len(models)} models found in {build_config.url.value}"
                logger.info(info_message)
            except Exception:  # noqa: BLE001
                logger.exception("Error updating model options.")

        return build_config

    def build_embeddings(self) -> Embeddings:
        watsonx_embeddings_cls, param_names = _load_watsonx_embeddings()
        params = {
            param_names.TRUNCATE_INPUT_TOKENS: self.truncate_input_tokens,
            param_names.RETURN_OPTIONS: {"input_text": self.input_text},
        }

        api_key_value = secret_value_to_str(self.api_key)

        if bool(self.space_id) == bool(self.project_id):
            msg = "Exactly one of Project_ID or Space_ID must be selected"
            raise ValueError(msg)

        # url is tenant-editable and the SDK sends the operator's API key to whatever
        # host it names. The dropdown's canonical watsonx region endpoints are server-chosen;
        # block internal/cloud-metadata destinations for anything else before connecting.
        if self.url not in WatsonxEmbeddingsComponent._urls:
            ensure_credential_endpoint_allowed(
                api_key_value, self.url, sdk_env_fallback=("WATSONX_API_KEY", "WATSONX_APIKEY")
            )
            # The SDK also loads tokens/passwords independently of the supplied API key.
            ensure_credential_endpoint_allowed(
                None,
                self.url,
                sdk_env_fallback=(
                    "WATSONX_TOKEN",
                    "WATSONX_PASSWORD",
                    "USER_ACCESS_TOKEN",
                    "RUNTIME_ENV_ACCESS_TOKEN_FILE",
                ),
            )
            validate_provider_base_url(self.url)

        return watsonx_embeddings_cls(
            apikey=api_key_value,
            url=self.url,
            project_id=self.project_id,
            space_id=self.space_id,
            model_id=self.model_name,
            params=params,
        )
