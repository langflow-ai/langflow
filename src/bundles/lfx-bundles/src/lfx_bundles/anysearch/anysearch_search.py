from __future__ import annotations

from typing import Any

import pandas as pd
from lfx.custom.custom_component.component import Component
from lfx.inputs.inputs import DictInput, DropdownInput, IntInput, MessageTextInput, SecretStrInput
from lfx.io import Output
from lfx.schema.dataframe import DataFrame

from lfx_bundles.anysearch.anysearch_client import (
    DEFAULT_MAX_RESULTS,
    DEFAULT_TIMEOUT,
    SEARCH_RESULT_COLUMNS,
    as_text,
    build_vertical_params,
    get_domains,
    get_sub_domain_schema,
    get_sub_domains,
)
from lfx_bundles.anysearch.anysearch_client import (
    search as anysearch_search,
)

DOMAIN_INFO = (
    "Optional vertical domain. Options are loaded from the live AnySearch directory "
    "(GET /v1/domains); leave blank for general web search."
)
SUB_DOMAIN_INFO = (
    "Optional vertical sub-domain. Options are loaded from GET /v1/sub-domains for the "
    "selected domain; leave blank for general web search."
)


class AnySearchSearchComponent(Component):
    """Search the web or AnySearch vertical directories.

    General search sends only ``query`` and ``max_results``. When a sub-domain is
    selected, its parameter schema is fetched live from ``/v1/sub-domains`` and
    required keys are preserved automatically.
    """

    display_name = "AnySearch Search"
    description = "Search the web or AnySearch vertical directories using the AnySearch API."
    documentation = "https://anysearch.com"
    icon = "search"
    name = "AnySearchSearch"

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
        MessageTextInput(
            name="query",
            display_name="Query",
            info="Search query.",
            required=True,
            tool_mode=True,
        ),
        DropdownInput(
            name="domain",
            display_name="Domain",
            info=DOMAIN_INFO,
            options=[],
            value="",
            combobox=True,
            required=False,
            real_time_refresh=True,
        ),
        DropdownInput(
            name="sub_domain",
            display_name="Sub-domain",
            info=SUB_DOMAIN_INFO,
            options=[],
            value="",
            combobox=True,
            required=False,
            real_time_refresh=True,
        ),
        DictInput(
            name="params",
            display_name="Sub-domain Parameters",
            info=(
                "Parameters for the selected sub-domain. Required keys from the live directory "
                "are kept (empty string when not applicable); optional empty keys are omitted."
            ),
            required=False,
        ),
        DropdownInput(
            name="zone",
            display_name="Zone",
            info="Optional search zone: intl or cn.",
            options=["", "intl", "cn"],
            value="",
            required=False,
            advanced=True,
        ),
        MessageTextInput(
            name="language",
            display_name="Language",
            info="Optional language code.",
            required=False,
            advanced=True,
        ),
        IntInput(
            name="max_results",
            display_name="Max Results",
            info="Number of results to return (1-10, default 10).",
            value=DEFAULT_MAX_RESULTS,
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
        Output(display_name="Results", name="results", method="perform_search"),
    ]

    def _timeout(self) -> float:
        try:
            return float(getattr(self, "timeout", DEFAULT_TIMEOUT) or DEFAULT_TIMEOUT)
        except (TypeError, ValueError):
            return DEFAULT_TIMEOUT

    async def update_build_config(self, build_config: dict, field_value: Any, field_name: str | None = None) -> dict:
        """Load live domains/sub-domains and sub-domain parameter hints into the UI."""
        if field_name == "domain":
            try:
                domain_config = build_config.get("domain") or {}
                sub_domain_config = build_config.get("sub_domain") or {}
                if not domain_config.get("options"):
                    domains, _ = await get_domains(api_key=getattr(self, "api_key", ""), timeout=self._timeout())
                    domain_config["options"] = [
                        str(item["domain"]) for item in domains if isinstance(item, dict) and item.get("domain")
                    ]
                    build_config["domain"] = domain_config
                selected = as_text(field_value) or as_text(domain_config.get("value"))
                if selected:
                    sub_domains, _ = await get_sub_domains(
                        [selected], api_key=getattr(self, "api_key", ""), timeout=self._timeout()
                    )
                    options = [
                        str(item["sub_domain"])
                        for group in sub_domains
                        if isinstance(group, dict)
                        for item in (group.get("sub_domains") or [])
                        if isinstance(item, dict) and item.get("sub_domain")
                    ]
                    sub_domain_config["options"] = options
                    if sub_domain_config.get("value") not in options:
                        sub_domain_config["value"] = ""
                else:
                    sub_domain_config["options"] = []
                    sub_domain_config["value"] = ""
                build_config["sub_domain"] = sub_domain_config
            except Exception as exc:  # noqa: BLE001 - surface refresh failures without breaking the canvas
                domain_config = build_config.get("domain") or {}
                domain_config["info"] = f"{DOMAIN_INFO} (Could not load directory: {exc})"
                build_config["domain"] = domain_config
        elif field_name == "sub_domain":
            selected_sub = as_text(field_value)
            params_config = build_config.get("params") or {}
            if selected_sub:
                try:
                    schema, _ = await get_sub_domain_schema(
                        selected_sub, api_key=getattr(self, "api_key", ""), timeout=self._timeout()
                    )
                    schema_params = schema.get("params") or {}
                    if isinstance(schema_params, dict) and schema_params:
                        summary = "; ".join(
                            f"{name}{' (required)' if isinstance(meta, dict) and meta.get('required') else ''}"
                            for name, meta in schema_params.items()
                        )
                        params_config["info"] = (
                            f"Parameters for {selected_sub}: {summary}. "
                            "Required keys are kept with an empty string when omitted."
                        )
                    else:
                        params_config["info"] = f"No parameters are defined for {selected_sub}."
                except Exception as exc:  # noqa: BLE001
                    params_config["info"] = f"Could not load parameters for {selected_sub}: {exc}"
                build_config["params"] = params_config
        return build_config

    async def perform_search(self) -> DataFrame:
        query = as_text(getattr(self, "query", ""))
        domain = as_text(getattr(self, "domain", "")).strip()
        sub_domain = as_text(getattr(self, "sub_domain", "")).strip()
        if domain and not sub_domain:
            msg = "Select an AnySearch sub-domain for the chosen domain, or clear the domain for general search."
            raise ValueError(msg)
        if domain and sub_domain and not sub_domain.startswith(f"{domain}."):
            msg = f"Sub-domain '{sub_domain}' does not belong to domain '{domain}'."
            raise ValueError(msg)

        tag = None
        params = None
        if sub_domain:
            tag = sub_domain
            params = await build_vertical_params(
                sub_domain,
                getattr(self, "params", None),
                api_key=getattr(self, "api_key", ""),
                timeout=self._timeout(),
            )
        results, request_id = await anysearch_search(
            query,
            max_results=getattr(self, "max_results", DEFAULT_MAX_RESULTS),
            api_key=getattr(self, "api_key", ""),
            tag=tag,
            params=params,
            zone=as_text(getattr(self, "zone", "")),
            language=as_text(getattr(self, "language", "")),
            timeout=self._timeout(),
        )
        self.status = f"AnySearch returned {len(results)} result(s) (request_id={request_id or 'n/a'})"
        return DataFrame(pd.DataFrame(results, columns=pd.Index(SEARCH_RESULT_COLUMNS)))
