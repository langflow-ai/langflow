"""List the websites on a Sitelas account."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.sitelas.sitelas_common import (
    API_KEY_INFO,
    DOCUMENTATION_URL,
    SitelasAPIError,
    as_rows,
    sitelas_request,
)


class SitelasListSitesComponent(Component):
    """List the account's sites as one row per site."""

    display_name = "Sitelas List Sites"
    description = "List the websites on your Sitelas account, with their ids and preview or live URLs."
    documentation = DOCUMENTATION_URL
    icon = "Sitelas"
    name = "SitelasListSites"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Sitelas API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="search",
            display_name="Search",
            info="Optional: only sites whose subdomain contains this text. Leave empty to list every site.",
            tool_mode=True,
        ),
    ]

    outputs = [
        Output(
            display_name="Sites",
            name="sites",
            method="sitelas_list_sites",
            info=(
                "List the websites on the Sitelas account: id, subdomain, whether it is published, its preview "
                "or live URL and plan. Call this first to find the site_id the other Sitelas tools need."
            ),
        ),
    ]

    async def sitelas_list_sites(self) -> DataFrame:
        """Return one row per site, newest first."""
        try:
            sites = as_rows(await sitelas_request("GET", "/sites", api_key=self.api_key))
        except SitelasAPIError as exc:
            await logger.aerror(exc.message)
            self.status = exc.message
            return DataFrame([Data(data={"text": exc.message, **exc.as_dict()})])
        search = str(self.search or "").strip().lower()
        if search:
            sites = [site for site in sites if search in str(site.get("subdomain") or "").lower()]
        rows = [Data(data=site) for site in sites]
        self.status = f"{len(rows)} site(s)."
        return DataFrame(rows)
