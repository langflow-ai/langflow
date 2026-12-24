"""Get a public Instagram or TikTok profile with ScrapingRabbit."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.schema.data import Data

from lfx_bundles.scrapingrabbit.scrapingrabbit_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    ScrapingRabbitAPIError,
    error_data,
    request_object,
    require_text,
)

PLATFORMS = ["instagram", "tiktok"]


class ScrapingRabbitSocialProfileComponent(Component):
    """Return one public profile from Instagram or TikTok."""

    display_name = "ScrapingRabbit Social Profile"
    description = "Get the public bio, links and follower counts of an Instagram or TikTok profile."
    documentation = DOCUMENTATION_URL
    icon = "Rabbit"
    name = "ScrapingRabbitSocialProfile"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="ScrapingRabbit API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        DropdownInput(
            name="platform",
            display_name="Platform",
            info="The platform the account is on.",
            options=PLATFORMS,
            value="instagram",
            tool_mode=True,
        ),
        MessageTextInput(
            name="username",
            display_name="Username",
            info="The username, with or without a leading @, or a profile link.",
            required=True,
            tool_mode=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for ScrapingRabbit to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Profile", name="profile", method="get_profile"),
    ]

    async def get_profile(self) -> Data:
        """Return the profile as one ``Data``; the bio is the ``text``."""
        try:
            platform = str(self.platform or "").strip().lower()
            if platform not in PLATFORMS:
                msg = f"Choose a platform from: {', '.join(PLATFORMS)}."
                raise ScrapingRabbitAPIError(msg)
            username = require_text(self.username, "Username", "nasa")
            data = await request_object(self, f"/{platform}/profile", {"username": username})
        except ScrapingRabbitAPIError as exc:
            return await error_data(self, exc)

        result = Data(data={**data, "text": str(data.get("bio") or "")})
        self.status = result
        return result
