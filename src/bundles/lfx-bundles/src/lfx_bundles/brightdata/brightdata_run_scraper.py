"""Run a ready-made Bright Data scraper and return structured records."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, IntInput, MessageTextInput, MultilineInput, Output, SecretStrInput, StrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.brightdata.brightdata_common import (
    API_KEY_INFO,
    DOCUMENTATION_URL,
    BrightDataAPIError,
    secret_value,
)
from lfx_bundles.brightdata.brightdata_scraper_api import (
    FIELDS_INFO,
    parse_scraper_id,
    run_to_data,
    scraper_label,
    scraper_methods,
    search_catalog,
    start_run,
    wait_for_run,
)

DEFAULT_WAIT_SECONDS = 180
MAX_WAIT_SECONDS = 900
MAX_OPTIONS = 25
MAX_INPUTS = 100
_INPUTS_INFO = (
    "A JSON list with one object per item to collect, using the input fields of the chosen method, "
    'such as [{"url": "https://www.amazon.com/dp/B0CRMZHDG8"}].'
)


def parse_inputs(value: Any) -> list[dict[str, Any]]:
    """Read the scraper inputs from JSON text, one object or a list of objects."""
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
    except ValueError as exc:
        msg = f'Inputs must be valid JSON, such as [{{"url": "https://example.com"}}]: {exc}'
        raise BrightDataAPIError(msg, 400) from exc
    inputs = [parsed] if isinstance(parsed, dict) else parsed
    if not isinstance(inputs, list) or not inputs or not all(isinstance(item, dict) and item for item in inputs):
        msg = 'Inputs must be a JSON list with at least one object, such as [{"url": "https://example.com"}].'
        raise BrightDataAPIError(msg, 400)
    if len(inputs) > MAX_INPUTS:
        msg = f"Send at most {MAX_INPUTS} inputs in one run; got {len(inputs)}."
        raise BrightDataAPIError(msg, 400)
    return inputs


def choose_method(methods: dict[str, dict[str, Any]], requested: Any) -> str:
    """Return the requested method, or the scraper's first one when none was requested."""
    method = str(requested or "").strip()
    if not method:
        return next(iter(methods))
    if method not in methods:
        msg = f"This scraper has no method {method!r}. Use one of: {', '.join(methods)}."
        raise BrightDataAPIError(msg, 400)
    return method


def check_fields(spec: dict[str, Any], inputs: list[dict[str, Any]]) -> None:
    """Reject inputs that miss a required field, before a run is started and billed."""
    required = [field["name"] for field in spec["input_fields"] if field["required"]]
    for position, item in enumerate(inputs, start=1):
        missing = [name for name in required if item.get(name) in (None, "")]
        if missing:
            msg = f"Input {position} is missing {', '.join(missing)}."
            raise BrightDataAPIError(msg, 400)


class BrightDataRunScraperComponent(Component):
    """Run one of Bright Data's ready-made scrapers and wait for its records."""

    display_name = "Bright Data Run Scraper"
    description = (
        "Get structured records from 1,200+ sites, such as Amazon, LinkedIn, Instagram and TikTok, with a "
        "ready-made Bright Data scraper. Each record is billed. An agent can get the scraper ID, method and "
        "inputs from Bright Data Find Scrapers."
    )
    documentation = f"{DOCUMENTATION_URL}/products/scrapers/overview"
    icon = "Brightdata"
    name = "BrightDataRunScraper"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Bright Data API Key",
            info=API_KEY_INFO,
            required=True,
            real_time_refresh=True,
        ),
        StrInput(
            name="scraper_search",
            display_name="Find a Scraper",
            info="Type a site or data type, such as amazon reviews. The matches appear under Scraper.",
            real_time_refresh=True,
        ),
        # The options stay empty here: a filled list would limit an agent to those scrapers.
        DropdownInput(
            name="scraper",
            display_name="Scraper",
            info="The scraper to run. A scraper ID that starts with gd_ also works.",
            options=[],
            value="",
            combobox=True,
            required=True,
            refresh_button=True,
            real_time_refresh=True,
            tool_mode=True,
        ),
        DropdownInput(
            name="method",
            display_name="Method",
            info=(
                "Collect methods read the pages you list. Discover methods find new records. "
                "When empty, the scraper's first method is used."
            ),
            options=[],
            value="",
            combobox=True,
            real_time_refresh=True,
            tool_mode=True,
        ),
        MultilineInput(
            name="scraper_inputs",
            display_name="Inputs",
            info=_INPUTS_INFO,
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="fields",
            display_name="Fields",
            info=FIELDS_INFO,
            tool_mode=True,
            advanced=True,
        ),
        IntInput(
            name="limit_per_input",
            display_name="Max Records per Input",
            info="Used by Discover methods only. Each record is billed.",
            value=10,
            advanced=True,
        ),
        IntInput(
            name="wait_seconds",
            display_name="Max Wait (seconds)",
            info=(
                f"How long to wait for the records, up to {MAX_WAIT_SECONDS}. A run that needs longer continues, "
                "and Bright Data Scraper Results reads it by its snapshot ID."
            ),
            value=DEFAULT_WAIT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Result", name="result", method="run_scraper"),
    ]

    async def update_build_config(self, build_config: dict, field_value: Any, field_name: str | None = None) -> dict:
        """Fill the scraper and method lists, and the example inputs, from the current choices."""
        try:
            if field_name == "scraper_search" or (field_name == "scraper" and not field_value):
                query = str(field_value if field_name == "scraper_search" else "") or str(
                    build_config["scraper_search"].get("value") or ""
                )
                matches = await asyncio.to_thread(search_catalog, query, MAX_OPTIONS)
                build_config["scraper"]["options"] = [scraper_label(scraper) for scraper in matches]
            elif field_name in {"scraper", "method", "api_key"}:
                await self._update_method(build_config, field_value, field_name)
        except BrightDataAPIError as exc:
            # The lists are a convenience: a wrong key or ID is reported when the component runs.
            logger.warning(f"Bright Data options could not be loaded: {exc}")
        return build_config

    async def _update_method(self, build_config: dict, field_value: Any, field_name: str) -> None:
        """Load the chosen scraper's methods and describe the inputs of the selected one."""
        scraper = field_value if field_name == "scraper" else build_config["scraper"].get("value")
        api_key = field_value if field_name == "api_key" else build_config["api_key"].get("value")
        if not scraper or not secret_value(api_key):
            return
        scraper_id = parse_scraper_id(scraper)
        methods = await asyncio.to_thread(scraper_methods, self.api_key or api_key, scraper_id)
        requested = field_value if field_name == "method" else build_config["method"].get("value")
        method = requested if requested in methods else next(iter(methods))
        build_config["method"]["options"] = list(methods)
        build_config["method"]["value"] = method

        spec = methods[method]
        fields = ", ".join(
            f"{field['name']} (required)" if field["required"] else str(field["name"]) for field in spec["input_fields"]
        )
        # The info names the scraper and method it was written for. When they are unchanged, the
        # value may be the user's own, so a refresh must not replace it with the example.
        described = f"Fields of {scraper_id} {method}:"
        inputs = build_config["scraper_inputs"]
        is_same_method = described in str(inputs.get("info") or "")
        inputs["info"] = f"{_INPUTS_INFO} {described} {fields or 'none'}."
        if is_same_method and inputs.get("value"):
            return
        inputs["value"] = json.dumps(spec["sample_input"], indent=2, ensure_ascii=False) if spec["sample_input"] else ""

    def run_scraper(self) -> Data:
        """Run the scraper and return its records, or the snapshot ID when it is still collecting."""
        try:
            scraper_id = parse_scraper_id(self.scraper)
            inputs = parse_inputs(self.scraper_inputs)
            methods = scraper_methods(self.api_key, scraper_id)
            method = choose_method(methods, self.method)
            check_fields(methods[method], inputs)
            snapshot_id = start_run(
                api_key=self.api_key,
                scraper_id=scraper_id,
                method=method,
                inputs=inputs,
                limit_per_input=max(int(self.limit_per_input or 1), 1),
            )
            wait_seconds = min(max(int(self.wait_seconds or 0), 0), MAX_WAIT_SECONDS)
            run = wait_for_run(self.api_key, snapshot_id, wait_seconds)
        except BrightDataAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return Data(data={"error": str(exc)}, text_key="error")

        result = run_to_data(run, self.fields)
        self.status = result
        return result
