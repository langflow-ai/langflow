"""Crawl a website with ReplyNodes and return each page as markdown."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, IntInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data  # noqa: TC002  # return annotations are read at runtime
from lfx.schema.dataframe import DataFrame

from lfx_bundles.replynodes.replynodes_common import (
    API_KEY_INFO,
    CRAWL_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    ReplyNodesAPIError,
    clamp,
    error_data,
    make_data,
    replynodes_get,
    require_http_url,
)

MAX_PAGES_LIMIT = 50
MAX_DEPTH_LIMIT = 3


class ReplyNodesCrawlComponent(Component):
    """Crawl a website from a start URL, one row per page."""

    display_name = "ReplyNodes Crawl"
    description = "Crawl a website from a start URL with ReplyNodes and get each page as markdown."
    documentation = DOCUMENTATION_URL
    icon = "ReplyNodes"
    name = "ReplyNodesCrawl"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="ReplyNodes API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="url",
            display_name="Start URL",
            info="The http(s) URL to start crawling from.",
            required=True,
            tool_mode=True,
        ),
        IntInput(
            name="max_pages",
            display_name="Max Pages",
            info=f"The most pages to crawl, from 1 to {MAX_PAGES_LIMIT}.",
            value=10,
            advanced=True,
        ),
        IntInput(
            name="max_depth",
            display_name="Max Depth",
            info=f"How many links deep to follow from the start URL, from 1 to {MAX_DEPTH_LIMIT}.",
            value=2,
            advanced=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for ReplyNodes to answer.",
            value=CRAWL_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Table", name="dataframe", method="crawl_dataframe"),
    ]

    def crawl(self) -> list[Data]:
        """Return one ``Data`` per crawled page, with the markdown as ``text``."""
        try:
            data = replynodes_get(
                "/v1/webcontext/crawl",
                api_key=self.api_key,
                timeout=float(self.timeout or CRAWL_TIMEOUT_SECONDS),
                params={
                    "url": require_http_url(self.url),
                    "max_pages": clamp(self.max_pages, 1, MAX_PAGES_LIMIT, 10),
                    "max_depth": clamp(self.max_depth, 1, MAX_DEPTH_LIMIT, 2),
                },
            )
            pages = data.get("pages")
            if not isinstance(pages, list):
                msg = "ReplyNodes API returned a crawl response without a pages list."
                raise ReplyNodesAPIError(msg)
        except ReplyNodesAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return [error_data(str(exc))]

        rows = [
            make_data(
                str(page.get("markdown") or ""),
                {key: page.get(key) for key in ("url", "depth", "title", "markdown")},
            )
            for page in pages
            if isinstance(page, dict)
        ]
        self.status = f"Crawled {len(rows)} pages."
        return rows

    def crawl_dataframe(self) -> DataFrame:
        """Return the crawled pages as a table, one row per page."""
        return DataFrame(self.crawl())
