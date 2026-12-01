from lfx.base.models.model import LCModelComponent
from lfx.field_typing import Embeddings
from lfx.io import BoolInput, FileInput, FloatInput, IntInput, MessageTextInput, Output

_NOT_USED = "Not used: Vertex AI embeddings do not take this setting. Kept so saved flows still load."
_DEFAULT_MODEL = "gemini-embedding-001"
# Google retired every textembedding-gecko version, including @001, @003 and the multilingual ones.
_RETIRED_MODEL_PREFIX = "textembedding-gecko"


class VertexAIEmbeddingsComponent(LCModelComponent):
    display_name = "Vertex AI Embeddings"
    description = "Generate embeddings using Google Cloud Vertex AI models."
    icon = "VertexAI"
    name = "VertexAIEmbeddings"

    inputs = [
        FileInput(
            name="credentials",
            display_name="Credentials",
            info="JSON credentials file. Leave empty to fallback to environment variables",
            value="",
            file_types=["json"],
            required=True,
        ),
        MessageTextInput(name="location", display_name="Location", value="us-central1", advanced=True),
        MessageTextInput(name="project", display_name="Project", info="The project ID.", advanced=True),
        IntInput(name="max_output_tokens", display_name="Max Output Tokens", info=_NOT_USED, advanced=True),
        IntInput(name="max_retries", display_name="Max Retries", value=1, advanced=True),
        MessageTextInput(name="model_name", display_name="Model Name", value=_DEFAULT_MODEL, required=True),
        IntInput(name="n", display_name="N", value=1, info=_NOT_USED, advanced=True),
        IntInput(
            name="request_parallelism", value=5, display_name="Request Parallelism", info=_NOT_USED, advanced=True
        ),
        MessageTextInput(name="stop_sequences", display_name="Stop", info=_NOT_USED, advanced=True, is_list=True),
        BoolInput(name="streaming", display_name="Streaming", value=False, info=_NOT_USED, advanced=True),
        FloatInput(name="temperature", value=0.0, display_name="Temperature", info=_NOT_USED, advanced=True),
        IntInput(name="top_k", display_name="Top K", info=_NOT_USED, advanced=True),
        FloatInput(name="top_p", display_name="Top P", value=0.95, info=_NOT_USED, advanced=True),
    ]

    outputs = [
        Output(display_name="Embeddings", name="embeddings", method="build_embeddings"),
    ]

    def build_embeddings(self) -> Embeddings:
        if str(self.model_name or "").strip().startswith(_RETIRED_MODEL_PREFIX):
            # Not remapped: a different model's vectors would not match an index built with the retired one.
            msg = (
                f"Vertex AI model '{self.model_name}' is retired. Set Model Name to '{_DEFAULT_MODEL}' "
                "or another current embedding model, then re-embed existing vector stores built with it."
            )
            raise ValueError(msg)
        try:
            from langchain_google_vertexai import VertexAIEmbeddings
        except ImportError as e:
            msg = "Please install the langchain-google-vertexai package to use the VertexAIEmbeddings component."
            raise ImportError(msg) from e

        from google.oauth2 import service_account

        if self.credentials:
            gcloud_credentials = service_account.Credentials.from_service_account_file(self.credentials)
        else:
            # will fallback to environment variable or inferred from gcloud CLI
            gcloud_credentials = None
        return VertexAIEmbeddings(
            credentials=gcloud_credentials,
            location=self.location,
            max_retries=self.max_retries,
            model_name=self.model_name,
            project=self.project,
        )
