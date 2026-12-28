from typing import Any

import requests
from langchain_community.utilities.searchapi import SearchApiAPIWrapper
from lfx.custom.custom_component.component import Component
from lfx.inputs.inputs import BoolInput, DictInput, DropdownInput, IntInput, MultilineInput, SecretStrInput
from lfx.io import Output
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame


class SearchComponent(Component):
    display_name: str = "SearchApi"
    description: str = "Calls the SearchApi API with result limiting. Supports Google, Bing and DuckDuckGo."
    documentation: str = "https://www.searchapi.io/docs/google"
    icon = "SearchAPI"

    inputs = [
        DropdownInput(name="engine", display_name="Engine", value="google", options=["google", "bing", "duckduckgo"]),
        SecretStrInput(name="api_key", display_name="SearchAPI API Key", required=True),
        MultilineInput(
            name="input_value",
            display_name="Input",
            tool_mode=True,
        ),
        BoolInput(
            name="include_ai_overview",
            display_name="Include Google AI Overview",
            value=False,
            advanced=True,
            info="Show the overview first when available. Deferred answers use one additional SearchApi request.",
        ),
        DictInput(name="search_params", display_name="Search parameters", advanced=True, is_list=True),
        IntInput(name="max_results", display_name="Max Results", value=5, advanced=True),
        IntInput(name="max_snippet_length", display_name="Max Snippet Length", value=100, advanced=True),
    ]

    outputs = [
        Output(display_name="Table", name="dataframe", method="fetch_content_dataframe"),
    ]

    def _build_wrapper(self):
        return SearchApiAPIWrapper(engine=self.engine, searchapi_api_key=self.api_key)

    def run_model(self) -> DataFrame:
        return self.fetch_content_dataframe()

    def _fetch_deferred_overview(self, token: str, api_key: str) -> dict[str, Any]:
        # The search wrapper always sends q. The overview endpoint takes only the short-lived token.
        try:
            response = requests.get(
                "https://www.searchapi.io/api/v1/search",
                params={"engine": "google_ai_overview", "page_token": token},
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=10,
                allow_redirects=False,
            )
            response.raise_for_status()
            answer = response.json()
        except requests.RequestException:
            # Request exceptions can include the page token in the URL.
            self.log("Could not fetch the deferred Google AI Overview. Keeping organic results.")
            return {}
        return answer if isinstance(answer, dict) else {}

    @staticmethod
    def _valid_citations(blocks: object, links: object) -> bool:
        if not isinstance(links, list) or not isinstance(blocks, list):
            return False

        sources: set[int] = set()
        for source in links:
            if not isinstance(source, dict):
                return False
            index = source.get("index")
            link = source.get("link")
            if type(index) is not int or index < 0 or index in sources or not isinstance(link, str) or not link.strip():
                return False
            sources.add(index)

        # Lists can nest citations several levels deep. Source indexes need not be contiguous.
        pending = blocks.copy()
        while pending:
            block = pending.pop()
            if not isinstance(block, dict):
                return False
            indexes = block.get("reference_indexes", [])
            if not isinstance(indexes, list) or any(type(i) is not int or i not in sources for i in indexes):
                return False
            items = block.get("items", [])
            if not isinstance(items, list):
                return False
            pending.extend(items)
        return True

    def _overview_row(self, overview: dict[str, Any], api_key: str) -> Data | None:
        markdown = overview.get("markdown")
        token = overview.get("page_token")
        if not markdown and isinstance(token, str) and token:
            overview = self._fetch_deferred_overview(token, api_key)
            markdown = overview.get("markdown")
        if not isinstance(markdown, str) or not markdown.strip():
            return None

        blocks = overview.get("text_blocks", [])
        links = overview.get("reference_links", [])
        if not self._valid_citations(blocks, links):
            return None

        return Data(
            data={
                "title": "Google AI Overview",
                "link": "",
                "text": markdown,
                "snippet": markdown[: self.max_snippet_length],
                "result_type": "ai_overview",
                "text_blocks": blocks,
                "reference_links": links,
            }
        )

    def fetch_content(self) -> list[Data]:
        params = self.search_params or {}
        wrapper = self._build_wrapper()
        full_results = wrapper.results(query=self.input_value, **params)
        # The wrapper drops None-valued search parameters before applying overrides.
        engine = self.engine if params.get("engine") is None else params["engine"]
        include_overview = self.include_ai_overview and engine == "google"
        results = []
        overview = full_results.get("ai_overview")
        if include_overview and self.max_results > 0 and isinstance(overview, dict):
            answer = self._overview_row(overview, wrapper.searchapi_api_key)
            if answer is not None:
                results.append(answer)

        remaining = self.max_results - len(results)
        for result in (full_results.get("organic_results") or [])[:remaining]:
            snippet = result.get("snippet") or ""
            row = Data(
                data={
                    "title": (result.get("title") or "")[: self.max_snippet_length],
                    "link": result.get("link", ""),
                    "snippet": snippet[: self.max_snippet_length],
                    "text": snippet,
                }
            )
            if include_overview:
                row.data.update(result_type="organic", text_blocks=[], reference_links=[])
            results.append(row)

        self.status = results
        return results

    def fetch_content_dataframe(self) -> DataFrame:
        """Convert the search results to a DataFrame.

        Returns:
            DataFrame: A DataFrame containing the search results.
        """
        data = self.fetch_content()
        return DataFrame(data)
