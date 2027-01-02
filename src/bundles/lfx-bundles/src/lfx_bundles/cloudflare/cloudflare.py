from lfx.base.models.model import LCModelComponent
from lfx.base.models.provider_ssrf import ensure_credential_endpoint_allowed, validate_provider_base_url
from lfx.field_typing import Embeddings
from lfx.io import BoolInput, DictInput, IntInput, MessageTextInput, Output, SecretStrInput
from lfx.utils.secrets import unwrap_secret_value

from lfx_bundles.cloudflare.cloudflare_common import CompatibleCloudflareEmbeddings

DEFAULT_CLOUDFLARE_ENDPOINT = "https://api.cloudflare.com/client/v4/accounts"


class CloudflareWorkersAIEmbeddingsComponent(LCModelComponent):
    display_name: str = "Cloudflare Workers AI Embeddings"
    description: str = "Generate embeddings using Cloudflare Workers AI models."
    documentation: str = "https://python.langchain.com/docs/integrations/text_embedding/cloudflare_workersai/"
    icon = "Cloudflare"
    name = "CloudflareWorkersAIEmbeddings"

    inputs = [
        MessageTextInput(
            name="account_id",
            display_name="Cloudflare account ID",
            info="Find your account ID https://developers.cloudflare.com/fundamentals/setup/find-account-and-zone-ids/#find-account-id-workers-and-pages",
            required=True,
        ),
        SecretStrInput(
            name="api_token",
            display_name="Cloudflare API token",
            info="Create an API token https://developers.cloudflare.com/fundamentals/api/get-started/create-token/",
            required=True,
        ),
        MessageTextInput(
            name="model_name",
            display_name="Model Name",
            info="List of supported models https://developers.cloudflare.com/workers-ai/models/#text-embeddings",
            required=True,
            value="@cf/baai/bge-base-en-v1.5",
        ),
        BoolInput(
            name="strip_new_lines",
            display_name="Strip New Lines",
            advanced=True,
            value=True,
        ),
        IntInput(
            name="batch_size",
            display_name="Batch Size",
            advanced=True,
            value=50,
        ),
        MessageTextInput(
            name="api_base_url",
            display_name="Cloudflare API base URL",
            advanced=True,
            value=DEFAULT_CLOUDFLARE_ENDPOINT,
        ),
        DictInput(
            name="headers",
            display_name="Headers",
            info="Additional request headers",
            is_list=True,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Embeddings", name="embeddings", method="build_embeddings"),
    ]

    def build_embeddings(self) -> Embeddings:
        ensure_credential_endpoint_allowed(
            self.api_token,
            self.api_base_url,
            default_url=DEFAULT_CLOUDFLARE_ENDPOINT,
            sdk_env_fallback="CF_AI_API_TOKEN",
        )
        validate_provider_base_url(self.api_base_url, default_url=DEFAULT_CLOUDFLARE_ENDPOINT)
        try:
            embeddings = CompatibleCloudflareEmbeddings(
                account_id=self.account_id,
                api_base_url=self.api_base_url,
                api_token=self.api_token,
                batch_size=self.batch_size,
                # A value set on the component directly can be a SecretStr; the client needs the string.
                headers={k: unwrap_secret_value(v) for k, v in (self.headers or {}).items()},
                model_name=self.model_name,
                strip_new_lines=self.strip_new_lines,
                # Existing flows do not opt into the new package's AI_GATEWAY environment default.
                ai_gateway=None,
            )
        except Exception as e:
            msg = f"Could not connect to CloudflareWorkersAIEmbeddings API: {e!s}"
            raise ValueError(msg) from e

        return embeddings
