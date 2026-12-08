"""Check on a Sitelas assistant request."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.sitelas.sitelas_common import (
    API_KEY_INFO,
    DOCUMENTATION_URL,
    SitelasAPIError,
    path_segment,
    sitelas_request,
)


class SitelasGetRequestComponent(Component):
    """Read one assistant request as it stands now."""

    display_name = "Sitelas Get Request"
    description = "Check a Sitelas assistant request that is still working, and read its reply once it is done."
    documentation = DOCUMENTATION_URL
    icon = "Sitelas"
    name = "SitelasGetRequest"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Sitelas API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="request_id",
            display_name="Request ID",
            info="The id Sitelas Ask Assistant returned.",
            required=True,
            tool_mode=True,
        ),
    ]

    outputs = [
        Output(
            display_name="Request",
            name="request",
            method="sitelas_get_request",
            info=(
                "Check an assistant request that came back with status 'working': returns its status now, and the "
                "reply and preview URL once it is done."
            ),
        ),
    ]

    async def sitelas_get_request(self) -> Data:
        """Return the request; the assistant's reply (or its status) is the ``text``."""
        try:
            task = await sitelas_request(
                "GET",
                f"/assistant/tasks/{path_segment(self.request_id, 'request id')}",
                api_key=self.api_key,
            )
        except SitelasAPIError as exc:
            await logger.aerror(exc.message)
            self.status = exc.message
            return Data(data={"text": exc.message, **exc.as_dict()})
        task = task if isinstance(task, dict) else {"result": task}
        result = Data(data={**task, "text": str(task.get("reply") or task.get("status") or "")})
        self.status = result
        return result
