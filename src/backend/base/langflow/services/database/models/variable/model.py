from datetime import datetime, timezone
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from pydantic import ValidationInfo, field_validator
from sqlalchemy import Index, UniqueConstraint
from sqlmodel import JSON, Column, DateTime, Field, Relationship, SQLModel, func

from langflow.services.variable.constants import CREDENTIAL_TYPE

if TYPE_CHECKING:
    from langflow.services.database.models.user.model import User


def utc_now():
    return datetime.now(timezone.utc)


class VariableBase(SQLModel):
    name: str = Field(description="Name of the variable")
    value: str = Field(description="Encrypted value of the variable")
    default_fields: list[str] | None = Field(sa_column=Column(JSON))
    type: str | None = Field(None, description="Type of the variable")


class Variable(VariableBase, table=True):  # type: ignore[call-arg]
    __table_args__ = (
        Index("ix_variable_user_id_name", "user_id", "name"),
        UniqueConstraint("user_id", "name", name="uq_variable_user_id_name"),
    )

    id: UUID | None = Field(
        default_factory=uuid4,
        primary_key=True,
        description="Unique ID for the variable",
    )
    # name is unique per user
    created_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=True),
        description="Creation time of the variable",
    )
    updated_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
        description="Last update time of the variable",
    )
    is_environment_managed: bool | None = Field(
        default=None,
        nullable=True,
        description="True for environment imports, False for user overrides, None for legacy rows",
    )
    default_fields: list[str] | None = Field(sa_column=Column(JSON))
    # foreign key to user table. The index leaves out name: PostgreSQL rejects a B-tree entry for a long name.
    user_id: UUID = Field(description="User ID associated with this variable", foreign_key="user.id", index=True)
    user: "User" = Relationship(back_populates="variables")


class VariableCreate(VariableBase):
    created_at: datetime | None = Field(default_factory=utc_now, description="Creation time of the variable")


class VariableRead(SQLModel):
    id: UUID
    name: str | None = Field(None, description="Name of the variable")
    type: str | None = Field(None, description="Type of the variable")
    value: str | None = Field(None, description="Encrypted value of the variable")
    has_value: bool = Field(
        default=False,
        description="Whether the variable has a non-empty stored value without exposing credential contents",
    )
    default_fields: list[str] | None = Field(None, description="Default fields for the variable")
    is_owner: bool = Field(default=False, description="Whether the caller owns this variable")
    can_manage_shares: bool = Field(
        default=False,
        description="Whether the caller may open share administration for this variable",
    )
    validation_error: str | None = Field(
        None, description="Validation error message if this is a model provider credential with an invalid key"
    )
    is_valid: bool | None = Field(
        None, description="Whether this model provider credential has a valid key (None if not a provider credential)"
    )

    @field_validator("value")
    @classmethod
    def validate_value(cls, value: str, info: ValidationInfo):
        if info.data.get("type") == CREDENTIAL_TYPE:
            return None
        return value


class VariableUpdate(SQLModel):
    id: UUID  # Include the ID for updating
    name: str | None = Field(None, description="Name of the variable")
    value: str | None = Field(None, description="Encrypted value of the variable")
    default_fields: list[str] | None = Field(None, description="Default fields for the variable")
    type: str | None = Field(None, description="Type of the variable")
