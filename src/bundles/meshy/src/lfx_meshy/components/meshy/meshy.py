import re
from urllib.parse import urlsplit

import httpx
from lfx.custom import Component
from lfx.io import BoolInput, DropdownInput, MessageTextInput, Output, SecretStrInput
from lfx.schema.data import Data
from pydantic import SecretStr

API = "https://api.meshy.ai/openapi"
TEXT = "Text to 3D"
IMAGE = "Image to 3D"
STATUS = "Task status"
BALANCE = "Balance"


class MeshyComponent(Component):
    display_name = "Meshy"
    description = "Generate 3D models, check Meshy task status, or read your credit balance."
    documentation = "https://docs.meshy.ai/en/api"
    icon = "Box"
    inputs = [
        SecretStrInput(name="api_key", display_name="Meshy API Key", required=True),
        DropdownInput(name="operation", display_name="Operation", options=[TEXT, IMAGE, STATUS, BALANCE], value=STATUS),
        MessageTextInput(name="prompt", display_name="Prompt"),
        MessageTextInput(name="image_url", display_name="Public HTTPS Image URL"),
        MessageTextInput(name="task_id", display_name="Task ID"),
        DropdownInput(name="task_type", display_name="Original Task Type", options=[TEXT, IMAGE], value=TEXT),
        BoolInput(name="allow_paid_generation", display_name="Allow Paid Generation", value=False),
    ]
    outputs = [Output(name="result", display_name="Result", method="run_meshy")]

    async def run_meshy(self) -> Data:
        api_key = self.api_key.get_secret_value() if isinstance(self.api_key, SecretStr) else self.api_key
        if not api_key:
            msg = "Set a Meshy API key."
            raise ValueError(msg)
        path = "v1/balance"
        body = None
        if self.operation in (TEXT, IMAGE):
            if not self.allow_paid_generation:
                msg = "Enable Allow Paid Generation before submitting a Meshy task."
                raise ValueError(msg)
            body = {"ai_model": "latest", "should_texture": True, "target_formats": ["glb"]}
            if self.operation == TEXT:
                if not self.prompt or not self.prompt.strip():
                    msg = "Enter a Meshy text prompt."
                    raise ValueError(msg)
                path = "v2/text-to-3d"
                body["prompt"] = self.prompt.strip()
            else:
                url = urlsplit(self.image_url or "")
                if url.scheme != "https" or not url.hostname:
                    msg = "Enter a public HTTPS image URL."
                    raise ValueError(msg)
                path = "v1/image-to-3d"
                body["image_url"] = self.image_url
        elif self.operation == STATUS:
            if not re.fullmatch(r"[A-Za-z0-9_-]+", self.task_id or ""):
                msg = "Enter a valid Meshy task ID."
                raise ValueError(msg)
            route = "v1/image-to-3d" if self.task_type == IMAGE else "v2/tasks"
            path = f"{route}/{self.task_id}"

        headers = {"Authorization": f"Bearer {api_key}", "User-Agent": "Langflow"}
        async with httpx.AsyncClient(headers=headers, timeout=30) as client:
            response = await client.post(f"{API}/{path}", json=body) if body else await client.get(f"{API}/{path}")
        if not response.is_success:
            msg = f"Meshy API request failed (HTTP {response.status_code})."
            raise ValueError(msg)
        result = response.json()
        if body:
            task_id = result.get("id") or result.get("result")
            if not isinstance(task_id, str) or not task_id:
                msg = "Meshy API did not return a task ID."
                raise ValueError(msg)
            return Data(data={"task_id": task_id, "task_type": self.operation})
        if self.operation == STATUS:
            status = result.get("status")
            urls = (result.get("output") or {}).get("model_urls") or result.get("model_urls") or {}
            return Data(
                data={
                    "task_id": self.task_id,
                    "status": status,
                    "progress": result.get("progress"),
                    "glb_url": urls.get("glb") if status == "SUCCEEDED" else None,
                }
            )
        return Data(data=result)
