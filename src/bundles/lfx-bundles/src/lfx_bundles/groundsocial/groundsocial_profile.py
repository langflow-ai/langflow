"""Get a public profile on a social platform with Groundsocial."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote, urlsplit

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.groundsocial.groundsocial_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    GroundsocialAPIError,
    bare_handle,
    groundsocial_request,
)

# Platform -> endpoint path template. Each answer is the platform's own profile shape.
PROFILE_PATHS = {
    "x": "/v1/x/users/{handle}",
    "tiktok": "/v1/tiktok/users/{handle}",
    "instagram": "/v1/instagram/users/{handle}",
    "threads": "/v1/threads/users/{handle}",
    "reddit": "/v1/reddit/users/{handle}",
    "bluesky": "/v1/bluesky/profiles/{handle}",
    "youtube": "/v1/youtube/channels/{handle}",
    "linkedin_company": "/v1/linkedin/companies/{handle}",
}
PROFILE_PLATFORMS = list(PROFILE_PATHS)
# Keys that hold an account's bio, looked up at the top level and one object down.
_BIO_KEYS = ("description", "bio", "biography", "signature", "about", "public_description")


def profile_handle(value: Any) -> str:
    """Return a path-safe handle; a profile URL becomes its last path segment."""
    handle = bare_handle(value)
    if "/" in handle or "?" in handle or "#" in handle:
        # A host without a scheme (x.com/NASA) must be read as a host, not as the first path segment.
        if "://" not in handle and "." in handle.split("/", 1)[0]:
            handle = f"//{handle}"
        segments = [segment for segment in urlsplit(handle).path.split("/") if segment]
        handle = bare_handle(segments[-1] if segments else "")
    return quote(handle, safe="@._-~")


def _bio(body: dict[str, Any]) -> str:
    candidates = [body] + [value for value in body.values() if isinstance(value, dict)]
    for obj in candidates:
        for key in _BIO_KEYS:
            value = obj.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


class GroundsocialProfileComponent(Component):
    """Fetch one public account's profile through Groundsocial."""

    display_name = "Groundsocial Profile"
    description = (
        "Get a public profile's bio, follower counts and verification on X, TikTok, Instagram, Threads, "
        "Reddit, Bluesky, YouTube or a LinkedIn company page."
    )
    documentation = DOCUMENTATION_URL
    icon = "Share2"
    name = "GroundsocialProfile"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Groundsocial API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        DropdownInput(
            name="platform",
            display_name="Platform",
            info="The platform the account is on. A LinkedIn company page costs 5 credits; the others 1.",
            options=PROFILE_PLATFORMS,
            value="x",
            tool_mode=True,
        ),
        MessageTextInput(
            name="handle",
            display_name="Handle",
            info="The handle, username, channel or company page name, or the profile URL.",
            required=True,
            tool_mode=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for Groundsocial to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Profile", name="profile", method="get_profile"),
    ]

    async def get_profile(self) -> Data:
        """Return the profile as one ``Data`` in the platform's own shape; the bio is the ``text``."""
        try:
            platform = str(self.platform or "").strip().lower()
            if platform not in PROFILE_PATHS:
                msg = f"Choose a platform from: {', '.join(PROFILE_PLATFORMS)}; got {platform!r}."
                raise GroundsocialAPIError(msg)
            body = await groundsocial_request(
                PROFILE_PATHS[platform].format(handle=profile_handle(self.handle)),
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
            )
        except GroundsocialAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return Data(text=str(exc), data={"error": str(exc)})
        profile = Data(text=_bio(body), data=body)
        self.status = profile
        return profile
