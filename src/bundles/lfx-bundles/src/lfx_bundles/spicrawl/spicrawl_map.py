"""List the URLs of a website with Spicrawl."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, IntInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.spicrawl.spicrawl_common import (
    API_KEY_INFO,
    DOCUMENTATION_URL,
    SpicrawlAPIError,
    require_http_url,
    spicrawl_request,
    split_list,
)

DEFAULT_LIMIT = 1000
# Mapping reads the site's sitemaps before it answers, which can take a while.
MAP_TIMEOUT_SECONDS = 120.0


class SpicrawlMapComponent(Component):
    """Return the URLs found on a website, one row per URL."""

    display_name = "Spicrawl Map"
    description = "List the URLs of a website with Spicrawl, without scraping their content."
    documentation = f"{DOCUMENTATION_URL}/api-reference/crawl/map-create"
    icon = "Spicrawl"
    name = "SpicrawlMap"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Spicrawl API Key",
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
        IntInput(
            name="limit",
            display_name="Max URLs",
            info="The most URLs to return, up to 10000.",
            value=DEFAULT_LIMIT,
        ),
        MessageTextInput(
            name="include_paths",
            display_name="Include Paths",
            info=(
                "Optional. Only return URLs whose path matches these patterns, comma-separated, such as /blog/*. "
                "The website URL itself is always returned."
            ),
            advanced=True,
        ),
        MessageTextInput(
            name="exclude_paths",
            display_name="Exclude Paths",
            info="Optional. Never return URLs whose path matches these patterns, comma-separated.",
            advanced=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for Spicrawl to answer.",
            value=MAP_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Table", name="dataframe", method="map_dataframe"),
    ]

    def map_site(self) -> list[Data]:
        """Return one ``Data`` per URL, with the URL as ``text``."""
        try:
            payload: dict[str, object] = {
                "url": require_http_url(self.url),
                "limit": int(self.limit or DEFAULT_LIMIT),
            }
            for field in ("include_paths", "exclude_paths"):
                patterns = split_list(getattr(self, field, None))
                if patterns:
                    payload[field] = patterns
            body = spicrawl_request(
                "POST",
                "/v1/map",
                api_key=self.api_key,
                timeout=float(self.timeout or MAP_TIMEOUT_SECONDS),
                json=payload,
            )
            links = body.get("links")
            if not isinstance(links, list):
                msg = "Spicrawl API returned a map response without a links list."
                raise SpicrawlAPIError(msg)
        except SpicrawlAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return [Data(data={"text": str(exc), "error": str(exc)})]

        data = [
            Data(
                data={
                    "text": str(link["url"]),
                    "url": link["url"],
                    "source": link.get("source"),
                    "lastmod": link.get("lastmod"),
                },
            )
            for link in links
            if isinstance(link, dict) and link.get("url")
        ]
        status = f"Found {len(data)} URLs."
        if body.get("truncated"):
            status += " More URLs matched than Max URLs allows."
        if body.get("complete") is False:
            status += " The list may be incomplete: the site has no sitemap or one could not be read."
        self.status = status
        return data

    def map_dataframe(self) -> DataFrame:
        """Return the website's URLs as a table, one row per URL."""
        return DataFrame(self.map_site())
