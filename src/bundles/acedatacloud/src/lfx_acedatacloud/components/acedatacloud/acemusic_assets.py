"""Create or read owned ACE Music reference assets."""

from typing import ClassVar
from urllib.parse import urlsplit

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, IntInput, MessageTextInput, Output, SecretStrInput
from lfx.schema.data import Data

from lfx_acedatacloud.client import normalize, post_json, scrub
from lfx_acedatacloud.components.base import _key

MAX_HISTORY_OFFSET = 10_000
MAX_HISTORY_PAGE_SIZE = 100


class AceMusicAssetsComponent(Component):
    display_name = "ACE Music Assets by Ace Data Cloud"
    description = "Read owned reference assets for free or explicitly import one MIDI, image or video."
    icon = "Music"
    service_name = "acemusic"
    inputs: ClassVar[list] = [
        SecretStrInput(name="api_key", display_name="Ace Data Cloud API key", required=True),
        DropdownInput(
            name="action",
            display_name="Operation",
            options=["retrieve", "upload"],
            value="retrieve",
        ),
        DropdownInput(
            name="asset_type",
            display_name="File type or history filter",
            options=["", "midi", "image", "video"],
            value="",
        ),
        MessageTextInput(name="asset_id", display_name="Asset ID (detail lookup)", required=False),
        MessageTextInput(
            name="url",
            display_name="Public HTTPS file URL (paid import)",
            required=False,
        ),
        MessageTextInput(name="asset_name", display_name="Asset name (optional)", required=False),
        IntInput(name="page", display_name="History page", value=1, advanced=True),
        IntInput(name="page_size", display_name="Items per page", value=20, advanced=True),
    ]
    outputs: ClassVar[list[Output]] = [Output(display_name="Asset or import task", name="result", method="run")]

    async def run(self) -> Data:
        kind = (self.asset_type or "").strip()
        if kind and kind not in {"midi", "image", "video"}:
            msg = "Choose midi, image or video."
            raise ValueError(msg)
        if self.action == "upload":
            url = (self.url or "").strip()
            parsed = urlsplit(url)
            if (
                not kind
                or parsed.scheme != "https"
                or not parsed.hostname
                or parsed.username
                or parsed.password
                or parsed.fragment
            ):
                msg = "Choose a reference type and a public HTTPS file URL."
                raise ValueError(msg)
            body = {"action": "upload", "type": kind, "url": url, "async": True}
            if name := (self.asset_name or "").strip():
                body["name"] = name
        elif self.action == "retrieve":
            if self.asset_id:
                body = {"action": "retrieve", "id": self.asset_id.strip()}
            else:
                if (
                    self.page < 1
                    or not 1 <= self.page_size <= MAX_HISTORY_PAGE_SIZE
                    or (self.page - 1) * self.page_size > MAX_HISTORY_OFFSET
                ):
                    msg = "Choose a supported asset history page and page size."
                    raise ValueError(msg)
                body = {
                    "action": "retrieve",
                    "page": self.page,
                    "page_size": self.page_size,
                }
                if kind:
                    body["type"] = kind
        else:
            msg = "Choose retrieve or upload."
            raise ValueError(msg)
        result = await post_json("/acemusic/assets", _key(self.api_key), body)
        return Data(data=normalize(result, service="acemusic") if self.action == "upload" else scrub(result))
