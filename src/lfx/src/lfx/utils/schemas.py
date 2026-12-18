import enum
from typing import Any
from uuid import UUID

from langchain_core.messages import BaseMessage
from pydantic import BaseModel, field_validator, model_validator
from typing_extensions import TypedDict

from lfx.schema.artifact import ArtifactType

from .constants import MESSAGE_SENDER_AI, MESSAGE_SENDER_NAME_AI

# File types moved from lfx.base.data.utils
TEXT_FILE_TYPES = [
    "txt",
    "md",
    "mdx",
    "csv",
    "json",
    "yaml",
    "yml",
    "xml",
    "html",
    "htm",
    "pdf",
    "docx",
    "py",
    "sh",
    "sql",
    "js",
    "ts",
    "tsx",
]
IMG_FILE_TYPES = ["jpg", "jpeg", "png", "bmp", "image"]


class File(TypedDict):
    """File schema."""

    path: str
    name: str
    type: str


class ChatOutputResponse(BaseModel):
    """Chat output response schema."""

    message: str | list[str | dict]
    sender: str | None = MESSAGE_SENDER_AI
    sender_name: str | None = MESSAGE_SENDER_NAME_AI
    session_id: str | None = None
    """If set, must be a string. If a UUID type is provided,
    it will be converted to a string. No other types are accepted."""
    stream_url: str | None = None
    component_id: str | None = None
    files: list[File] = []
    type: str

    @field_validator("files", mode="before")
    @classmethod
    def validate_files(cls, files):
        """Validate files."""
        if not files:
            return files

        for file in files:
            if not isinstance(file, dict):
                msg = "Files must be a list of dictionaries."
                raise ValueError(msg)  # noqa: TRY004

            if not all(key in file for key in ["path", "name", "type"]):
                # If any of the keys are missing, we should extract the
                # values from the file path
                path = file.get("path")
                if not path:
                    msg = "File path is required."
                    raise ValueError(msg)

                name = file.get("name")
                if not name:
                    name = path.split("/")[-1]
                    file["name"] = name
                type_ = file.get("type")
                if not type_:
                    # get the file type from the path
                    extension = path.split(".")[-1]
                    file_types = set(TEXT_FILE_TYPES + IMG_FILE_TYPES)
                    if extension and extension in file_types:
                        type_ = extension
                    else:
                        for file_type in file_types:
                            if file_type in path:
                                type_ = file_type
                                break
                    if not type_:
                        msg = "File type is required."
                        raise ValueError(msg)
                file["type"] = type_

        return files

    @classmethod
    def from_message(
        cls,
        message: BaseMessage,
        sender: str | None = MESSAGE_SENDER_AI,
        sender_name: str | None = MESSAGE_SENDER_NAME_AI,
        artifact_type: str = ArtifactType.MESSAGE,
    ):
        """Build chat output response from message.

        Args:
            message: The message to take the content from.
            sender: Who sent the message.
            sender_name: The display name of the sender.
            artifact_type: The artifact type of the response. A message that arrives here is a chat
                message, so the default is `ArtifactType.MESSAGE`.

        Returns:
            The response, with the message content kept as it is: multimodal content stays a list.
        """
        content = message.content
        return cls(message=content, sender=sender, sender_name=sender_name, type=artifact_type)

    @model_validator(mode="after")
    def validate_message(self):
        """Validate message."""
        # The idea here is ensure the \n in message
        # is compliant with markdown if sender is machine
        # so, for example:
        # \n\n -> \n\n
        # \n -> \n\n

        if self.sender != MESSAGE_SENDER_AI:
            return self

        # Multimodal content is a list of parts, not text: there is no markdown to normalise in it.
        if not isinstance(self.message, str):
            return self

        # We need to make sure we don't duplicate \n
        # in the message
        message = self.message.replace("\n\n", "\n")
        self.message = message.replace("\n", "\n\n")
        return self

    @field_validator("session_id", mode="before")
    @classmethod
    def validate_and_coerce_session_id(cls, value: Any) -> str | None:
        """Validate and coerce session id to a string if it is a UUID.

        Must be a UUID, string, or None.
        If the session id is a UUID, it will be converted to a string.
        If the session id is a string or None, it will be returned as is.
        Otherwise, a ValueError will be raised.
        """
        if value is None or isinstance(value, str):
            return value
        if isinstance(value, UUID):
            return str(value)
        msg = f"The provided Session ID must be a UUID, string, or None. Got {value} of type {type(value)}."
        raise ValueError(msg)


class DataOutputResponse(BaseModel):
    """Data output response schema."""

    data: list[dict | None]


class ContainsEnumMeta(enum.EnumMeta):
    def __contains__(cls, item) -> bool:
        try:
            cls(item)
        except ValueError:
            return False
        else:
            return True
