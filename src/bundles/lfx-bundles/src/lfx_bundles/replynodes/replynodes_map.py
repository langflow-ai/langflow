"""List the URLs of a website with ReplyNodes."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data  # noqa: TC002  # return annotations are read at runtime
from lfx.schema.dataframe import DataFrame

from lfx_bundles.replynodes.replynodes_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    ReplyNodesAPIError,
    error_data,
    make_data,
    replynodes_get,
    require_http_url,
)


class ReplyNodesMapComponent(Component):
    """Return the URLs found on a website, one row per URL."""

    display_name = "ReplyNodes Map"
    description = "List the page URLs of a website with ReplyNodes."
    documentation = DOCUMENTATION_URL
    icon = "ReplyNodes"
    name = "ReplyNodesMap"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="ReplyNodes API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="url",
            display_name="Website URL",
            info="The http(s) URL of the website to map.",
            required=True,
            tool_mode=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for ReplyNodes to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Table", name="dataframe", method="map_dataframe"),
    ]

    def map_site(self) -> list[Data]:
        """Return one ``Data`` per URL, with the URL as ``text``."""
        try:
            data = replynodes_get(
                "/v1/webcontext/map",
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                params={"url": require_http_url(self.url)},
            )
            urls = data.get("urls")
            if not isinstance(urls, list):
                msg = "ReplyNodes API returned a map response without a urls list."
                raise ReplyNodesAPIError(msg)
        except ReplyNodesAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return [error_data(str(exc))]

        rows = [make_data(str(url), {"url": str(url)}) for url in urls if url]
        self.status = f"Found {len(rows)} URLs."
        return rows

    def map_dataframe(self) -> DataFrame:
        """Return the website's URLs as a table, one row per URL."""
        return DataFrame(self.map_site())
