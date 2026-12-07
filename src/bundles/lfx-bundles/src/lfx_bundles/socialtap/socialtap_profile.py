"""Get a social media profile with SocialTap."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.socialtap.socialtap_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    SocialTapAPIError,
    error_data,
    platform_path,
    require_text,
    socialtap_request,
)

PROFILE_PLATFORMS = [
    "bluesky",
    "cosmos",
    "facebook",
    "github",
    "instagram",
    "kwai",
    "linkbio",
    "linkedin",
    "linkme",
    "linktree",
    "pinterest",
    "reddit",
    "rumble",
    "snapchat",
    "threads",
    "tiktok",
    "truthsocial",
    "twitch",
    "x",
    "youtube",
]


class SocialTapProfileComponent(Component):
    """Fetch one account's profile through SocialTap."""

    display_name = "SocialTap Profile"
    description = "Get a profile's name, bio, links and follower counts on TikTok, Instagram, YouTube, X and more."
    documentation = DOCUMENTATION_URL
    icon = "SocialTap"
    name = "SocialTapProfile"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="SocialTap API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        DropdownInput(
            name="platform",
            display_name="Platform",
            info="The platform the account is on.",
            options=PROFILE_PLATFORMS,
            value="tiktok",
            tool_mode=True,
        ),
        MessageTextInput(
            name="handle",
            display_name="Handle",
            info="The account's handle, with or without a leading @, or a link to the profile.",
            required=True,
            tool_mode=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for SocialTap to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Profile", name="profile", method="get_profile"),
    ]

    async def get_profile(self) -> Data:
        """Return the profile as one ``Data``."""
        try:
            answer = await socialtap_request(
                platform_path(self.platform, PROFILE_PLATFORMS, "profile"),
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                params={"handle": require_text(self.handle, "Enter a handle or a profile link, such as @nasa.")},
            )
        except SocialTapAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return error_data(exc)

        profile = Data(data=answer["data"])
        self.status = profile
        return profile
