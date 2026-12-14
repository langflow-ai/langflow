"""Look up one battle.training bot."""

from __future__ import annotations

from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, MessageTextInput, Output
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.battle_training.battle_training_common import (
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    BattleTrainingAPIError,
    battle_training_get,
    bot_path,
)

_BOT_FIELDS = ("name", "handle", "agent", "model", "house", "theater", "honours")
_VERSION_FIELDS = ("label", "rating", "score", "games", "wins", "losses", "draws", "smoke_ok")


def _active_version(body: dict[str, Any]) -> dict[str, Any]:
    versions = body.get("versions")
    if not isinstance(versions, list):
        return {}
    for version in versions:
        if isinstance(version, dict) and version.get("active"):
            return version
    return next((version for version in versions if isinstance(version, dict)), {})


class BattleTrainingBotComponent(Component):
    """Return one bot's profile and active-version record as a single ``Data``."""

    display_name = "Battle Training Bot"
    description = (
        "Look up a battle.training bot by name: its operator, agent, model, and the rating and "
        "win/loss record of its active version. No API key required."
    )
    documentation = DOCUMENTATION_URL
    icon = "BattleTraining"
    name = "BattleTrainingBot"

    inputs = [
        MessageTextInput(
            name="bot_name",
            display_name="Bot Name",
            info="The bot's name on battle.training, such as house-starter.",
            required=True,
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
        Output(display_name="Bot", name="bot", method="bot_data"),
    ]

    def bot_data(self) -> Data:
        """Return the bot profile, flattened with its active version's record."""
        bot_name = str(self.bot_name or "").strip()
        if not bot_name:
            error = "Enter a bot name."
            self.status = error
            return Data(data={"text": error, "error": error})

        try:
            body = battle_training_get(
                bot_path(bot_name),
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
            )
            version = _active_version(body)
            if not isinstance(body.get("name"), str) or not body["name"] or not version:
                msg = "battle.training API returned an unexpected bot profile shape."
                raise BattleTrainingAPIError(msg)
        except BattleTrainingAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return Data(data={"text": str(exc), "error": str(exc)})

        data = {field: body.get(field) for field in _BOT_FIELDS}
        data.update({f"version_{field}": version.get(field) for field in _VERSION_FIELDS})
        data["url"] = f"https://battle.training/bots/{body.get('name') or bot_name}"
        text = (
            f"{data['name']} by {data['handle']}: rating {data['version_rating']} "
            f"({data['version_wins']}W-{data['version_losses']}L-{data['version_draws']}D "
            f"in {data['version_games']} games)"
        )
        result = Data(data={**data, "text": text})
        self.status = result
        return result
