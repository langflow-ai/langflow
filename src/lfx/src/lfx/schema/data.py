"""Lightweight JSON class for lfx package - contains only methods with no langflow dependencies.

This module provides the JSON class (formerly Data) as the base type for Langflow data structures.
Data is maintained as an alias for backwards compatibility.
"""

from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from decimal import Decimal
from typing import TYPE_CHECKING, cast
from uuid import UUID

import orjson
from langchain_core.documents import Document
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from pydantic import BaseModel, ConfigDict, model_serializer, model_validator

from lfx.log.logger import logger
from lfx.schema.cross_module import CrossModuleModel
from lfx.schema.validators import ensure_utc
from lfx.utils.constants import MESSAGE_SENDER_AI, MESSAGE_SENDER_USER
from lfx.utils.image import create_image_content_dict

if TYPE_CHECKING:
    from lfx.schema.dataframe import Table
    from lfx.schema.message import Message


def custom_serializer(obj):
    if isinstance(obj, datetime):
        utc_date = obj.replace(tzinfo=timezone.utc)
        return utc_date.strftime("%Y-%m-%d %H:%M:%S %Z")
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, UUID):
        return str(obj)
    if isinstance(obj, BaseModel):
        return obj.model_dump()
    if isinstance(obj, bytes):
        return obj.decode("utf-8", errors="replace")
    # Add more custom serialization rules as needed
    msg = f"Type {type(obj)} not serializable"
    raise TypeError(msg)


def _json_default(obj):
    """Preserve datetime instants in JSON text without changing persisted ID bytes.

    The public custom_serializer also supplies stable Qdrant document IDs, so its
    legacy output is kept unchanged. JSON text normally uses second-resolution
    UTC; when UTC overflows datetime bounds, retain the original ISO offset and
    precision instead of relabeling or clamping the instant.
    """
    if isinstance(obj, datetime):
        try:
            utc_date = ensure_utc(obj)
        except OverflowError:
            return obj.isoformat()
        return utc_date.strftime("%Y-%m-%d %H:%M:%S %Z")
    return custom_serializer(obj)


def serialize_data(data):
    return json.dumps(data, indent=4, default=_json_default)


def _message_json_default(obj):
    if isinstance(obj, JSON):
        return obj.data
    try:
        return custom_serializer(obj)
    except TypeError:
        return str(obj)


def _message_json(data: dict) -> str:
    try:
        return orjson.dumps(
            data,
            default=_message_json_default,
            option=orjson.OPT_NON_STR_KEYS | orjson.OPT_SERIALIZE_NUMPY,
        ).decode()
    except orjson.JSONEncodeError:
        # Such as a circular reference, or an integer over 64 bits
        logger.debug("Error converting JSON to message text", exc_info=True)
        return str(data)


class JSON(CrossModuleModel):
    """Represents a record with text and optional data.

    This is the base type for Langflow data structures, replacing the legacy Data class.
    Data is maintained as an alias for backwards compatibility.

    Attributes:
        data (dict, optional): Additional data associated with the record.
    """

    model_config = ConfigDict(validate_assignment=True)

    text_key: str = "text"
    data: dict = {}
    default_value: str | None = ""

    @model_validator(mode="before")
    @classmethod
    def validate_data(cls, values):
        if not isinstance(values, dict):
            msg = "Data must be a dictionary"
            raise ValueError(msg)  # noqa: TRY004
        if "data" not in values or values["data"] is None:
            values["data"] = {}
        if not isinstance(values["data"], dict):
            msg = (
                f"Invalid data format: expected dictionary but got {type(values).__name__}."
                " This will raise an error in version langflow==1.3.0."
            )
            logger.warning(msg)
        # Any other keyword should be added to the data dictionary
        for key in values:
            if key not in values["data"] and key not in {"text_key", "data", "default_value"}:
                values["data"][key] = values[key]
        return values

    @model_serializer(mode="plain", when_used="json")
    def serialize_model(self):
        return {k: v.to_json() if hasattr(v, "to_json") else v for k, v in self.data.items()}

    def get_text(self):
        """Retrieves the text value from the data dictionary.

        If the text key is present in the data dictionary, the corresponding value is returned.
        Otherwise, the default value is returned.

        Returns:
            The text value from the data dictionary or the default value.
        """
        return self.data.get(self.text_key, self.default_value)

    def set_text(self, text: str | None) -> str:
        r"""Sets the text value in the data dictionary.

        The object's `text` value is set to `text parameter as given, with the following modifications:

         - `text` value of `None` is converted to an empty string.
         - `text` value is converted to `str` type.

        Args:
            text (str): The text to be set in the data dictionary.

        Returns:
            str: The text value that was set in the data dictionary.
        """
        new_text = "" if text is None else str(text)
        self.data[self.text_key] = new_text
        return new_text

    @classmethod
    def from_document(cls, document: Document) -> JSON:
        """Converts a Document to a JSON.

        Args:
            document (Document): The Document to convert.

        Returns:
            JSON: The converted JSON.
        """
        data = document.metadata
        data["text"] = document.page_content
        return cls(data=data, text_key="text")

    @classmethod
    def from_lc_message(cls, message: BaseMessage) -> JSON:
        """Converts a BaseMessage to a JSON.

        Args:
            message (BaseMessage): The BaseMessage to convert.

        Returns:
            JSON: The converted JSON.
        """
        data: dict = {"text": message.content}
        data["metadata"] = cast("dict", message.to_json())
        return cls(data=data, text_key="text")

    def __add__(self, other: JSON) -> JSON:
        """Combines the data of two JSON objects by attempting to add values for overlapping keys.

        Combines the data of two JSON objects by attempting to add values for overlapping keys
        for all types that support the addition operation. Falls back to the value from 'other'
        when addition is not supported.
        """
        combined_data = self.data.copy()
        for key, value in other.data.items():
            # If the key exists in both data and both values support the addition operation
            if key in combined_data:
                try:
                    # Not `+=`: it would extend the left operand's list in place
                    combined_data[key] = combined_data[key] + value
                except TypeError:
                    # Fallback: Use the value from 'other' if addition is not supported
                    combined_data[key] = value
            else:
                # If the key is not in the first object, simply add it
                combined_data[key] = value

        return JSON(data=combined_data)

    def to_lc_document(self) -> Document:
        """Converts the Data to a Document.

        Returns:
            Document: The converted Document.
        """
        data_copy = self.data.copy()
        text = data_copy.pop(self.text_key, self.default_value)
        if isinstance(text, str):
            return Document(page_content=text, metadata=data_copy)
        return Document(page_content=str(text), metadata=data_copy)

    def to_lc_message(
        self,
    ) -> BaseMessage:
        """Converts the JSON to a BaseMessage.

        Returns:
            BaseMessage: The converted BaseMessage.
        """
        # The idea of this function is to be a helper to convert a JSON to a BaseMessage
        # It will use the "sender" key to determine if the message is Human or AI
        # If the key is not present, it will default to AI
        # But first we check if all required keys are present in the data dictionary
        # they are: "text", "sender"
        if not all(key in self.data for key in ["text", "sender"]):
            msg = f"Missing required keys ('text', 'sender') in JSON: {self.data}"
            raise ValueError(msg)
        sender = self.data.get("sender", MESSAGE_SENDER_AI)
        text = self.data.get("text", "")
        files = self.data.get("files", [])
        if sender == MESSAGE_SENDER_USER:
            if files:
                from lfx.schema.image import get_file_paths

                resolved_file_paths = get_file_paths(files)
                contents = [create_image_content_dict(file_path) for file_path in resolved_file_paths]
                # add to the beginning of the list
                contents.insert(0, {"type": "text", "text": text})
                human_message = HumanMessage(content=contents)
            else:
                human_message = HumanMessage(
                    content=[{"type": "text", "text": text}],
                )

            return human_message

        return AIMessage(content=text)

    def __getattr__(self, key):
        """Allows attribute-like access to the data dictionary."""
        try:
            if key.startswith("__"):
                return self.__getattribute__(key)
            if key in {"data", "text_key"} or key.startswith("_"):
                return super().__getattr__(key)
            return self.data[key]
        except KeyError as e:
            # Fallback to default behavior to raise AttributeError for undefined attributes
            msg = f"'{type(self).__name__}' object has no attribute '{key}'"
            raise AttributeError(msg) from e

    def __setattr__(self, key, value) -> None:
        """Set attribute-like values in the data dictionary.

        Allows attribute-like setting of values in the data dictionary.
        while still allowing direct assignment to class attributes.
        """
        # Respect property descriptors defined on subclasses (e.g., Message.text)
        if key not in {"data", "text_key"} and not key.startswith("_"):
            for klass in type(self).__mro__:
                attr = klass.__dict__.get(key)
                if isinstance(attr, property) and attr.fset is not None:
                    attr.fset(self, value)
                    return
                if attr is not None:
                    break  # Found a non-property attribute, stop looking

        if key in {"data", "text_key"} or key.startswith("_"):
            super().__setattr__(key, value)
        elif key in type(self).model_fields:
            self.data[key] = value
            super().__setattr__(key, value)
        else:
            self.data[key] = value

    def __delattr__(self, key) -> None:
        """Allows attribute-like deletion from the data dictionary."""
        if key in {"data", "text_key"} or key.startswith("_"):
            super().__delattr__(key)
        else:
            del self.data[key]

    def __deepcopy__(self, memo):
        """Custom deepcopy implementation to handle copying of the JSON object."""
        # Create a new JSON object with a deep copy of the data dictionary
        return JSON(data=copy.deepcopy(self.data, memo), text_key=self.text_key, default_value=self.default_value)

    # check which attributes the JSON has by checking the keys in the data dictionary
    def __dir__(self):
        return super().__dir__() + list(self.data.keys())

    def __str__(self) -> str:
        # return a JSON string representation of the JSON attributes
        try:
            data = {k: v.to_json() if hasattr(v, "to_json") else v for k, v in self.data.items()}
            return serialize_data(data)  # use the custom serializer
        except Exception:  # noqa: BLE001
            logger.debug("Error converting JSON to string", exc_info=True)
            return str(self.data)

    def __contains__(self, key) -> bool:
        return key in self.data

    def __eq__(self, /, other):
        return isinstance(other, JSON) and self.data == other.data

    def filter_data(self, filter_str: str) -> JSON:
        """Filters the data dictionary based on the filter string.

        Args:
            filter_str (str): The filter string to apply to the data dictionary.

        Returns:
            JSON: The filtered JSON.
        """
        from lfx.template.utils import apply_json_filter

        return apply_json_filter(self.data, filter_str)

    def to_message(self) -> Message:
        from lfx.schema.message import Message  # Local import to avoid circular import

        if self.text_key in self.data:
            return Message(text=self.get_text())
        return JSON(data={"text": _message_json(self.data)}).to_message()

    def to_dataframe(self) -> Table:
        from lfx.schema.dataframe import DataFrame  # Local import to avoid circular import

        data_dict = self.data
        # If data contains only one key and the value is a list of dictionaries, convert to DataFrame
        if (
            len(data_dict) == 1
            and isinstance(next(iter(data_dict.values())), list)
            and all(isinstance(item, dict) for item in next(iter(data_dict.values())))
        ):
            return DataFrame(data=next(iter(data_dict.values())))
        return DataFrame(data=[self])

    def __repr__(self) -> str:
        """Return string representation of the JSON object."""
        return f"JSON(text_key={self.text_key!r}, data={self.data!r}, default_value={self.default_value!r})"

    def __hash__(self) -> int:
        """Return hash of the JSON object based on its string representation."""
        return hash(self.__repr__())


# Data class is maintained for backwards compatibility - it is now an alias to JSON
# All new code should use JSON instead of Data
Data = JSON
