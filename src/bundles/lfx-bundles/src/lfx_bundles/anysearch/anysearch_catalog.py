from __future__ import annotations

import json
from typing import Any

import pandas as pd
from lfx.custom.custom_component.component import Component
from lfx.inputs.inputs import DropdownInput, IntInput, MessageTextInput, SecretStrInput
from lfx.io import Output
from lfx.schema.dataframe import DataFrame

from lfx_bundles.anysearch.anysearch_client import (
    DEFAULT_TIMEOUT,
    as_text,
    get_domains,
    get_sub_domains,
)

DOMAIN_COLUMNS = ["domain", "description", "sub_domain_count"]
SUB_DOMAIN_COLUMNS = ["domain", "sub_domain", "description", "params"]


class AnySearchDirectoryComponent(Component):
    """Read the live AnySearch domain directory and sub-domain schemas."""

    display_name = "AnySearch Directory"
    description = "Discover AnySearch domains, sub-domains, and their parameter schemas."
    documentation = "https://anysearch.com"
    icon = "search"
    name = "AnySearchDirectory"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="AnySearch API Key",
            info=(
                "Optional. Leave empty to use anonymous access; also reads ANYSEARCH_API_KEY. "
                "When set, sent as Authorization: Bearer <key>."
            ),
            required=False,
        ),
        DropdownInput(
            name="mode",
            display_name="Directory Mode",
            info="Domains calls GET /v1/domains; Sub-domains calls GET /v1/sub-domains?domain=...",
            options=["Domains", "Sub-domains"],
            value="Domains",
            required=True,
            real_time_refresh=True,
        ),
        MessageTextInput(
            name="domain",
            display_name="Domain(s)",
            info="Comma-separated domain codes for Sub-domains mode (e.g. code, finance).",
            required=False,
        ),
        IntInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="Request timeout in seconds.",
            value=int(DEFAULT_TIMEOUT),
            required=False,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Directory", name="directory", method="get_directory"),
    ]

    def _timeout(self) -> float:
        try:
            return float(getattr(self, "timeout", DEFAULT_TIMEOUT) or DEFAULT_TIMEOUT)
        except (TypeError, ValueError):
            return DEFAULT_TIMEOUT

    def update_build_config(self, build_config: dict, field_value: Any, field_name: str | None = None) -> dict:
        if field_name == "mode" and "domain" in build_config:
            domain_config = build_config.get("domain") or {}
            domain_config["show"] = str(field_value) == "Sub-domains"
            build_config["domain"] = domain_config
        return build_config

    async def get_directory(self) -> DataFrame:
        mode = as_text(getattr(self, "mode", "Domains")).strip() or "Domains"
        if mode == "Sub-domains":
            raw_domains = as_text(getattr(self, "domain", "")).replace("\n", ",")
            domains = [part.strip() for part in raw_domains.split(",") if part.strip()]
            if not domains:
                msg = "At least one AnySearch domain is required for Sub-domains mode."
                raise ValueError(msg)
            items, request_id = await get_sub_domains(
                domains, api_key=getattr(self, "api_key", ""), timeout=self._timeout()
            )
            rows: list[dict[str, Any]] = []
            for group in items:
                if not isinstance(group, dict):
                    continue
                domain_name = str(group.get("domain") or "")
                for item in group.get("sub_domains") or []:
                    if not isinstance(item, dict) or not item.get("sub_domain"):
                        continue
                    rows.append(
                        {
                            "domain": domain_name,
                            "sub_domain": str(item.get("sub_domain") or ""),
                            "description": str(item.get("description") or ""),
                            "params": json.dumps(item.get("params") or {}, ensure_ascii=False, sort_keys=True),
                        }
                    )
            self.status = (
                f"Loaded {len(rows)} AnySearch sub-domain(s) for {', '.join(domains)} "
                f"(request_id={request_id or 'n/a'})"
            )
            return DataFrame(pd.DataFrame(rows, columns=pd.Index(SUB_DOMAIN_COLUMNS)))

        items, request_id = await get_domains(api_key=getattr(self, "api_key", ""), timeout=self._timeout())
        rows = [
            {
                "domain": str(item.get("domain") or ""),
                "description": str(item.get("description") or ""),
                "sub_domain_count": item.get("sub_domain_count", 0),
            }
            for item in items
            if isinstance(item, dict) and item.get("domain")
        ]
        self.status = f"Loaded {len(rows)} AnySearch domain(s) (request_id={request_id or 'n/a'})"
        return DataFrame(pd.DataFrame(rows, columns=pd.Index(DOMAIN_COLUMNS)))
