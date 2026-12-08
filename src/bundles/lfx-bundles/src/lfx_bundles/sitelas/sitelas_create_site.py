"""Create a draft Sitelas website from a template."""

from __future__ import annotations

from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.sitelas.sitelas_common import (
    API_KEY_INFO,
    DOCUMENTATION_URL,
    SitelasAPIError,
    sitelas_request,
)


class SitelasCreateSiteComponent(Component):
    """Create a site from a template; it stays an unpublished draft."""

    display_name = "Sitelas Create Site"
    description = "Create a new draft website on Sitelas from a template."
    documentation = DOCUMENTATION_URL
    icon = "Sitelas"
    name = "SitelasCreateSite"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Sitelas API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="template_slug",
            display_name="Template",
            info="Template slug from Sitelas List Templates.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="site_name",
            display_name="Site Name",
            info="The business or site name, up to 60 characters.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="subdomain",
            display_name="Subdomain",
            info="Optional address: 3-32 of a-z, 0-9 and '-' (name.sitelas.com).",
            tool_mode=True,
        ),
    ]

    outputs = [
        Output(
            display_name="Site",
            name="site",
            method="sitelas_create_site",
            info=(
                "Create a new website on Sitelas from a template, as a draft (not published). Returns the site id "
                "and its preview URL. To fill it with the business's own words, photos and pages, follow up with "
                "sitelas_ask_assistant."
            ),
        ),
    ]

    async def sitelas_create_site(self) -> Data:
        """POST the new site and return it; its preview URL is the ``text``."""
        try:
            template = str(self.template_slug or "").strip()
            site_name = str(self.site_name or "").strip()
            if not template or not site_name:
                msg = "Enter a template slug and a site name."
                raise SitelasAPIError(msg, code="invalid_input")
            body: dict[str, Any] = {"template": template, "name": site_name}
            subdomain = str(self.subdomain or "").strip()
            if subdomain:
                body["subdomain"] = subdomain
            site = await sitelas_request("POST", "/sites", api_key=self.api_key, json=body)
        except SitelasAPIError as exc:
            await logger.aerror(exc.message)
            self.status = exc.message
            return Data(data={"text": exc.message, **exc.as_dict()})
        site = site if isinstance(site, dict) else {"result": site}
        result = Data(data={**site, "text": str(site.get("preview_url") or "")})
        self.status = result
        return result
