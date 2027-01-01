"""Get a company's logo kit with ReplyNodes."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data  # noqa: TC002  # return annotations are read at runtime

from lfx_bundles.replynodes.replynodes_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    ReplyNodesAPIError,
    bare_domain,
    error_data,
    make_data,
    replynodes_get,
)


class ReplyNodesLogoComponent(Component):
    """Return the logo kit of a website's brand."""

    display_name = "ReplyNodes Logo"
    description = "Get a company's logos, favicon and social image from its domain with ReplyNodes."
    documentation = DOCUMENTATION_URL
    icon = "ReplyNodes"
    name = "ReplyNodesLogo"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="ReplyNodes API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="domain",
            display_name="Domain",
            info="The bare domain of the brand, such as stripe.com. A URL is reduced to its domain.",
            required=True,
            tool_mode=True,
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
        Output(display_name="Logo Kit", name="logo", method="get_logo"),
    ]

    def get_logo(self) -> Data:
        """Return the logo kit as one ``Data``."""
        try:
            data = replynodes_get(
                "/v1/brand/logo",
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                params={"domain": bare_domain(self.domain)},
            )
        except ReplyNodesAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return error_data(str(exc))

        nested = data.get("brand")
        brand = nested if isinstance(nested, dict) else {}
        kit = make_data(str(brand.get("name") or bare_domain(self.domain)), data)
        self.status = kit
        return kit
