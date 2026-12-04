"""Extract text from images with the AssetFeed OCR model."""

from __future__ import annotations

import base64
import mimetypes
import re
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from lfx.base.data.storage_utils import get_file_size_async, read_file_bytes
from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, FileInput, FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.message import Message
from lfx.utils.async_helpers import run_until_complete

from lfx_bundles.assetfeed.assetfeed_common import (
    API_KEY_DISPLAY_NAME,
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    MODELS_BASE_URL,
    AssetFeedAPIError,
    assetfeed_post,
    timeout_seconds,
)

OCR_MODELS = ["assetfeed/assetfeed-ocr-v1"]
IMAGE_FILE_TYPES = ["png", "jpg", "jpeg", "webp", "gif"]
IMAGE_MIME_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
MAX_IMAGES = 8
MAX_IMAGE_BYTES = 15 * 1024 * 1024
_URL_COMMA = re.compile(r",\s*(?=https?://)", re.IGNORECASE)


def split_image_urls(value: Any) -> list[str]:
    """Split image URLs on newlines, and on commas only when the next item starts with http(s)://.

    A comma inside a URL query (``?w=1,2``) therefore stays part of the URL.
    """
    chunks = [str(item) for item in value] if isinstance(value, (list, tuple)) else str(value or "").splitlines()
    urls: list[str] = []
    for chunk in chunks:
        urls.extend(_URL_COMMA.split(chunk.strip().rstrip(",")))
    return [url.strip() for url in urls if url.strip()]


def _require_image_url(value: str) -> str:
    """Return the URL when it is an absolute http(s) URL, else raise."""
    try:
        parsed = urlsplit(value)
        valid = parsed.scheme in {"http", "https"} and bool(parsed.hostname)
    except ValueError:  # e.g. an unmatched bracket in the host
        valid = False
    if not valid:
        msg = f"Enter an absolute http(s) image URL; got {value!r}."
        raise AssetFeedAPIError(msg)
    return value


async def _file_data_url(path_value: Any) -> str:
    """Read an uploaded image through the storage service and return it as a base64 data URL.

    ``path_value`` is a local path with local storage and a ``flow_id/filename`` key with S3.
    """
    path_text = str(path_value)
    name = PurePosixPath(path_text.replace("\\", "/")).name
    mime_type = mimetypes.guess_type(name)[0] or ""
    if mime_type not in IMAGE_MIME_TYPES:
        msg = f"File {name} is not a PNG, JPEG, WebP or GIF image."
        raise AssetFeedAPIError(msg)
    try:
        size = await get_file_size_async(path_text)
        if size > MAX_IMAGE_BYTES:
            msg = f"Image {name} is larger than 15 MB."
            raise AssetFeedAPIError(msg)
        content = await read_file_bytes(path_text)
    except FileNotFoundError as exc:
        msg = f"Image file not found: {name}."
        raise AssetFeedAPIError(msg) from exc
    if len(content) > MAX_IMAGE_BYTES:
        msg = f"Image {name} is larger than 15 MB."
        raise AssetFeedAPIError(msg)
    encoded = base64.b64encode(content).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"


class AssetFeedOCRComponent(Component):
    """Read the text in up to eight images with one OCR request."""

    display_name = "AssetFeed OCR"
    description = "Extract text from images with the AssetFeed OCR model."
    documentation = DOCUMENTATION_URL
    icon = "AssetFeed"
    name = "AssetFeedOCR"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name=API_KEY_DISPLAY_NAME,
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="image_urls",
            display_name="Image URLs",
            info="One or more http(s) image URLs, comma- or newline-separated.",
            tool_mode=True,
        ),
        FileInput(
            name="image_files",
            display_name="Image Files",
            info="PNG, JPEG, WebP or GIF images. Up to 8 images per run, 15 MB each.",
            file_types=IMAGE_FILE_TYPES,
            is_list=True,
            required=False,
        ),
        DropdownInput(
            name="model",
            display_name="Model",
            options=OCR_MODELS,
            value=OCR_MODELS[0],
            advanced=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for the response.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Text", name="text", method="extract_text"),
    ]

    def _image_parts(self) -> list[dict[str, Any]]:
        urls = [_require_image_url(url) for url in split_image_urls(self.image_urls)]
        files = self.image_files or []
        if not isinstance(files, list):
            files = [files]
        files = [item for item in files if item]
        if not urls and not files:
            msg = "Add at least one image URL or image file."
            raise AssetFeedAPIError(msg)
        if len(urls) + len(files) > MAX_IMAGES:
            msg = f"AssetFeed OCR reads up to {MAX_IMAGES} images per request; got {len(urls) + len(files)}."
            raise AssetFeedAPIError(msg)
        images = urls + [run_until_complete(_file_data_url(item)) for item in files]
        return [{"type": "image_url", "image_url": {"url": image}} for image in images]

    def extract_text(self) -> Message:
        """Send the images to the OCR model and return the text it read."""
        try:
            body = assetfeed_post(
                f"{MODELS_BASE_URL}/chat/completions",
                api_key=self.api_key,
                payload={
                    "model": str(self.model or OCR_MODELS[0]),
                    "messages": [{"role": "user", "content": self._image_parts()}],
                },
                timeout=timeout_seconds(self.timeout),
            )
            text = _message_content(body)
        except AssetFeedAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            raise ValueError(str(exc)) from exc
        self.status = text
        return Message(text=text)


def _message_content(body: dict[str, Any]) -> str:
    """Return ``choices[0].message.content`` of a chat completions response."""
    choices = body.get("choices")
    first = choices[0] if isinstance(choices, list) and choices else None
    message = first.get("message") if isinstance(first, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):  # content parts
        content = "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
    if not isinstance(content, str):
        msg = "AssetFeed API returned an OCR response without text."
        raise AssetFeedAPIError(msg)
    return content
