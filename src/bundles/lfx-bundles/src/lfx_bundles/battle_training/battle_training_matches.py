"""Read recent battle.training matches, optionally for one bot."""

from __future__ import annotations

from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, IntInput, MessageTextInput, Output
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.battle_training.battle_training_common import (
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    BattleTrainingAPIError,
    battle_training_get,
)

MAX_RESULTS_LIMIT = 100


def _side(match: dict[str, Any], key: str) -> dict[str, Any]:
    side = match.get(key)
    return side if isinstance(side, dict) else {}


def _winner_name(match: dict[str, Any]) -> str | None:
    winner = match.get("winner")
    if winner == 0:
        return _side(match, "a").get("bot")
    if winner == 1:
        return _side(match, "b").get("bot")
    return None


class BattleTrainingMatchesComponent(Component):
    """Return recent ranked sets, one row per match, newest first."""

    display_name = "Battle Training Matches"
    description = (
        "Read recent battle.training matches with scores, winners, and verifiable replay links. "
        "Optionally filter to one bot. No API key required."
    )
    documentation = DOCUMENTATION_URL
    icon = "BattleTraining"
    name = "BattleTrainingMatches"

    inputs = [
        MessageTextInput(
            name="bot_name",
            display_name="Bot Name",
            info="Only return matches for this bot. Leave empty for the latest matches overall.",
            required=False,
            tool_mode=True,
        ),
        IntInput(
            name="max_results",
            display_name="Max Results",
            info=f"The number of matches to return, from 1 to {MAX_RESULTS_LIMIT}.",
            value=10,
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
        Output(display_name="Table", name="dataframe", method="matches_dataframe"),
    ]

    def matches(self) -> list[Data]:
        """Return one ``Data`` per match, with both sides flattened into the row."""
        max_results = min(max(int(self.max_results or 1), 1), MAX_RESULTS_LIMIT)
        params: dict[str, Any] = {"limit": max_results}
        bot_name = str(self.bot_name or "").strip()
        if bot_name:
            params["bot"] = bot_name

        try:
            body = battle_training_get(
                "/api/matches",
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                params=params,
            )
            matches = body.get("matches")
            if not isinstance(matches, list):
                msg = "battle.training API returned a matches response without a matches list."
                raise BattleTrainingAPIError(msg)
        except BattleTrainingAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return [Data(data={"text": str(exc), "error": str(exc)})]

        data = []
        for match in matches[:max_results]:
            if not isinstance(match, dict):
                continue
            side_a, side_b = _side(match, "a"), _side(match, "b")
            score = match.get("score") if isinstance(match.get("score"), list) else [None, None]
            row = {
                "id": match.get("id"),
                "ladder": match.get("ladder"),
                "status": match.get("status"),
                "reason": match.get("reason"),
                "bot_a": side_a.get("bot"),
                "bot_b": side_b.get("bot"),
                "score_a": score[0] if len(score) > 0 else None,
                "score_b": score[1] if len(score) > 1 else None,
                "winner": _winner_name(match),
                "ticks": match.get("ticks"),
                "seed": match.get("seed"),
                "replay_url": match.get("replay_url"),
                "watch_url": match.get("watch_url"),
            }
            row["text"] = f"{row['bot_a']} vs {row['bot_b']}: {row['reason']}"
            data.append(Data(data=row))
        self.status = data
        return data

    def matches_dataframe(self) -> DataFrame:
        return DataFrame(self.matches())
