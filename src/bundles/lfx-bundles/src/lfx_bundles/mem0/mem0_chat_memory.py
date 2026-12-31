import importlib
import os
from typing import Any, Protocol

from lfx.base.memory.model import LCChatMemoryComponent
from lfx.inputs.inputs import DictInput, HandleInput, MessageTextInput, NestedDictInput, SecretStrInput
from lfx.io import Output
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.utils.validate_cloud import raise_error_if_astra_cloud_disable_component

# mem0 creates PostHog clients at import time. Keep that third-party telemetry
# disabled by default unless the deployer explicitly opts in.
os.environ.setdefault("MEM0_TELEMETRY", "False")


class Memory(Protocol):
    def add(self, message: str, *, user_id: str, metadata: dict[str, Any]) -> Any: ...

    def search(self, *, query: str, filters: dict[str, str]) -> Any: ...

    def get_all(self, *, filters: dict[str, str]) -> Any: ...


disable_component_in_astra_cloud_msg = (
    "Mem0 chat memory is not supported in Astra cloud environment. Please use local storage mode or mem0 cloud."
)


class Mem0MemoryComponent(LCChatMemoryComponent):
    display_name = "Mem0 Chat Memory"
    description = "Retrieves and stores chat messages using Mem0 memory storage."
    name = "mem0_chat_memory"
    icon: str = "Mem0"
    inputs = [
        NestedDictInput(
            name="mem0_config",
            display_name="Mem0 Configuration",
            info="""Configuration dictionary for initializing Mem0 memory instance.
                    Example:
                    {
                        "graph_store": {
                            "provider": "neo4j",
                            "config": {
                                "url": "neo4j+s://your-neo4j-url",
                                "username": "neo4j",
                                "password": "your-password"
                            }
                        },
                        "version": "v1.1"
                    }""",
            input_types=["Data", "JSON"],
        ),
        MessageTextInput(
            name="ingest_message",
            display_name="Message to Ingest",
            info="The message content to be ingested into Mem0 memory.",
        ),
        HandleInput(
            name="existing_memory",
            display_name="Existing Memory Instance",
            input_types=["Memory"],
            info="Optional existing Mem0 memory instance. If not provided, a new instance will be created.",
        ),
        MessageTextInput(
            name="user_id", display_name="User ID", info="Identifier for the user associated with the messages."
        ),
        MessageTextInput(
            name="search_query", display_name="Search Query", info="Input text for searching related memories in Mem0."
        ),
        SecretStrInput(
            name="mem0_api_key",
            display_name="Mem0 API Key",
            info="API key for Mem0 platform. Leave empty to use the local version.",
        ),
        DictInput(
            name="metadata",
            display_name="Metadata",
            info="Additional metadata to associate with the ingested message.",
            advanced=True,
        ),
        SecretStrInput(
            name="openai_api_key",
            display_name="OpenAI API Key",
            required=False,
            info="API key for OpenAI. Required if using OpenAI Embeddings without a provided configuration.",
        ),
    ]

    outputs = [
        Output(name="memory", display_name="Mem0 Memory", method="ingest_data"),
        Output(
            name="search_results",
            display_name="Search Results",
            method="build_search_results",
        ),
    ]

    @staticmethod
    def _check_openai_destinations(config: dict) -> None:
        """Check each local Mem0 client after applying the component key."""
        from lfx.base.models.model_utils import OPENAI_DEFAULT_BASE_URL
        from lfx.base.models.provider_ssrf import ensure_credential_endpoint_allowed

        for section in ("llm", "embedder"):
            settings = config.get(section) or {}
            provider = settings.get("provider", "openai")
            if provider not in {"openai", "openai_structured"}:
                continue
            options = settings.get("config") or {}
            # Mem0 selects OpenRouter for the OpenAI LLM whenever its key is present.
            if section == "llm" and provider == "openai" and os.getenv("OPENROUTER_API_KEY"):
                ensure_credential_endpoint_allowed(
                    None,
                    options.get("openrouter_base_url"),
                    default_url="https://openrouter.ai/api/v1",
                    sdk_env_fallback="OPENROUTER_API_KEY",
                )
                continue
            # Mem0 falls back to the environment for an empty key as well as a missing one.
            ensure_credential_endpoint_allowed(
                options.get("api_key") or None,
                options.get("openai_base_url"),
                default_url=OPENAI_DEFAULT_BASE_URL,
                sdk_env_fallback="OPENAI_API_KEY",
            )

    def build_mem0(self) -> Memory:
        """Initializes a Mem0 memory instance based on provided configuration and API keys."""
        # Check if we're in Astra cloud environment and raise an error if we are.
        raise_error_if_astra_cloud_disable_component(disable_component_in_astra_cloud_msg)

        # Pass the OpenAI key through mem0's config instead of writing os.environ.
        # os.environ is process-global and persists across requests, so in a shared
        # serving process (e.g. lfx serve) one caller's key would leak into other
        # concurrent requests. mem0's OpenAI llm/embedder read config.api_key before
        # falling back to OPENAI_API_KEY, so config injection keeps it request-scoped.
        config = dict(self.mem0_config) if self.mem0_config else {}
        if self.openai_api_key:
            for section in ("llm", "embedder"):
                sec = dict(config.get(section) or {})
                if sec.get("provider", "openai") != "openai":
                    continue  # the OpenAI key is irrelevant to non-OpenAI providers
                sec["provider"] = "openai"
                sec_config = dict(sec.get("config") or {})
                sec_config.setdefault("api_key", self.openai_api_key)
                sec["config"] = sec_config
                config[section] = sec

        if not self.mem0_api_key:
            self._check_openai_destinations(config)

        try:
            mem0 = importlib.import_module("mem0")
            if not self.mem0_api_key:
                return mem0.Memory.from_config(config_dict=config) if config else mem0.Memory()
            if self.mem0_config:
                return mem0.MemoryClient.from_config(api_key=self.mem0_api_key, config_dict=dict(self.mem0_config))
            return mem0.MemoryClient(api_key=self.mem0_api_key)
        except ImportError as e:
            msg = "Mem0 is not properly installed. Please install it with 'pip install -U mem0ai'."
            raise ImportError(msg) from e

    def ingest_data(self) -> Memory:
        """Ingests a new message into Mem0 memory and returns the updated memory instance."""
        # Check if we're in Astra cloud environment and raise an error if we are.
        raise_error_if_astra_cloud_disable_component(disable_component_in_astra_cloud_msg)
        mem0_memory = self.existing_memory or self.build_mem0()

        if not self.ingest_message or not self.user_id:
            logger.warning("Missing 'ingest_message' or 'user_id'; cannot ingest data.")
            return mem0_memory

        metadata = self.metadata or {}

        logger.info("Ingesting message for user_id: %s", self.user_id)

        try:
            mem0_memory.add(self.ingest_message, user_id=self.user_id, metadata=metadata)
        except Exception:
            logger.exception("Failed to add message to Mem0 memory.")
            raise

        return mem0_memory

    def build_search_results(self) -> Data:
        """Searches the Mem0 memory for related messages based on the search query and returns the results."""
        # Check if we're in Astra cloud environment and raise an error if we are.
        raise_error_if_astra_cloud_disable_component(disable_component_in_astra_cloud_msg)
        mem0_memory = self.ingest_data()
        search_query = self.search_query
        user_id = self.user_id

        logger.info("Search query: %s", search_query)

        try:
            if search_query:
                logger.info("Performing search with query.")
                related_memories = mem0_memory.search(query=search_query, filters={"user_id": user_id})
            else:
                logger.info("Retrieving all memories for user_id: %s", user_id)
                related_memories = mem0_memory.get_all(filters={"user_id": user_id})
        except Exception:
            logger.exception("Failed to retrieve related memories from Mem0.")
            raise

        logger.info("Related memories retrieved: %s", related_memories)
        return related_memories
