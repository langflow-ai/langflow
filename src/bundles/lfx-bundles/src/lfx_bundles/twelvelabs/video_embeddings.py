import time
from typing import Any, cast

from lfx.base.embeddings.model import LCEmbeddingsModel
from lfx.field_typing import Embeddings
from lfx.io import DropdownInput, IntInput, SecretStrInput
from lfx.utils.file_path_security import component_file_access_scopes
from twelvelabs import TwelveLabs

from lfx_bundles.twelvelabs.file_access import resolve_video_file


class TwelveLabsVideoEmbeddings(Embeddings):
    def __init__(
        self,
        api_key: str,
        model_name: str = "Marengo-retrieval-2.7",
        *,
        scope_ids: tuple[str, ...] = (),
        request_timeout: int | None = None,
    ) -> None:
        self.client = TwelveLabs(api_key=api_key)
        self.model_name = model_name
        self.scope_ids = scope_ids
        # The SDK takes a timeout per request and has a default of its own.
        self.request_options: dict[str, Any] = {"timeout": request_timeout} if request_timeout else {}

    def _wait_for_task_completion(self, task_id: str, max_retries: int = 240, sleep_time: int = 5) -> Any:
        """Wait for task completion with timeout.

        Polls the task status until completion or timeout.
        """
        for _ in range(max_retries):
            result = self.client.embed.task.retrieve(id=task_id, **self.request_options)
            if result.status == "ready":
                return result
            if result.status in {"failed", "error"}:
                reason = getattr(result.video_embedding, "error_message", None) or "Unknown error"
                error_msg = f"Video embedding task {task_id} failed: {reason}"
                raise RuntimeError(error_msg)
            time.sleep(sleep_time)

        timeout_msg = f"Video embedding task {task_id} did not finish within {max_retries * sleep_time} seconds"
        raise TimeoutError(timeout_msg)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        embeddings: list[list[float]] = []
        for text in texts:
            video_path = text.page_content if hasattr(text, "page_content") else str(text)
            result = self.embed_video(video_path)

            # First try to use video embedding, then fall back to clip embedding if available
            if result["video_embedding"]:
                embeddings.append(cast("list[float]", result["video_embedding"]))
            elif result["clip_embeddings"] and len(result["clip_embeddings"]) > 0:
                embeddings.append(cast("list[float]", result["clip_embeddings"][0]))
            else:
                # If neither is available, raise an error
                error_msg = "No embeddings were generated for the video"
                raise ValueError(error_msg)

        return embeddings

    def embed_query(self, text: str) -> list[float]:
        video_path = text.page_content if hasattr(text, "page_content") else str(text)
        result = self.embed_video(video_path)

        # First try to use video embedding, then fall back to clip embedding if available
        if result["video_embedding"]:
            return cast("list[float]", result["video_embedding"])
        if result["clip_embeddings"] and len(result["clip_embeddings"]) > 0:
            return cast("list[float]", result["clip_embeddings"][0])
        # If neither is available, raise an error
        error_msg = "No embeddings were generated for the video"
        raise ValueError(error_msg)

    def embed_video(self, video_path: str) -> dict[str, list[float] | list[list[float]]]:
        file_path = resolve_video_file(video_path, scope_ids=self.scope_ids)
        with file_path.open("rb") as video_file:
            task = self.client.embed.task.create(
                model_name=self.model_name,
                video_file=video_file,
                video_embedding_scopes=["video", "clip"],
                **self.request_options,
            )

        result = self._wait_for_task_completion(task.id)

        clip_embeddings: list[list[float]] = []
        video_embedding: dict[str, list[float] | list[list[float]]] = {
            "video_embedding": [],  # Initialize as empty list instead of None
            "clip_embeddings": clip_embeddings,
        }

        if hasattr(result.video_embedding, "segments") and result.video_embedding.segments:
            for seg in result.video_embedding.segments:
                # Check for embeddings_float attribute (this is the correct attribute name)
                if hasattr(seg, "embeddings_float") and seg.embedding_scope == "video":
                    # Convert to list of floats
                    video_embedding["video_embedding"] = [float(x) for x in seg.embeddings_float]
                elif hasattr(seg, "embeddings_float") and seg.embedding_scope == "clip":
                    clip_embeddings.append([float(x) for x in seg.embeddings_float])

        return video_embedding


class TwelveLabsVideoEmbeddingsComponent(LCEmbeddingsModel):
    display_name = "TwelveLabs Video Embeddings"
    description = "Generate embeddings from videos using TwelveLabs video embedding models."
    name = "TwelveLabsVideoEmbeddings"
    icon = "TwelveLabs"
    documentation = "https://github.com/twelvelabs-io/twelvelabs-developer-experience/blob/main/integrations/Langflow/TWELVE_LABS_COMPONENTS_README.md"
    inputs = [
        SecretStrInput(name="api_key", display_name="TwelveLabs API Key", required=True),
        DropdownInput(
            name="model_name",
            display_name="Model",
            advanced=False,
            options=["Marengo-retrieval-2.7"],
            value="Marengo-retrieval-2.7",
        ),
        IntInput(name="request_timeout", display_name="Request Timeout", advanced=True),
    ]

    def build_embeddings(self) -> Embeddings:
        return TwelveLabsVideoEmbeddings(
            api_key=self.api_key,
            model_name=self.model_name,
            scope_ids=component_file_access_scopes(self),
            request_timeout=self.request_timeout,
        )
