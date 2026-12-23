import importlib
from typing import Any, Protocol

from lfx.base.memory.model import LCChatMemoryComponent
from lfx.inputs.inputs import (
    DictInput,
    FloatInput,
    HandleInput,
    IntInput,
    MessageTextInput,
    SecretStrInput,
)
from lfx.io import Output
from lfx.log.logger import logger
from lfx.schema.data import Data


class MnemoverseMemory(Protocol):
    def write(self, content: str, **kwargs: Any) -> Any: ...

    def read(self, query: str, **kwargs: Any) -> Any: ...


class MnemoverseMemoryComponent(LCChatMemoryComponent):
    display_name = "Mnemoverse Chat Memory"
    description = "Stores and recalls chat messages using Mnemoverse, a memory that agents share across tools."
    documentation = "https://mnemoverse.com/docs/api/python-sdk"
    name = "mnemoverse_chat_memory"
    icon = "Mnemoverse"
    inputs = [
        SecretStrInput(
            name="mnemoverse_api_key",
            display_name="Mnemoverse API Key",
            info="API key for Mnemoverse. Create one at https://console.mnemoverse.com.",
        ),
        MessageTextInput(
            name="domain",
            display_name="Domain",
            info="Namespace that isolates memories, such as user:<id> or project:<name>. "
            "Leave empty to store in the general domain and search the account's own domains.",
        ),
        MessageTextInput(
            name="ingest_message",
            display_name="Message to Ingest",
            info="The message content to store in Mnemoverse.",
        ),
        HandleInput(
            name="existing_memory",
            display_name="Existing Memory Instance",
            input_types=["MnemoverseMemory"],
            info="Optional existing Mnemoverse client. If not provided, a new client will be created.",
        ),
        MessageTextInput(
            name="search_query",
            display_name="Search Query",
            info="Natural-language query for related memories in Mnemoverse.",
        ),
        DictInput(
            name="metadata",
            display_name="Metadata",
            info="Additional metadata to store with the ingested message.",
            advanced=True,
        ),
        IntInput(
            name="top_k",
            display_name="Search Limit",
            info="Maximum number of memories to return.",
            value=10,
            advanced=True,
        ),
        FloatInput(
            name="min_relevance",
            display_name="Minimum Relevance",
            info="Minimum relevance score from 0 to 1. Raise it for fewer, more precise results.",
            value=0.3,
            advanced=True,
        ),
    ]

    outputs = [
        Output(name="memory", display_name="Mnemoverse Memory", method="ingest_data"),
        Output(name="search_results", display_name="Search Results", method="build_search_results"),
    ]

    def build_mnemoverse(self) -> MnemoverseMemory:
        """Initializes a Mnemoverse client with the provided API key."""
        if not self.mnemoverse_api_key:
            msg = "Mnemoverse API key is required."
            raise ValueError(msg)

        try:
            mnemoverse = importlib.import_module("mnemoverse")
        except ImportError as e:
            msg = "Mnemoverse is not installed. Install it with 'uv pip install \"lfx-bundles[mnemoverse]\"'."
            raise ImportError(msg) from e

        return mnemoverse.MnemoClient(api_key=self.mnemoverse_api_key)

    def _domain_kwargs(self) -> dict[str, Any]:
        return {"domain": self.domain} if self.domain else {}

    @staticmethod
    def _release(client: MnemoverseMemory) -> None:
        """Closes the client's event loop and connection pool after a call.

        Langflow runs synchronous output methods in a worker thread, where the
        synchronous MnemoClient opens an event loop of its own and keeps it, with
        its pooled connection, until close(). Called from inside a running loop
        it uses a daemon thread instead, which also lives until close(). Every
        call is therefore followed by close(), so a long-running server does not
        accumulate open loops, sockets or threads. The client stays usable
        afterwards: the next call opens a fresh loop and connection, so a client
        passed on through the Memory output keeps working.
        """
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001
                logger.debug("Closing the Mnemoverse client failed.", exc_info=True)

    def _pre_run_setup(self) -> None:
        # One build processes every connected output, and Search Results also
        # calls ingest_data(), so the same message is stored once per build.
        self._ingested_key = None

    def _ingest_key(self) -> tuple[str, str, str]:
        return (str(self.ingest_message), str(self.domain or ""), repr(self.metadata or {}))

    def ingest_data(self) -> MnemoverseMemory:
        """Stores a new message in Mnemoverse and returns the client."""
        mnemoverse = self.existing_memory or self.build_mnemoverse()

        if not self.ingest_message:
            logger.warning("Missing 'ingest_message'; nothing to store.")
            return mnemoverse

        if getattr(self, "_ingested_key", None) == self._ingest_key():
            return mnemoverse

        kwargs = self._domain_kwargs()
        if self.metadata:
            kwargs["metadata"] = self.metadata

        logger.info("Storing message in Mnemoverse domain: %s", self.domain or "general")

        try:
            mnemoverse.write(self.ingest_message, **kwargs)
        except Exception:
            logger.exception("Failed to store message in Mnemoverse.")
            raise
        finally:
            self._release(mnemoverse)

        self._ingested_key = self._ingest_key()
        return mnemoverse

    def build_search_results(self) -> Data:
        """Searches Mnemoverse for memories related to the search query and returns the results."""
        mnemoverse = self.ingest_data()

        if not self.search_query:
            logger.warning("Missing 'search_query'; returning no search results.")
            return Data(data={"results": []})

        logger.info("Searching Mnemoverse domain: %s", self.domain or "all of the account's own domains")

        try:
            response = mnemoverse.read(
                self.search_query,
                top_k=self.top_k,
                min_relevance=self.min_relevance,
                **self._domain_kwargs(),
            )
        except Exception:
            logger.exception("Failed to retrieve related memories from Mnemoverse.")
            raise
        finally:
            self._release(mnemoverse)

        results = [
            {
                "id": str(item.atom_id),
                "memory": item.content,
                "relevance": item.relevance,
                "domain": item.domain,
                "metadata": item.metadata,
            }
            for item in response.items
        ]
        logger.info("Related memories retrieved: %s", len(results))
        return Data(data={"results": results})
