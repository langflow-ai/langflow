"""Detect a company website's technology stack with JobsPipe."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.jobspipe.jobspipe_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    JobsPipeAPIError,
    jobspipe_request,
)

SCAN_MODES = ["auto", "html", "render"]
_URL_PREFIX = re.compile(r"(?:[a-z][a-z0-9+.-]*:)?//", re.IGNORECASE)


def normalize_domain(value: Any) -> str:
    """Reduce a domain or URL to a bare host, such as ``stripe.com``; empty when there is none."""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        host = urlsplit(text if _URL_PREFIX.match(text) else f"//{text}").hostname or ""
    except ValueError:
        return ""
    return host.lower()


class JobsPipeStackScanComponent(Component):
    """Scan a domain and return the technologies it runs, one row per technology."""

    display_name = "JobsPipe Tech Stack Scan"
    description = "Detect the technologies a company website runs, such as frameworks, analytics and CRMs."
    documentation = f"{DOCUMENTATION_URL}/api-reference/stack-scan"
    icon = "briefcase"
    name = "JobsPipeStackScan"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="JobsPipe API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="domain",
            display_name="Domain",
            info="The website to scan, such as stripe.com. A full URL works too; only the host is used. "
            "A scan that detects technologies costs 5 credits live or 3 from cache; an empty or failed scan is free.",
            required=True,
            tool_mode=True,
        ),
        DropdownInput(
            name="mode",
            display_name="Scan Mode",
            info="auto tries a fast HTTP fetch, then a headless browser render if results are thin. "
            "html or render forces one method.",
            options=SCAN_MODES,
            value="auto",
            advanced=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for the scan.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Table", name="dataframe", method="scan_dataframe"),
    ]

    def scan(self) -> list[Data]:
        """Return one ``Data`` per detected technology."""
        domain = normalize_domain(self.domain)
        if not domain:
            error = "Enter a domain to scan, such as stripe.com."
            self.status = error
            return [Data(data={"error": error, "text": error})]

        mode = self.mode if self.mode in SCAN_MODES else "auto"
        try:
            body = jobspipe_request(
                "POST",
                "/v1/stack/scan",
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                json={"domain": domain, "mode": mode},
            )
            detected = body.get("detected")
            if not isinstance(detected, list):
                msg = "JobsPipe API returned a scan response without a detected list."
                raise JobsPipeAPIError(msg)
            if body.get("http_status") == 0:
                msg = f"JobsPipe could not reach {domain}."
                raise JobsPipeAPIError(msg)
        except JobsPipeAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return [Data(data={"error": str(exc), "text": str(exc)})]

        data = []
        for tech in detected:
            if not isinstance(tech, dict):
                continue
            row = {
                "domain": body.get("domain", domain),
                **{k: v for k, v in tech.items() if v is not None},
                "text": str(tech.get("name") or tech.get("slug") or ""),
            }
            data.append(Data(data=row))
        self.status = f"Detected {len(data)} technologies on {domain}."
        return data

    def scan_dataframe(self) -> DataFrame:
        """Return the detected technologies as a table, one row per technology."""
        return DataFrame(self.scan())
