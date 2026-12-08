"""Ask the Sitelas website assistant to change a site."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import IntInput, MessageTextInput, MultilineInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.sitelas.sitelas_common import (
    API_KEY_INFO,
    DEFAULT_WAIT_SECONDS,
    DOCUMENTATION_URL,
    SITE_ID_INFO,
    SitelasAPIError,
    ask_assistant,
    split_list,
)

MAX_INSTRUCTION_CHARS = 4000


class SitelasAskAssistantComponent(Component):
    """Send a plain-words instruction to the Sitelas assistant and wait for its reply."""

    display_name = "Sitelas Ask Assistant"
    description = "Ask the Sitelas assistant to change a site in plain words. Changes wait for the owner's approval."
    documentation = DOCUMENTATION_URL
    icon = "Sitelas"
    name = "SitelasAskAssistant"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Sitelas API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="site_id",
            display_name="Site ID",
            info=SITE_ID_INFO,
            required=True,
            tool_mode=True,
        ),
        MultilineInput(
            name="instruction",
            display_name="Instruction",
            info=(
                "What to do, in plain words, up to 4000 characters: e.g. 'Rewrite the home page for a family "
                "bakery in Austin, add an opening-hours section and a contact form.'"
            ),
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="image_urls",
            display_name="Image URLs",
            info="Optional: up to 5 public https image URLs it may use, separated by commas or new lines.",
            advanced=True,
            tool_mode=True,
        ),
        IntInput(
            name="max_wait",
            display_name="Max Wait (seconds)",
            info=(
                "How long to wait for the result. A request still running then is returned with status "
                "'working' and its id, to check later with Sitelas Get Request."
            ),
            value=DEFAULT_WAIT_SECONDS,
            advanced=True,
        ),
        MessageTextInput(
            name="request_id",
            display_name="Request ID",
            info=(
                "Only to recover a request whose start got no answer: pass the request_id that answer gave, with "
                "the same site_id, instruction and image_urls. Leave empty otherwise."
            ),
            advanced=True,
            tool_mode=True,
        ),
    ]

    outputs = [
        Output(
            display_name="Result",
            name="result",
            method="sitelas_ask_assistant",
            info=(
                "Ask the Sitelas website assistant to change a site: copy, pages, sections, images, theme, SEO, "
                "collections. It does the work and replies with what it did and a preview URL. It never publishes: "
                "the change waits for the owner's approval (awaiting_approval, approve_url). Uses the owner's "
                "Sitelas AI credits. Can take a few minutes; if it is still running it returns status 'working' "
                "and an id for sitelas_get_request. If it returns status 'unknown', follow its note (resend with the "
                "same request_id); never start the same change twice."
            ),
        ),
    ]

    async def sitelas_ask_assistant(self) -> Data:
        """Start the request, wait for it, and return the request; the assistant's reply is the ``text``."""
        try:
            instruction = str(self.instruction or "").strip()
            if not instruction:
                msg = "Enter an instruction for the assistant."
                raise SitelasAPIError(msg, code="invalid_input")
            if len(instruction) > MAX_INSTRUCTION_CHARS:
                msg = f"The instruction is {len(instruction)} characters; keep it to {MAX_INSTRUCTION_CHARS}."
                raise SitelasAPIError(msg, code="invalid_input")
            wait = DEFAULT_WAIT_SECONDS if self.max_wait in (None, "") else max(0, int(self.max_wait))
            task = await ask_assistant(
                str(self.site_id or ""),
                instruction,
                api_key=self.api_key,
                image_urls=split_list(self.image_urls),
                wait_seconds=wait,
                request_id=str(self.request_id or ""),
            )
        except SitelasAPIError as exc:
            await logger.aerror(exc.message)
            self.status = exc.message
            return Data(data={"text": exc.message, **exc.as_dict()})
        text = str(task.get("reply") or task.get("note") or task.get("status") or "")
        result = Data(data={**task, "text": text})
        self.status = result
        return result
