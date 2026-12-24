"""Search Google or Bing with Bright Data."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, IntInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.brightdata.brightdata_common import (
    API_KEY_INFO,
    COUNTRY_INFO,
    DEFAULT_SERP_ZONE,
    DOCUMENTATION_URL,
    ZONE_INFO,
    BrightDataAPIError,
    country_code,
    text_value,
    zone_request,
)

AUTOMATIC = "Automatic"
GOOGLE = "Google"
BING = "Bing"
MAX_RESULTS_LIMIT = 10

_GOOGLE_TIMEOUT_SECONDS = 40.0
_BING_TIMEOUT_SECONDS = 90.0
# Google hides many result addresses behind redirects. Bright Data resolves this
# many of them to direct links; the response time climbs steeply with the number.
_RESOLVED_GOOGLE_LINKS = 4
_GOOGLE_REDIRECT = re.compile(r"^https?://(www\.)?google\.[a-z.]+/(goto|url)\?", re.IGNORECASE)


def is_google_redirect(url: str) -> bool:
    """Whether the URL is a Google redirect, which opens in a browser but cannot be read as a page."""
    return bool(_GOOGLE_REDIRECT.match(url))


def _without_click_tracking(url: str) -> str:
    """Drop the ``srsltid`` parameter Google adds to some result links."""
    if "srsltid=" not in url:
        return url
    parts = urlsplit(url)
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key != "srsltid"]
    return urlunsplit(parts._replace(query=urlencode(query)))


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").removeprefix("www.")
    except ValueError:
        return ""


def _source(entry: dict[str, Any], link: str, *, is_direct_url: bool) -> str:
    """Name the site a result comes from, also when Google hides its address."""
    if is_direct_url:
        return _host(link)
    shown = text_value(entry.get("display_link")).split(" ")[0]
    return (_host(shown) if shown.startswith("http") else "") or text_value(entry.get("source"))


class BrightDataSearchComponent(Component):
    """Run a live Google or Bing search and return the organic results."""

    display_name = "Bright Data Search"
    description = "Search Google or Bing with Bright Data and get the live results."
    documentation = f"{DOCUMENTATION_URL}/products/serp-api/introduction"
    icon = "Brightdata"
    name = "BrightDataSearch"

    inputs = [
        SecretStrInput(name="api_key", display_name="Bright Data API Key", info=API_KEY_INFO, required=True),
        MessageTextInput(
            name="query",
            display_name="Search Query",
            info='The query to search for. Operators such as site:example.com and "exact phrase" work.',
            required=True,
            tool_mode=True,
        ),
        DropdownInput(
            name="engine",
            display_name="Search Engine",
            info="Automatic uses Google, and Bing if Google does not answer.",
            options=[AUTOMATIC, GOOGLE, BING],
            value=AUTOMATIC,
            advanced=True,
        ),
        IntInput(
            name="max_results",
            display_name="Max Results",
            info=f"The most results to return, from 1 to {MAX_RESULTS_LIMIT}.",
            value=MAX_RESULTS_LIMIT,
            advanced=True,
        ),
        MessageTextInput(name="country", display_name="Country", info=COUNTRY_INFO, advanced=True),
        MessageTextInput(
            name="zone",
            display_name="Zone",
            info=ZONE_INFO.format(zone=DEFAULT_SERP_ZONE),
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Results", name="results", method="search_web"),
    ]

    def _search_on(self, engine: str, query: str, country: str) -> list[dict[str, Any]]:
        """Search one engine and return its organic results."""
        params = {"q": query}
        if engine == GOOGLE:
            params["brd_json"] = "1"
            if country:
                params["gl"] = country
            payload: dict[str, Any] = {
                "url": f"https://www.google.com/search?{urlencode(params)}",
                "headers": {"x-unblock-resolve-links": str(_RESOLVED_GOOGLE_LINKS)},
            }
        else:
            payload = {"url": f"https://www.bing.com/search?{urlencode(params)}", "data_format": "parsed_bing"}
            if country:
                payload["country"] = country
        response = zone_request(
            api_key=self.api_key,
            zone=self.zone,
            default_zone=DEFAULT_SERP_ZONE,
            serp=True,
            timeout=_GOOGLE_TIMEOUT_SECONDS if engine == GOOGLE else _BING_TIMEOUT_SECONDS,
            json=payload,
        )
        # A blocked search answers 200 with an empty or plain-text body and the reason in a header.
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            reason = response.headers.get("x-brd-error") or "no results were returned"
            msg = f"{engine} search failed: {reason.rstrip('.')}."
            raise BrightDataAPIError(msg)
        organic = body.get("organic")
        return [entry for entry in organic if isinstance(entry, dict)] if isinstance(organic, list) else []

    def search_web(self) -> list[Data]:
        """Return one ``Data`` per result, with the result description as its text.

        This is not a ``DataFrame``: pandas shortens a wide table when it is turned
        into text, so an agent would not see the URLs.
        """
        query = str(self.query or "").strip()
        if not query:
            error = "Enter a search query."
            self.status = error
            return [Data(data={"error": error}, text_key="error")]

        engine = self.engine if self.engine in {GOOGLE, BING} else GOOGLE
        try:
            country = country_code(self.country)
            try:
                entries = self._search_on(engine, query, country)
            except BrightDataAPIError as google_error:
                if self.engine in {GOOGLE, BING} or google_error.is_account_error:
                    raise
                engine = BING
                try:
                    entries = self._search_on(engine, query, country)
                except BrightDataAPIError as bing_error:
                    msg = f"Neither search engine answered. {google_error} {bing_error}"
                    raise BrightDataAPIError(msg, bing_error.status_code) from bing_error
        except BrightDataAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return [Data(data={"error": str(exc)}, text_key="error")]

        limit = min(max(int(self.max_results or 1), 1), MAX_RESULTS_LIMIT)
        data = []
        for entry in entries[:limit]:
            link = text_value(entry.get("link"))
            is_direct_url = not is_google_redirect(link)
            title = text_value(entry.get("title"))
            description = text_value(entry.get("description"))
            data.append(
                Data(
                    data={
                        "title": title,
                        "url": _without_click_tracking(link) if is_direct_url else link,
                        "description": description,
                        "source": _source(entry, link, is_direct_url=is_direct_url),
                        "is_direct_url": is_direct_url,
                        "engine": engine,
                    },
                    text_key="description",
                )
            )
        self.status = data
        return data
