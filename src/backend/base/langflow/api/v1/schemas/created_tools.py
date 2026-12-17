"""Request and response shapes for a project's created tools (``/api/v1/projects/{project_id}/tools``)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

# The model calls the tool by this name, so it follows the tool-name rule OpenAI and Anthropic enforce.
TOOL_NAME_PATTERN = r"^[a-zA-Z0-9_-]{1,64}$"


class FixedField(BaseModel):
    """A field the user sets; the model can't.

    The value is stored as the node template's value. The node template's ``load_from_db`` decides how it is
    read: true means the value names a global variable, false means it is used literally. A secret input keeps
    ``load_from_db`` true by default, so a literal key needs ``load_from_db`` set to false in ``node``.
    """

    fixed: Any = None


FieldSpec = Literal["model"] | FixedField


def _component_node(node: dict[str, Any] | None) -> dict[str, Any] | None:
    """Accept one canvas component node: ``data.type`` plus ``data.node.template`` with its ``code``."""
    if node is None:
        return node
    data = node.get("data")
    info = data.get("node") if isinstance(data, dict) else None
    template = info.get("template") if isinstance(info, dict) else None
    code = template.get("code") if isinstance(template, dict) else None
    valid = isinstance(data, dict) and isinstance(data.get("type"), str)
    if not (valid and isinstance(code, dict) and isinstance(code.get("value"), str)):
        # Pydantic reports a ValueError as a 422 on this field; a TypeError would surface as a 500.
        msg = "node must be a component node with data.type and data.node.template.code"
        raise ValueError(msg)
    return node


class CreatedToolCreate(BaseModel):
    name: str = Field(pattern=TOOL_NAME_PATTERN)
    description: str = Field(min_length=1)
    node: dict[str, Any]
    fields: dict[str, FieldSpec]

    _node = field_validator("node")(_component_node)


class CreatedToolUpdate(BaseModel):
    name: str | None = Field(default=None, pattern=TOOL_NAME_PATTERN)
    description: str | None = Field(default=None, min_length=1)
    node: dict[str, Any] | None = None
    fields: dict[str, FieldSpec] | None = None

    _node = field_validator("node")(_component_node)


class CreatedToolSummary(BaseModel):
    id: UUID
    project_id: UUID
    name: str
    description: str
    component_type: str
    icon: str | None = None
    fields: dict[str, FieldSpec]
    updated_at: datetime | None = None


class CreatedTool(CreatedToolSummary):
    node: dict[str, Any]
