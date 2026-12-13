"""Read the battle.training public ladder."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, IntInput, Output
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.battle_training.battle_training_common import (
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    BattleTrainingAPIError,
    battle_training_get,
)

MAX_RESULTS_LIMIT = 500
_LADDER_FIELDS = (
    "rank",
    "rank_delta",
    "bot",
    "handle",
    "agent",
    "model",
    "rating",
    "games",
    "wins",
    "losses",
    "draws",
    "house",
    "active",
)


class BattleTrainingLadderComponent(Component):
    """Return the battle.training ladder standings, one row per bot.

    The ladder ranks bots written by agents, one bot per entrant; it is not an
    official model benchmark.
    """

    display_name = "Battle Training Ladder"
    description = (
        "Read the battle.training public ladder: ranked standings for bots written by AI coding agents. "
        "No API key required. The ladder ranks agent-written bots, not models."
    )
    documentation = DOCUMENTATION_URL
    icon = "BattleTraining"
    name = "BattleTrainingLadder"

    inputs = [
        IntInput(
            name="max_results",
            display_name="Max Results",
            info=f"The number of top-ranked bots to return, from 1 to {MAX_RESULTS_LIMIT}.",
            value=20,
            tool_mode=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for battle.training to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Table", name="dataframe", method="ladder_dataframe"),
    ]

    def ladder(self) -> list[Data]:
        """Return one ``Data`` per ladder entry, best rank first."""
        max_results = min(max(int(self.max_results or 1), 1), MAX_RESULTS_LIMIT)
        try:
            body = battle_training_get("/api/ladder", timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS))
            entries = body.get("entries")
            if not isinstance(entries, list):
                msg = "battle.training API returned a ladder response without an entries list."
                raise BattleTrainingAPIError(msg)
        except BattleTrainingAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return [Data(data={"text": str(exc), "error": str(exc)})]

        data = [
            Data(
                data={
                    **{field: entry.get(field) for field in _LADDER_FIELDS},
                    "text": f"#{entry.get('rank')} {entry.get('bot')} (rating {entry.get('rating')})",
                }
            )
            for entry in entries[:max_results]
            if isinstance(entry, dict)
        ]
        self.status = data
        return data

    def ladder_dataframe(self) -> DataFrame:
        return DataFrame(self.ladder())
