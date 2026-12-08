"""List the Sitelas website templates."""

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


class SitelasListTemplatesComponent(Component):
    """List the template catalogue as one row per template."""

    display_name = "Sitelas List Templates"
    description = "List the Sitelas website templates a new site can start from."
    documentation = DOCUMENTATION_URL
    icon = "Sitelas"
    name = "SitelasListTemplates"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Sitelas API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="category",
            display_name="Category",
            info="Optional: only templates in this category, such as business, food or portfolio. Leave empty for all.",
            tool_mode=True,
        ),
    ]

    outputs = [
        Output(
            display_name="Templates",
            name="templates",
            method="sitelas_list_templates",
            info=(
                "List Sitelas website templates (slug, name, category, one-line description). Pick the one that "
                "best fits the business before creating a site."
            ),
        ),
    ]

    async def sitelas_list_templates(self) -> DataFrame:
        """Return one row per template; the one-line description is the ``text``."""
        try:
            templates = as_rows(await sitelas_request("GET", "/templates", api_key=self.api_key))
        except SitelasAPIError as exc:
            await logger.aerror(exc.message)
            self.status = exc.message
            return DataFrame([Data(data={"text": exc.message, **exc.as_dict()})])
        category = str(self.category or "").strip().lower()
        if category:
            templates = [item for item in templates if str(item.get("category") or "").lower() == category]
        rows = [Data(data=item) for item in templates]
        self.status = f"{len(rows)} template(s)."
        return DataFrame(rows)
