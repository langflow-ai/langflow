"""Read a public LinkedIn page with Tapline."""

from __future__ import annotations

from urllib.parse import urlparse

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.tapline.tapline_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    TaplineAPIError,
    tapline_request,
)

TEXT_FIELDS = {
    "profile": ("about", "headline"),
    "company": ("description", "slogan"),
    "job": ("description",),
    "post": ("description", "headline"),
}
PAGE_TYPES = list(TEXT_FIELDS)


def linkedin_url(value: object) -> str:
    """Return the URL when it is an http(s) link on linkedin.com, or raise."""
    url = str(value or "").strip()
    msg = f"Enter a LinkedIn URL, such as https://www.linkedin.com/company/langflow; got {url!r}."
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
    except ValueError as exc:
        raise TaplineAPIError(msg) from exc
    if parsed.scheme not in {"http", "https"} or not (host == "linkedin.com" or host.endswith(".linkedin.com")):
        raise TaplineAPIError(msg)
    return url


class TaplineLinkedInComponent(Component):
    """Fetch one public LinkedIn profile, company page, job or post through Tapline."""

    display_name = "Tapline LinkedIn"
    description = "Get a public LinkedIn profile, company page, job posting or post from its URL."
    documentation = DOCUMENTATION_URL
    icon = "Tapline"
    name = "TaplineLinkedIn"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Tapline API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        DropdownInput(
            name="page_type",
            display_name="Page Type",
            info="The kind of LinkedIn page the URL points to.",
            options=PAGE_TYPES,
            value="profile",
            tool_mode=True,
        ),
        MessageTextInput(
            name="url",
            display_name="LinkedIn URL",
            info="The URL of the profile, company page, job or post.",
            required=True,
            tool_mode=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for Tapline to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Page", name="page", method="get_page"),
    ]

    async def get_page(self) -> Data:
        """Return the page as one ``Data``; its main text, such as a profile's About, is the ``text``."""
        try:
            page_type = str(self.page_type or "").strip().lower()
            if page_type not in TEXT_FIELDS:
                msg = f"Choose a page type from: {', '.join(PAGE_TYPES)}; got {page_type!r}."
                raise TaplineAPIError(msg)
            body = await tapline_request(
                f"/v1/linkedin/{page_type}",
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                params={"url": linkedin_url(self.url)},
            )
        except TaplineAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return Data(data={"text": str(exc), "error": str(exc)})

        text = next((str(body[field]) for field in TEXT_FIELDS[page_type] if body.get(field)), "")
        page = Data(data={**body, "text": text})
        self.status = page
        return page
