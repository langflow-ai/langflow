"""Turn a web page into markdown with ReplyNodes."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, IntInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data  # noqa: TC002  # return annotations are read at runtime

from lfx_bundles.replynodes.replynodes_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    ReplyNodesAPIError,
    error_data,
    make_data,
    replynodes_get,
    require_http_url,
    split_list,
)


class ReplyNodesScrapeComponent(Component):
    """Fetch one page through ReplyNodes and return its content as markdown."""

    display_name = "ReplyNodes URL to Markdown"
    description = "Turn a web page into clean markdown with ReplyNodes."
    documentation = DOCUMENTATION_URL
    icon = "ReplyNodes"
    name = "ReplyNodesScrape"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="ReplyNodes API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="url",
            display_name="URL",
            info="The http(s) URL of the page to convert.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="include_selectors",
            display_name="Include Selectors",
            info="Optional. Keep only the parts of the page matching these CSS selectors, comma-separated.",
            advanced=True,
        ),
        MessageTextInput(
            name="exclude_selectors",
            display_name="Exclude Selectors",
            info="Optional. Remove the parts of the page matching these CSS selectors, comma-separated.",
            advanced=True,
        ),
        IntInput(
            name="max_chars",
            display_name="Max Characters",
            info="Optional. Cut the markdown at this many characters. 0 returns the whole page.",
            value=0,
            advanced=True,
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
        Output(display_name="Page", name="page", method="scrape_page"),
    ]

    def scrape_page(self) -> Data:
        """Return the page as one ``Data`` with the markdown as ``text``, plus ``url`` and ``title``."""
        try:
            url = require_http_url(self.url)
            max_chars = int(self.max_chars or 0)
            data = replynodes_get(
                "/v1/webcontext/scrape",
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                params={
                    "url": url,
                    "include_selectors": ",".join(split_list(self.include_selectors)),
                    "exclude_selectors": ",".join(split_list(self.exclude_selectors)),
                    "max_chars": max_chars if max_chars > 0 else None,
                },
            )
        except (ReplyNodesAPIError, ValueError) as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return error_data(str(exc))

        markdown = str(data.get("markdown") or "")
        page = make_data(markdown, {"url": data.get("url") or url, "title": data.get("title")})
        self.status = page
        return page
