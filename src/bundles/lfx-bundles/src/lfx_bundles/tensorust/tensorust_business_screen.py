"""Screen businesses against US restricted lists, OFAC and the companies listed parties own."""

from __future__ import annotations

from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, MessageTextInput, MultilineInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.tensorust.tensorust_common import (
    DEFAULT_TIMEOUT_SECONDS,
    SCREEN_BATCH_LIMIT,
    SCREEN_DOCS_URL,
    SCREEN_PREVIEW_KEY,
    SHOP_BASE_URL,
    TensorustAPIError,
    secret_value,
    tensorust_request,
)

MAX_NAMES = 200


def parse_names(text: str) -> list[str]:
    """One business per line; blank lines dropped, duplicates kept once, order kept."""
    seen: dict[str, None] = {}
    for line in str(text or "").splitlines():
        name = line.strip()
        if name:
            seen.setdefault(name, None)
    return list(seen)


def screen_row(result: dict[str, Any]) -> dict[str, Any]:
    """Flatten one screen result into a table row; the full result stays under ``result``."""
    query = result.get("query") or {}
    lists = sorted(
        {
            str(entry.get("list"))
            for hit in result.get("restricted_list_hits") or []
            for entry in hit.get("lists") or []
            if entry.get("list")
        }
    )
    sanctions = sorted({str(hit.get("list")) for hit in result.get("sanctions_hits") or [] if hit.get("list")})
    return {
        "name": query.get("name"),
        "decision": result.get("decision"),
        "reasons": " ".join(str(r) for r in result.get("reasons") or []),
        "restricted_lists": ", ".join(lists),
        "sanctions_lists": ", ".join(sanctions),
        "affiliate_hits": len(result.get("affiliate_hits") or []),
        "as_of": query.get("as_of"),
        "result": result,
    }


def error_row(name: str, error: str) -> dict[str, Any]:
    """A name that was not screened: ``decision`` is ``error``, never ``clear``."""
    return {
        "name": name,
        "decision": "error",
        "reasons": f"Not screened: {error}",
        "restricted_lists": "",
        "sanctions_lists": "",
        "affiliate_hits": 0,
        "as_of": None,
        "result": {"error": error},
    }


class TensorustBusinessScreenComponent(Component):
    """Screen businesses before you pay, onboard or contract with them.

    Checks each name against the US restricted lists that are not in the trade.gov
    Consolidated Screening List (DoD 1260H with its named subsidiaries, Section 889, the FCC
    Covered List, the UFLPA Entity List, BIOSECURE), OFAC SDN and Consolidated names, and the
    companies those parties own or control (OFAC 50 Percent Rule, BIS Affiliates Rule). Each
    row has a decision (hit, review or clear) with plain reasons. A name that could not be
    screened gets its own row with decision ``error``, so a failure never reads as clear.

    The free ``preview`` key is a working sandbox with the same fields; production keys are paid.
    """

    display_name = "Tensorust Business Screen"
    description = "Screen businesses against US restricted lists, OFAC and the companies listed parties own."
    documentation: str = SCREEN_DOCS_URL
    icon = "Tensorust"
    name = "TensorustBusinessScreen"

    inputs = [
        MultilineInput(
            name="names",
            display_name="Business Names",
            info="One business name per line.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="as_of",
            display_name="As Of",
            info="Optional date (YYYY-MM-DD): screen against the lists as they stood that day.",
            advanced=True,
        ),
        SecretStrInput(
            name="api_key",
            display_name="Tensorust API Key",
            info="Optional. Empty uses the free preview sandbox.",
            value="TENSORUST_API_KEY",
            required=False,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for each batch of up to 25 names.",
            value=30.0,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Results", name="results", method="screen_businesses"),
    ]

    def screen_businesses(self) -> DataFrame:
        """Return one row per name: decision, reasons, the lists hit and the full result."""
        names = parse_names(self.names)
        if not names:
            msg = "Enter at least one business name."
            self.status = msg
            return DataFrame([{"error": msg}])
        if len(names) > MAX_NAMES:
            msg = f"At most {MAX_NAMES} names per run; got {len(names)}."
            self.status = msg
            return DataFrame([{"error": msg}])
        key = secret_value(self.api_key) or SCREEN_PREVIEW_KEY
        as_of = str(self.as_of or "").strip() or None
        rows: list[dict[str, Any]] = []
        for start in range(0, len(names), SCREEN_BATCH_LIMIT):
            batch = names[start : start + SCREEN_BATCH_LIMIT]
            entities = [{"name": n, **({"as_of": as_of} if as_of else {})} for n in batch]
            try:
                body = tensorust_request(
                    "POST",
                    f"{SHOP_BASE_URL}/api/v1/kyb/screen",
                    timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                    payload={"entities": entities},
                    headers={"X-API-Key": key},
                )
                results = [r for r in body.get("results") or [] if isinstance(r, dict)]
                if len(results) != len(batch):
                    msg = f"Tensorust returned {len(results)} results for {len(batch)} names."
                    raise TensorustAPIError(msg)
            except TensorustAPIError as exc:
                # Keep a row for every name: completed batches stay, this batch is marked for a retry.
                logger.error(str(exc))
                rows.extend(error_row(n, str(exc)) for n in batch)
                continue
            rows.extend(screen_row(r) for r in results)
        counts = {d: sum(r["decision"] == d for r in rows) for d in ("hit", "review", "clear", "error")}
        self.status = Data(data={"screened": len(rows), **counts, "sandbox": key == SCREEN_PREVIEW_KEY})
        return DataFrame(rows)
