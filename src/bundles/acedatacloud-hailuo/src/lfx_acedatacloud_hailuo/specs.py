"""Public Hailuo action and fields."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    kind: str = "text"
    default: Any = ""
    required: bool = False
    options: tuple[str, ...] = ()


@dataclass(frozen=True)
class Service:
    name: str
    display: str
    path: str
    task_path: str
    fields: tuple[Field, ...]
    fixed: tuple[tuple[str, Any], ...] = ()
    advanced: tuple[str, ...] = ()


SERVICES = {
    "hailuo": Service(
        "hailuo",
        "Hailuo",
        "/hailuo/videos",
        "/hailuo/tasks",
        (
            Field("prompt", "Prompt", "multiline", required=True),
            Field(
                "model",
                "Model",
                default="minimax-t2v",
                options=("minimax-t2v", "minimax-i2v", "minimax-i2v-director"),
            ),
            Field("first_image_url", "First image URL"),
        ),
        fixed=(("action", "generate"),),
        advanced=("callback_url", "async"),
    )
}
