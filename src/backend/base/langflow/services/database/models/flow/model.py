# Path: src/backend/langflow/services/database/models/flow/model.py

import re
from datetime import datetime, timezone
from enum import Enum
from typing import TYPE_CHECKING, Optional
from uuid import UUID, uuid4

import emoji
from emoji import purely_emoji
from lfx.log.logger import logger
from lfx.schema.validators import ensure_utc
from lfx.utils.flow_code import normalize_code_for_import
from pydantic import BaseModel, ValidationInfo, field_serializer, field_validator
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    String,
    Text,
    UniqueConstraint,
    cast,
    false,
    func,
    or_,
    text,
)
from sqlalchemy import Enum as SQLEnum
from sqlalchemy.sql.naming import conv
from sqlmodel import JSON, Column, Field, Relationship, SQLModel

from langflow.schema.data import Data

if TYPE_CHECKING:
    from langflow.services.database.models.folder.model import Folder
    from langflow.services.database.models.user.model import User

HEX_COLOR_LENGTH = 7
VIRTUAL_FLOW_UUID_VERSION = 5


def is_virtual_flow_id(flow_id: UUID) -> bool:
    """Return whether an ID belongs to the reserved public execution namespace."""
    return flow_id.version == VIRTUAL_FLOW_UUID_VERSION


# Wrapped in ``conv()`` so ``create_all`` and the migration name it the same.
FLOW_REVISION_ORDER_CHECK_NAME = "ck_flow_current_revision_not_ahead"

_ENDPOINT_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]+$")


def _validate_endpoint_name_value(v: str | None) -> str | None:
    """Validate that an endpoint name contains only safe URL characters.

    Raises ``ValueError`` on invalid input — callers at the HTTP layer
    should catch and translate to an appropriate HTTP response.
    """
    if v is not None:
        if not isinstance(v, str):
            msg = "Endpoint name must be a string"
            raise ValueError(msg)
        if not _ENDPOINT_NAME_RE.match(v):
            msg = "Endpoint name must contain only letters, numbers, hyphens, and underscores"
            raise ValueError(msg)
    return v


def _normalize_flow_data_for_write(value: dict | None) -> dict | None:
    if value is None:
        return None
    from langflow.services.triggers.reconciliation import validate_no_grouped_trigger, validate_single_trigger_per_flow

    normalized = normalize_code_for_import(value)
    validate_single_trigger_per_flow(normalized)
    validate_no_grouped_trigger(normalized)
    return normalized


def _serialize_flow_datetime(value):
    """Serialize a flow timestamp to whole-second ISO-8601 with an explicit offset.

    Shared by ``FlowBase`` (and therefore ``FlowRead``) and ``FlowHeader`` so the
    two shapes put the same string on the wire for the same instant.
    """
    if isinstance(value, datetime):
        # I'm getting 2024-05-29T17:57:17.631346
        # and I want 2024-05-29T17:57:17-05:00
        value = value.replace(microsecond=0)
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    return value


class AccessTypeEnum(str, Enum):
    PRIVATE = "PRIVATE"
    PUBLIC = "PUBLIC"


class FlowType(str, Enum):
    # Extensible: new kinds can be added without a breaking change. Lowercase
    # values so the stored string matches the wire value (see values_callable).
    WORKFLOW = "workflow"
    AGENT = "agent"


class FlowBase(SQLModel):
    # Supresses warnings during migrations
    __mapper_args__ = {"confirm_deleted_rows": False}

    name: str = Field(index=True)
    description: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    icon: str | None = Field(default=None, nullable=True)
    icon_bg_color: str | None = Field(default=None, nullable=True)
    gradient: str | None = Field(default=None, nullable=True)
    data: dict | None = Field(default=None, nullable=True)
    is_component: bool | None = Field(default=False, nullable=True)
    updated_at: datetime | None = Field(default_factory=lambda: datetime.now(timezone.utc), nullable=True)
    webhook: bool | None = Field(default=False, nullable=True, description="Can be used on the webhook endpoint")
    endpoint_name: str | None = Field(default=None, nullable=True, index=True)
    tags: list[str] | None = None
    locked: bool | None = Field(default=False, nullable=True)
    mcp_enabled: bool | None = Field(default=False, nullable=True, description="Can be exposed in the MCP server")
    action_name: str | None = Field(
        default=None, nullable=True, description="The name of the action associated with the flow"
    )
    action_description: str | None = Field(
        default=None,
        sa_column=Column(Text, nullable=True),
        description="The description of the action associated with the flow",
    )
    access_type: AccessTypeEnum = Field(
        default=AccessTypeEnum.PRIVATE,
        sa_column=Column(
            SQLEnum(
                AccessTypeEnum,
                name="access_type_enum",
                values_callable=lambda enum: [member.value for member in enum],
            ),
            nullable=False,
            server_default=text("'PRIVATE'"),
        ),
    )
    flow_type: FlowType = Field(
        default=FlowType.WORKFLOW,
        sa_column=Column(
            SQLEnum(
                FlowType,
                name="flow_type_enum",
                values_callable=lambda enum: [member.value for member in enum],
            ),
            nullable=False,
            server_default=text("'workflow'"),
        ),
        description="Whether the flow is a plain workflow or an agent (publishable over A2A)",
    )
    a2a_enabled: bool | None = Field(
        default=False,
        sa_column=Column(Boolean, nullable=True, server_default=false()),
        description="Can be exposed as an A2A agent (only meaningful when flow_type=agent)",
    )
    a2a_card_overrides: dict | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
        description="User overrides for the generated A2A agent card (skill description, examples, tags)",
    )

    @field_validator("endpoint_name")
    @classmethod
    def validate_endpoint_name(cls, v):
        return _validate_endpoint_name_value(v)

    @field_validator("icon_bg_color")
    @classmethod
    def validate_icon_bg_color(cls, v):
        if v is not None and not isinstance(v, str):
            msg = "Icon background color must be a string"
            raise ValueError(msg)
        # validate that is is a hex color
        if v and not v.startswith("#"):
            msg = "Icon background color must start with #"
            raise ValueError(msg)

        # validate that it is a valid hex color
        if v and len(v) != HEX_COLOR_LENGTH:
            msg = "Icon background color must be 7 characters long"
            raise ValueError(msg)
        return v

    @field_validator("icon")
    @classmethod
    def validate_icon_atr(cls, v):
        if v is None:
            return v
        # we are going to use the emoji library to validate the emoji
        # emojis can be defined using the :emoji_name: syntax

        if not v.startswith(":") and not v.endswith(":"):
            return v
        if not v.startswith(":") or not v.endswith(":"):
            # emoji should have both starting and ending colons
            # so if one of them is missing, we will raise
            msg = f"Invalid emoji. {v} is not a valid emoji."
            raise ValueError(msg)

        emoji_value = emoji.emojize(v, variant="emoji_type")
        if v == emoji_value:
            logger.warning("Invalid emoji. %s is not a valid emoji.", v)
        icon = emoji_value

        if purely_emoji(icon):
            # this is indeed an emoji
            return icon
        # otherwise it should be a valid lucide icon
        if v is not None and not isinstance(v, str):
            msg = "Icon must be a string"
            raise ValueError(msg)
        # is should be lowercase and contain only letters and hyphens
        if v and not v.islower():
            msg = "Icon must be lowercase"
            raise ValueError(msg)
        if v and not v.replace("-", "").isalpha():
            msg = "Icon must contain only letters and hyphens"
            raise ValueError(msg)
        return v

    @field_validator("data")
    @classmethod
    def validate_json(cls, v):
        if not v:
            return v
        if not isinstance(v, dict):
            msg = "Flow must be a valid JSON"
            raise ValueError(msg)  # noqa: TRY004

        # data must contain nodes and edges
        if "nodes" not in v:
            msg = "Flow must have nodes"
            raise ValueError(msg)
        if "edges" not in v:
            msg = "Flow must have edges"
            raise ValueError(msg)

        return v

    # updated_at can be serialized to JSON
    @field_serializer("updated_at")
    def serialize_datetime(self, value):
        return _serialize_flow_datetime(value)

    @field_validator("updated_at", mode="before")
    @classmethod
    def validate_dt(cls, v):
        if v is None:
            return v
        return ensure_utc(v if isinstance(v, datetime) else datetime.fromisoformat(v))


class Flow(FlowBase, table=True):  # type: ignore[call-arg]
    id: UUID = Field(default_factory=uuid4, primary_key=True, unique=True)
    data: dict | None = Field(default=None, sa_column=Column(JSON))
    user_id: UUID | None = Field(index=True, foreign_key="user.id", nullable=True)
    user: "User" = Relationship(back_populates="flows")
    icon: str | None = Field(default=None, nullable=True)
    tags: list[str] | None = Field(sa_column=Column(JSON), default=[])
    locked: bool | None = Field(default=False, nullable=True)
    folder_id: UUID | None = Field(default=None, foreign_key="folder.id", nullable=True, index=True)
    workspace_id: UUID | None = Field(default=None, nullable=True, index=True)
    fs_path: str | None = Field(default=None, nullable=True)
    anonymous_access_revoked: bool | None = Field(
        default=False, sa_column=Column(Boolean, nullable=True, server_default=false())
    )
    revoked_public_share_id: UUID | None = Field(default=None, nullable=True)
    folder: Optional["Folder"] = Relationship(back_populates="flows")
    # The factory is also the column's insert default, and an INSERT leaves out None values,
    # so a creation path that passes version_token=None still gets a token. The column stays
    # nullable while a 1.13 instance can still write to the same database during an upgrade.
    version_token: UUID | None = Field(
        default_factory=uuid4,
        nullable=True,
        description="Rotated whenever data changes. NULL only on a row an older release created.",
    )
    last_modified_by: UUID | None = Field(
        default=None,
        nullable=True,
        index=True,
        description=(
            "Author of the last data change. Not a foreign key: a second path to user.id would "
            "make the Flow.user relationship ambiguous to SQLAlchemy."
        ),
    )
    # The highest recorded operation revision: the flow's logical current state.
    latest_revision: int = Field(
        default=0,
        sa_column=Column(BigInteger, nullable=False, server_default=text("0")),
    )
    # The revision ``data`` holds. Equal to ``latest_revision`` while every write
    # materializes synchronously; the gap exists so a later writer can record
    # operations before applying them to ``data``.
    current_revision: int = Field(
        default=0,
        sa_column=Column(BigInteger, nullable=False, server_default=text("0")),
    )

    def to_data(self):
        serialized = self.model_dump()
        data = {
            "id": serialized.pop("id"),
            "data": serialized.pop("data"),
            "name": serialized.pop("name"),
            "description": serialized.pop("description"),
            "updated_at": serialized.pop("updated_at"),
            "folder_id": serialized.pop("folder_id"),
        }
        return Data(data=data)

    __table_args__ = (
        UniqueConstraint("user_id", "name", name="unique_flow_name"),
        UniqueConstraint("user_id", "endpoint_name", name="unique_flow_endpoint_name"),
        CheckConstraint("current_revision <= latest_revision", name=conv(FLOW_REVISION_ORDER_CHECK_NAME)),
    )


def persisted_flow_history_filter():
    """Exclude the UUID5 range reserved for virtual public execution histories.

    A legacy Flow row in that range cannot establish ownership of its runtime
    records. Normalize UUID text because SQLite omits hyphens and Postgres does not.
    """
    uuid_hex = func.lower(func.replace(cast(Flow.id, String), "-", ""))
    return or_(
        func.substr(uuid_hex, 13, 1) != str(VIRTUAL_FLOW_UUID_VERSION),
        func.substr(uuid_hex, 17, 1).not_in(("8", "9", "a", "b")),
    )


FLOW_OPERATION_CAUSE_MAX_LENGTH = 64


class FlowGraphWriteOptions(SQLModel):
    """Request controls for a write that replaces a flow's graph.

    They steer how the write is recorded in the flow's history and are never
    part of the stored flow.
    """

    request_id: UUID | None = Field(
        default=None,
        description=(
            "Identifies this write across retries. A retry with the same id returns the "
            "original result instead of recording the change twice."
        ),
    )
    repair_revision_mismatch: bool = Field(
        default=False,
        description=(
            "When the stored graph no longer matches its history (it was edited outside "
            "the API), reset it to the latest recorded revision before applying this write."
        ),
    )
    repair_invalid_graph: bool = Field(
        default=False,
        description=(
            "When the stored or submitted graph breaks the flow graph rules, repair it "
            "instead of refusing the write. The stored original is kept as a view-only version."
        ),
    )
    cause: str | None = Field(
        default=None,
        max_length=FLOW_OPERATION_CAUSE_MAX_LENGTH,
        description=(
            "What made this write, recorded with each of its operations so the history can "
            "group them (for example upgrade_component or edit_code). A display hint only."
        ),
    )


GRAPH_WRITE_OPTION_FIELDS = frozenset(FlowGraphWriteOptions.model_fields)


class FlowCreate(FlowBase, FlowGraphWriteOptions):
    # Present on upload means upsert (that ID, if it already belongs to the caller); absent
    # means a generated UUID, so every existing import path keeps working unchanged.
    id: UUID | None = None
    user_id: UUID | None = None
    folder_id: UUID | None = None
    workspace_id: UUID | None = None
    fs_path: str | None = None

    @field_validator("data")
    @classmethod
    def normalize_code(cls, value: dict | None) -> dict | None:
        return _normalize_flow_data_for_write(value)


class FlowRead(FlowBase):
    id: UUID
    user_id: UUID | None = Field()
    folder_id: UUID | None = Field()
    workspace_id: UUID | None = Field(default=None)
    tags: list[str] | None = Field(None, description="The tags of the flow")
    name_key: str | None = Field(None, description="Stable i18n key derived from the original English name")
    version_token: UUID | None = Field(None, description="Token identifying the version this response carries")
    latest_revision: int | None = Field(None, description="The flow's latest recorded history revision")
    current_revision: int | None = Field(None, description="The history revision this flow's data holds")


class FlowHistoryWrite(BaseModel):
    """What a graph write recorded in the flow's history."""

    request_id: UUID = Field(description="The write's request id; resend it to retry without recording twice")
    start_revision: int | None = Field(None, description="First revision this write recorded; None when unchanged")
    end_revision: int | None = Field(None, description="Last revision this write recorded; None when unchanged")
    latest_revision: int = Field(description="The flow's latest recorded revision after the write")
    current_revision: int = Field(description="The revision the flow's stored data holds after the write")
    deduplicated: bool = Field(default=False, description="True when this was a retry of a write already recorded")
    flow_repaired: bool = Field(
        default=False, description="True when the stored flow was reset to its latest recorded revision first"
    )
    graph_repairs: list[dict] = Field(
        default_factory=list, description="Fixes applied to the stored or submitted graph when repair was requested"
    )


class FlowWriteRead(FlowRead):
    """A flow as written, with what the write recorded in its history."""

    history: FlowHistoryWrite | None = Field(None, description="Present when the write replaced the graph")


class FlowHeader(BaseModel):
    """Model representing a header for a flow - Without the data."""

    id: UUID = Field(description="Unique identifier for the flow")
    name: str = Field(description="The name of the flow")
    folder_id: UUID | None = Field(
        None,
        description="The ID of the folder containing the flow. None if not associated with a folder",
    )
    is_component: bool | None = Field(None, description="Flag indicating whether the flow is a component")
    endpoint_name: str | None = Field(None, description="The name of the endpoint associated with this flow")
    description: str | None = Field(None, description="A description of the flow")
    data: dict | None = Field(None, description="The data of the component, if is_component is True")
    access_type: AccessTypeEnum | None = Field(None, description="The access type of the flow")
    tags: list[str] | None = Field(None, description="The tags of the flow")
    mcp_enabled: bool | None = Field(None, description="Flag indicating whether the flow is exposed in the MCP server")
    flow_type: FlowType | None = Field(None, description="Whether the flow is a plain workflow or an agent")
    a2a_enabled: bool | None = Field(None, description="Flag indicating whether the flow is exposed as an A2A agent")
    a2a_card_overrides: dict | None = Field(None, description="User overrides for the served A2A agent card")
    action_name: str | None = Field(None, description="The name of the action associated with the flow")
    action_description: str | None = Field(None, description="The description of the action associated with the flow")
    updated_at: datetime | None = Field(None, description="The timestamp of the last update to the flow")

    # Serialized exactly like ``FlowBase.updated_at`` so a header and a full read
    # of the same flow carry an identical timestamp string.
    @field_serializer("updated_at")
    def serialize_datetime(self, value):
        return _serialize_flow_datetime(value)

    @field_validator("data", mode="before")
    @classmethod
    def validate_flow_header(cls, value: dict, info: ValidationInfo):
        if not info.data["is_component"]:
            return None
        return value


class FlowUpdate(FlowGraphWriteOptions):
    name: str | None = None
    description: str | None = None
    data: dict | None = None
    folder_id: UUID | None = None
    workspace_id: UUID | None = None
    endpoint_name: str | None = None
    mcp_enabled: bool | None = None
    locked: bool | None = None
    action_name: str | None = None
    action_description: str | None = None
    access_type: AccessTypeEnum | None = None
    flow_type: FlowType | None = None
    a2a_enabled: bool | None = None
    a2a_card_overrides: dict | None = None
    fs_path: str | None = None

    @field_validator("data")
    @classmethod
    def normalize_code(cls, value: dict | None) -> dict | None:
        return _normalize_flow_data_for_write(value)

    @field_validator("endpoint_name")
    @classmethod
    def validate_endpoint_name(cls, v):
        return _validate_endpoint_name_value(v)
