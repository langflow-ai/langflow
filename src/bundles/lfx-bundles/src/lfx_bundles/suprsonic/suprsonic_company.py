"""Enrich a company by its domain with Suprsonic."""

from __future__ import annotations

from urllib.parse import urlsplit

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.suprsonic.suprsonic_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    SuprsonicAPIError,
    suprsonic_request,
)


def bare_domain(value: object) -> str:
    """Reduce a URL or a domain to its host, such as ``stripe.com``: no scheme, path, query, fragment, port or www."""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        host = urlsplit(text if "//" in text else f"//{text}").hostname or ""
    except ValueError:  # e.g. an unmatched bracket in the host
        return ""
    return host.lower().removeprefix("www.")


class SuprsonicCompanyComponent(Component):
    """Look up one company's firmographics through Suprsonic."""

    display_name = "Suprsonic Company Enrichment"
    description = (
        "Enrich a company from its domain with Suprsonic: industry, size, headcount, headquarters, "
        "founding year, revenue range and social links."
    )
    documentation = f"{DOCUMENTATION_URL}#companies"
    icon = "Zap"
    name = "SuprsonicCompany"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Suprsonic API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="domain",
            display_name="Company Domain",
            info="The company's website domain, such as stripe.com. A full URL is reduced to its domain.",
            required=True,
            tool_mode=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for Suprsonic to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Company", name="company", method="enrich_company"),
    ]

    def enrich_company(self) -> Data:
        """Return the company's profile, with its description as ``text``."""
        domain = bare_domain(self.domain)
        try:
            if not domain or "." not in domain:
                msg = f"Enter a company domain, such as stripe.com; got {self.domain!r}."
                raise SuprsonicAPIError(msg)
            company = suprsonic_request(
                "/v1/companies/find",
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                json={"domain": domain},
            )
        except SuprsonicAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return Data(data={"text": str(exc), "error": str(exc)})
        fields = {name: value for name, value in company.items() if value is not None}
        result = Data(data={**fields, "text": str(company.get("description") or company.get("company_name") or domain)})
        self.status = result
        return result
