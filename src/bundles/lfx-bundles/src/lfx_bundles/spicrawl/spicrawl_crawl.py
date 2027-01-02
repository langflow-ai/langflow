"""Crawl a website with Spicrawl and return each page as markdown."""

from __future__ import annotations

import time

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, IntInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.spicrawl.spicrawl_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    SpicrawlAPIError,
    require_http_url,
    spicrawl_request,
    split_list,
)

DEFAULT_MAX_PAGES = 10
DEFAULT_MAX_DEPTH = 3
DEFAULT_WAIT_SECONDS = 300.0
POLL_INTERVAL_SECONDS = 3.0
PAGES_PER_REQUEST = 50
# Guards against a cursor that never ends; 10000 pages is the largest crawl.
_MAX_PAGE_REQUESTS = 200


class SpicrawlCrawlComponent(Component):
    """Crawl a website from a start URL and return one row per page."""

    display_name = "Spicrawl Crawl"
    description = "Crawl a website with Spicrawl and return each page's content as markdown."
    documentation = f"{DOCUMENTATION_URL}/guides/crawl"
    icon = "Spicrawl"
    name = "SpicrawlCrawl"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Spicrawl API Key",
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
            info="The most pages to crawl. Your plan sets the upper bound.",
            value=DEFAULT_MAX_PAGES,
        ),
        IntInput(
            name="max_depth",
            display_name="Max Depth",
            info="How many links deep to follow from the start URL, from 0 to 10.",
            value=DEFAULT_MAX_DEPTH,
            advanced=True,
        ),
        MessageTextInput(
            name="include_paths",
            display_name="Include Paths",
            info=(
                "Optional. Only crawl URLs whose path matches these patterns, comma-separated, such as /blog/*. "
                "The start URL is always crawled."
            ),
            advanced=True,
        ),
        MessageTextInput(
            name="exclude_paths",
            display_name="Exclude Paths",
            info="Optional. Never crawl URLs whose path matches these patterns, comma-separated.",
            advanced=True,
        ),
        IntInput(
            name="max_credits",
            display_name="Max Credits",
            info="Optional. Stop the crawl before it spends more than this. 0 means no cap.",
            value=0,
            advanced=True,
        ),
        FloatInput(
            name="wait_seconds",
            display_name="Max Wait (seconds)",
            info=(
                "How long to wait for the crawl to finish. A crawl still running then is cancelled, "
                "and the pages done by then are returned."
            ),
            value=DEFAULT_WAIT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Table", name="dataframe", method="crawl_dataframe"),
    ]

    def _request(self, method: str, path: str, *, timeout: float = DEFAULT_TIMEOUT_SECONDS, **kwargs) -> dict:
        """Call the Spicrawl API with this component's key."""
        return spicrawl_request(method, path, api_key=self.api_key, timeout=timeout, **kwargs)

    def _payload(self) -> dict[str, object]:
        max_depth = DEFAULT_MAX_DEPTH if self.max_depth is None else int(self.max_depth)
        payload: dict[str, object] = {
            "url": require_http_url(self.url),
            "limit": int(self.max_pages or DEFAULT_MAX_PAGES),
            "max_depth": max_depth,
        }
        for field in ("include_paths", "exclude_paths"):
            patterns = split_list(getattr(self, field, None))
            if patterns:
                payload[field] = patterns
        if int(self.max_credits or 0) > 0:
            payload["max_credits"] = int(self.max_credits)
        return payload

    def _cancel(self, crawl_id: str) -> dict | None:
        """Stop a running crawl so it spends no more credits; ``None`` when that fails."""
        try:
            return self._request("POST", f"/v1/crawl/{crawl_id}/cancel")
        except SpicrawlAPIError as exc:
            logger.warning(f"Could not cancel Spicrawl crawl {crawl_id}: {exc}")
            return None

    def _wait(self, crawl_id: str) -> dict:
        """Poll until the crawl ends or Max Wait passes, and return the last crawl object."""
        deadline = time.monotonic() + float(self.wait_seconds or DEFAULT_WAIT_SECONDS)
        crawl: dict = {"status": "running"}
        while crawl.get("status") == "running":
            time.sleep(min(POLL_INTERVAL_SECONDS, max(deadline - time.monotonic(), 0)))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                # A slow answer must not hold up the cancel past Max Wait.
                crawl = self._request("GET", f"/v1/crawl/{crawl_id}", timeout=min(DEFAULT_TIMEOUT_SECONDS, remaining))
            except SpicrawlAPIError as exc:
                if not exc.retryable:
                    self._cancel(crawl_id)
                    raise
        if crawl.get("status") == "running":
            cancelled = self._cancel(crawl_id)
            if cancelled:
                return cancelled
            try:
                # A crawl that ended just now refuses the cancel (409), so read it again.
                crawl = self._request("GET", f"/v1/crawl/{crawl_id}")
            except SpicrawlAPIError as exc:
                # Keep the last known state, so the pages done by now are still returned.
                logger.warning(f"Could not read Spicrawl crawl {crawl_id}: {exc}")
        return crawl

    def _done_pages(self, crawl_id: str) -> list[dict]:
        pages: list[dict] = []
        params: dict[str, object] = {"status": "done", "limit": PAGES_PER_REQUEST}
        for _ in range(_MAX_PAGE_REQUESTS):
            body = self._request("GET", f"/v1/crawl/{crawl_id}/pages", params=params)
            batch = body.get("data")
            if not isinstance(batch, list):
                msg = "Spicrawl API returned a pages response without a data list."
                raise SpicrawlAPIError(msg)
            pages.extend(page for page in batch if isinstance(page, dict))
            cursor = body.get("next_cursor")
            if not cursor:
                break
            params["cursor"] = cursor
        return pages

    def crawl(self) -> list[Data]:
        """Start a crawl, wait for it, and return one ``Data`` per page with the markdown as ``text``."""
        crawl_id = None
        try:
            crawl_id = self._request("POST", "/v1/crawl", json=self._payload()).get("id")
            if not crawl_id:
                msg = "Spicrawl API returned a crawl response without an id."
                raise SpicrawlAPIError(msg)
            crawl = self._wait(crawl_id)
            # A page the site answered with 4xx or 5xx is an error page, not content.
            pages = [page for page in self._done_pages(crawl_id) if (page.get("target_status") or 0) < 400]  # noqa: PLR2004
            state = crawl.get("status")
            reason = crawl.get("error")
            if not pages:
                msg = f"The crawl returned no pages (status: {state})."
                if reason:
                    msg = f"{msg} {reason}"
                raise SpicrawlAPIError(msg)
        except SpicrawlAPIError as exc:
            message = f"{exc} (crawl {crawl_id})" if crawl_id else str(exc)
            logger.error(message)
            self.status = message
            return [Data(data={"text": message, "error": message})]

        data = [
            Data(
                data={
                    "text": str(page.get("content") or ""),
                    "url": page.get("url"),
                    "title": (page.get("metadata") or {}).get("title"),
                    "markdown": page.get("content") or "",
                    "status_code": page.get("target_status"),
                    "depth": page.get("depth"),
                    "crawl_id": crawl_id,
                },
            )
            for page in pages
        ]
        status = f"Crawl {state}: {len(data)} pages."
        if state == "running":
            status += f" Crawl {crawl_id} could not be cancelled and may still be running."
        if reason:
            status += f" {reason}"
        self.status = status
        return data

    def crawl_dataframe(self) -> DataFrame:
        """Return the crawled pages as a table, one row per page."""
        return DataFrame(self.crawl())
