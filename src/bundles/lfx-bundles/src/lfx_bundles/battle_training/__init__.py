from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.utils.lazy_import import import_mod

if TYPE_CHECKING:
    from .battle_training_bot import BattleTrainingBotComponent
    from .battle_training_ladder import BattleTrainingLadderComponent
    from .battle_training_matches import BattleTrainingMatchesComponent

_dynamic_imports = {
    "BattleTrainingBotComponent": "battle_training_bot",
    "BattleTrainingLadderComponent": "battle_training_ladder",
    "BattleTrainingMatchesComponent": "battle_training_matches",
}

__all__ = [
    "BattleTrainingBotComponent",
    "BattleTrainingLadderComponent",
    "BattleTrainingMatchesComponent",
]


def __getattr__(attr_name: str) -> Any:
    """Lazily import Battle Training components on attribute access."""
    if attr_name not in _dynamic_imports:
        msg = f"module '{__name__}' has no attribute '{attr_name}'"
        raise AttributeError(msg)
    try:
        result = import_mod(attr_name, _dynamic_imports[attr_name], __package__ or __name__)
    except (ModuleNotFoundError, ImportError, AttributeError) as e:
        msg = f"Could not import '{attr_name}' from '{__name__}': {e}"
        raise AttributeError(msg) from e
    globals()[attr_name] = result
    return result


def __dir__() -> list[str]:
    return list(__all__)
