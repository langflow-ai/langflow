"""Fetch web pages with TinyFish and return their content as clean text."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.tinyfish.tinyfish_common import (
    API_KEY_INFO,
    DOCUMENTATION_URL,
    FETCH_URL,
    TinyFishAPIError,
    tinyfish_request,
)

# The Fetch API accepts at most 10 URLs per request.
MAX_URLS = 10
# Above the API's 120-second ceiling, so one slow URL does not lose the other pages.
FETCH_TIMEOUT_SECONDS = 150.0
FORMATS = ["markdown", "html", "json"]
_URL_SEPARATOR = re.compile(r"\s*\n\s*|,\s*(?=https?://)", re.IGNORECASE)


def _is_http_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
    except ValueError:  # e.g. an unmatched bracket in the host
        return False
    return parsed.scheme in {"http", "https"} and bool(parsed.hostname)


class TinyFishFetchComponent(Component):
    """Fetch up to 10 pages through TinyFish.

    TinyFish reads each page on its own servers, so this component only sends
    the URLs to ``api.fetch.tinyfish.ai`` and never opens a connection to the pages.
    """

    display_name = "TinyFish Fetch"
    description = "Fetch web pages with TinyFish and return their main content as markdown, HTML or JSON."
    documentation = DOCUMENTATION_URL
    icon = "TinyFish"
    name = "TinyFishFetch"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="TinyFish API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="urls",
            display_name="URLs",
            info=f"One to {MAX_URLS} http(s) URLs, one per line (or separated by commas).",
            required=True,
            tool_mode=True,
        ),
        DropdownInput(
            name="output_format",
            display_name="Format",
            info="The format of the page content.",
            options=FORMATS,
            value="markdown",
            advanced=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for TinyFish to answer.",
            value=FETCH_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Pages", name="pages", method="fetch_dataframe"),
    ]

    def _urls(self) -> list[str]:
        # Split on a comma only before a new scheme; URLs may contain commas.
        parts = _URL_SEPARATOR.split(str(self.urls or ""))
        return list(dict.fromkeys(part.strip() for part in parts if part.strip()))

    def fetch(self) -> list[Data]:
        """Return one ``Data`` per URL: the page text, or an ``error`` for a URL that could not be read."""
        urls = self._urls()
        try:
            if not urls:
                msg = "Enter at least one http(s) URL, such as https://example.com."
                raise TinyFishAPIError(msg)
            if len(urls) > MAX_URLS:
                msg = f"TinyFish Fetch reads at most {MAX_URLS} URLs per request; got {len(urls)}."
                raise TinyFishAPIError(msg)
            invalid = [url for url in urls if not _is_http_url(url)]
            if invalid:
                msg = f"Enter absolute http(s) URLs, such as https://example.com; got {invalid[0]!r}."
                raise TinyFishAPIError(msg)
            body = tinyfish_request(
                "POST",
                FETCH_URL,
                api_key=self.api_key,
                timeout=float(self.timeout or FETCH_TIMEOUT_SECONDS),
                json={"urls": urls, "format": self.output_format or "markdown"},
            )
            results = body.get("results")
            errors = body.get("errors") or []
            if not isinstance(results, list) or not isinstance(errors, list):
                msg = "TinyFish API returned a fetch response without a results list."
                raise TinyFishAPIError(msg)
        except TinyFishAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return [Data(text=str(exc), data={"error": str(exc)})]

        pages = [Data(text=str(item.get("text") or ""), data=item) for item in results if isinstance(item, dict)]
        # A URL TinyFish could not read is listed in ``errors``; the request still succeeds.
        failed = [
            Data(text=str(item.get("error") or ""), data={"url": item.get("url"), "error": item.get("error")})
            for item in errors
            if isinstance(item, dict)
        ]
        data = pages + failed
        self.status = data
        return data

    def fetch_dataframe(self) -> DataFrame:
        return DataFrame(self.fetch())
