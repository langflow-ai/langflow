"""Get a company's brand profile with ReplyNodes."""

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
    require_http_url,
)


class ReplyNodesBrandComponent(Component):
    """Return the brand profile of a website."""

    display_name = "ReplyNodes Brand"
    description = "Get a company's brand profile from its domain or URL with ReplyNodes."
    documentation = DOCUMENTATION_URL
    icon = "ReplyNodes"
    name = "ReplyNodesBrand"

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
            info="The bare domain of the brand, such as stripe.com. Enter a domain or a URL.",
            tool_mode=True,
        ),
        MessageTextInput(
            name="url",
            display_name="URL",
            info="The http(s) URL of the brand's website. Used when Domain is empty.",
            advanced=True,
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
        Output(display_name="Brand", name="brand", method="get_brand"),
    ]

    def get_brand(self) -> Data:
        """Return the brand profile as one ``Data``."""
        try:
            params: dict[str, str] = {}
            if str(self.domain or "").strip():
                params["domain"] = bare_domain(self.domain)
            elif str(self.url or "").strip():
                params["url"] = require_http_url(self.url)
            else:
                msg = "Enter a domain, such as stripe.com, or a URL."
                raise ReplyNodesAPIError(msg)
            data = replynodes_get(
                "/v1/brand/retrieve",
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                params=params,
            )
        except ReplyNodesAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return error_data(str(exc))

        nested = data.get("brand")
        brand = nested if isinstance(nested, dict) else data
        profile = make_data(str(brand.get("description") or brand.get("name") or ""), data)
        self.status = profile
        return profile
